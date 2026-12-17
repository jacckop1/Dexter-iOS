"""Upload the catalog batches using the original store descriptions."""
import asyncio
import json
import os
import re
import tempfile
from pathlib import Path
from datetime import datetime

from telethon import TelegramClient
from telethon.sessions import StringSession
from five_upload import valid_url, process, DiskBudget
from upload import required_env, safe_filename, USER_TAG

MANIFEST = Path(__file__).with_name("psp_ps1_catalog.json")


def load_catalog(path=MANIFEST):
    data = json.loads(path.read_text(encoding="utf-8"))
    batches = data["batches"]
    max_batch = 7 if data.get("parallelLayout") == "round_robin_size" else 6
    seen = set()
    links = set()
    for name, games in batches.items():
        if not 1 <= len(games) <= max_batch:
            raise RuntimeError(f"Each catalog batch must contain 1 to {max_batch} games")
        for game in games:
            bundle = game["bundleId"].casefold()
            if data.get("platform") == "native":
                if not re.fullmatch(r"[a-z0-9-]+(?:\.[a-z0-9-]+){2,}", bundle):
                    raise RuntimeError("Invalid native bundle ID")
            elif not bundle.startswith(("com.ikiraplus-psp.", "com.ikiraplus-ps1.", "com.ikiraplus-3ds.")):
                raise RuntimeError("Unexpected platform")
            if bundle in seen or game["ipaUrl"] in links:
                raise RuntimeError("Duplicate game or link in catalog")
            seen.add(bundle)
            links.add(game["ipaUrl"])
            if not valid_url(game["ipaUrl"]) or not valid_url(game["icon"]):
                raise RuntimeError("Invalid catalog URL")
            if not game["note"].strip() or len(game["note"]) > 1024:
                raise RuntimeError("Missing or oversized Telegram caption")
            safe_filename(f"{game['name']} - {game['version']} [ {USER_TAG} ].ipa")
    return batches


async def main():
    batch = required_env("CATALOG_BATCH")
    manifest = os.getenv("CATALOG_MANIFEST", "").strip()
    manifest_path = Path(__file__).with_name(manifest) if manifest else MANIFEST
    batches = load_catalog(manifest_path)
    round_robin = json.loads(manifest_path.read_text(encoding="utf-8")).get("parallelLayout") == "round_robin_size"
    parallel = batch == "all_parallel"
    if not parallel and batch not in batches:
        raise RuntimeError("Unknown catalog batch")
    selected = batches if parallel else {batch: batches[batch]}
    games = [g for group in selected.values() for g in group]
    if parallel:
        count = int(os.getenv("CATALOG_EXPECTED_COUNT", "29"))
        if len(games) != count or any(not isinstance(g.get("sizeBytes"), int) or g["sizeBytes"] <= 0 for g in games):
            raise RuntimeError(f"Expected {count} games with verified sizes")
        ordered = games
        if round_robin:
            groups = list(selected.values())
            if len(groups) != 6 or count != 40 or sorted(map(len, groups)) != [6, 6, 7, 7, 7, 7]:
                raise RuntimeError("Expected six balanced batches for 40 games")
            ordered = [group[i] for i in range(max(map(len, groups))) for group in groups if i < len(group)]
        if [g["sizeBytes"] for g in ordered] != sorted(g["sizeBytes"] for g in ordered):
            raise RuntimeError("Catalog must be sorted ascending by size")
    client = TelegramClient(StringSession(required_env("TG_STRING_SESSION")),
                            int(required_env("TG_API_ID")), required_env("TG_API_HASH"),
                            connection_retries=10, request_retries=8, auto_reconnect=True, timeout=30)
    await client.connect()
    try:
        me = await client.get_me()
        if not me or not await client.is_user_authorized() or getattr(me, "bot", False) or not getattr(me, "premium", False):
            raise RuntimeError("Active PERSONAL Telegram Premium account required")
        if os.getenv("CATALOG_STRICT_SQUARE") == "1" and os.getenv("CATALOG_REPAIR_SINCE", "").strip():
            since = datetime.fromisoformat(required_env("CATALOG_REPAIR_SINCE").replace("Z", "+00:00"))
            wanted = {safe_filename(f"{g['name']} - {g['version']} [ {USER_TAG} ].ipa") for g in games}
            previous = {}
            async for msg in client.iter_messages("me", limit=1000):
                if msg.date < since:
                    break
                filename = getattr(msg.file, "name", None) if msg.file else None
                if filename in wanted and filename not in previous:
                    previous[filename] = msg.id
            client._catalog_repair_messages = previous
            print(f"Matching existing uploads to replace: {len(previous)}", flush=True)
        print(f"Selected {batch}: {len(games)} games", flush=True)
        with tempfile.TemporaryDirectory(prefix="psp-ps1-") as folder:
            root = Path(folder)
            disk, slots, lock = DiskBudget(root), asyncio.Semaphore((6 if round_robin else 5) if parallel else 3), asyncio.Lock()
            if parallel:
                positions = {g["bundleId"]: i for i, g in enumerate(ordered, 1)}
                async def run_group(name, group):
                    print(f"START {name}: {len(group)} games, ascending size", flush=True)
                    answers = []
                    for g in group:
                        print(f"{name} | {g['name']} | {g['sizeBytes']} bytes", flush=True)
                        answers.append(await process(client, (g["ipaUrl"], g["icon"]),
                            positions[g["bundleId"]], root, disk, slots, lock, catalog=g))
                    print(f"COMPLETE {name}: {sum(answers)}/{len(answers)}", flush=True)
                    return answers
                groups = await asyncio.gather(*(run_group(name, group) for name, group in selected.items()))
                results = [ok for group in groups for ok in group]
            else:
                results = await asyncio.gather(*(process(client, (g["ipaUrl"], g["icon"]), i,
                    root, disk, slots, lock, catalog=g) for i, g in enumerate(games, 1)))
        print(f"COMPLETE: {sum(results)}/{len(games)} verified uploads", flush=True)
        if not all(results):
            raise RuntimeError("Failed games: " + ", ".join(g["name"] for g, ok in zip(games, results) if not ok))
    finally:
        await client.disconnect()


if __name__ == "__main__":
    asyncio.run(main())
