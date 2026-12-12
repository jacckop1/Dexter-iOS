"""Upload the five-game catalog batches using the original store descriptions."""
import asyncio
import json
import os
import tempfile
from pathlib import Path

from telethon import TelegramClient
from telethon.sessions import StringSession
from five_upload import valid_url, process, DiskBudget
from upload import required_env, safe_filename, USER_TAG

MANIFEST = Path(__file__).with_name("psp_ps1_catalog.json")


def load_catalog(path=MANIFEST):
    data = json.loads(path.read_text(encoding="utf-8"))
    batches = data["batches"]
    seen = set()
    links = set()
    for name, games in batches.items():
        if not 1 <= len(games) <= 5:
            raise RuntimeError("Each catalog batch must contain 1 to 5 games")
        for game in games:
            bundle = game["bundleId"].casefold()
            if not bundle.startswith(("com.ikiraplus-psp.", "com.ikiraplus-ps1.")):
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
    batches = load_catalog(Path(__file__).with_name(manifest)) if manifest else load_catalog()
    if batch not in batches:
        raise RuntimeError("Unknown catalog batch")
    games = batches[batch]
    client = TelegramClient(StringSession(required_env("TG_STRING_SESSION")),
                            int(required_env("TG_API_ID")), required_env("TG_API_HASH"),
                            connection_retries=10, request_retries=8, auto_reconnect=True, timeout=30)
    await client.connect()
    try:
        me = await client.get_me()
        if not me or not await client.is_user_authorized() or getattr(me, "bot", False) or not getattr(me, "premium", False):
            raise RuntimeError("Active PERSONAL Telegram Premium account required")
        print(f"Selected {batch}: {len(games)} games", flush=True)
        with tempfile.TemporaryDirectory(prefix="psp-ps1-") as folder:
            root = Path(folder)
            disk, slots, lock = DiskBudget(root), asyncio.Semaphore(3), asyncio.Lock()
            results = await asyncio.gather(*(process(client, (g["ipaUrl"], g["icon"]), i,
                root, disk, slots, lock, catalog=g) for i, g in enumerate(games, 1)))
        print(f"COMPLETE: {sum(results)}/{len(games)} verified uploads", flush=True)
        if not all(results):
            raise RuntimeError("Failed games: " + ", ".join(g["name"] for g, ok in zip(games, results) if not ok))
    finally:
        await client.disconnect()


if __name__ == "__main__":
    asyncio.run(main())
