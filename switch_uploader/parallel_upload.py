#!/usr/bin/env python3
"""Pipelined 4-game transfers to the existing personal Telegram Premium session.

Signed URLs are loaded from the temporary download manifest.
No thumbnail, same caption and filename convention as the previous uploader.
"""
import asyncio
import json
import os
import re
import shutil
import tempfile
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import requests
from telethon import TelegramClient
from telethon.sessions import StringSession

from upload import Game, USER_TAG, safe_filename, required_env, inspect_remote, send_game_document
from fast_download import fast_download
from resilient_transfer import upload_big_parts
from single_download import download_single, ipa_filename

MANIFEST = (
    ("Tears of the Kingdom", "1.0"),
    ("HunterX", "1.0.0"),
    ("SNIPER WARRIOR ELITE", "1.0.1"),
    ("Silver Axe", "2.0.3"),
    ("The Rogue Prince of Persia", "1.1.0"),
    ("Critical Strike Shooter: SWAT Rescue Missions", "1.0.0"),
    ("Sacre Bleu", "1.0.4"),
    ("FPS Bullet Storm", "1.0.0"),
    ("Hadean Tactics", "2.1.24"),
    ("Stolen Realm", "1.0.0"),
    ("Super Mario Galaxy 2", "1.3.1"),
    ("Call of Duty", "1.0.59"),
    ("PUBG MOBILE", "4.7.0"),
    ("PUBG MOBILE", "4.7.0"),
    ("PUBG MOBILE", "4.7.0"),
)
BATCHES = {"batch_1": slice(0, 4), "batch_2": slice(4, 8), "batch_3": slice(8, 11), "batch_4": slice(11, 15)}
SINGLE_BATCH = "single_sidekit"
SIDEKIT_EXTRA_BATCH = "single_sidekit_2"
SIDEKIT_THIRD_BATCH = "single_sidekit_3"
SIDEKIT_INPUT_BATCHES = (SIDEKIT_EXTRA_BATCH, SIDEKIT_THIRD_BATCH)
SINGLE_URL = "https://sidekit.pro/api/app-library/signed/f681a84c-e335-49e6-b766-4c10d844f0a7"
SINGLE_NAME = "SideKit download"
ALTURATH_BATCH = "single_alturath"
ALTURATH_NAME = "Alturath download"
CATALOG_BATCH = "mobile_legends"
CATALOG_URL = "https://ikiraplus.pages.dev/IPA-AR.json"
CATALOG_NAME = "Mobile Legends"
UNBRANDED_BATCH = "single_codev_unbranded"
UNBRANDED_NAME = "Tencent codev direct download"
UNBRANDED_URL = "https://dl.ikiraplus.workers.dev/dl/tencent_tmgp_codev-1.23.0"
SINGLE_NAMES = {SINGLE_NAME, ALTURATH_NAME, UNBRANDED_NAME}
MOBILE_TITLES = {"Call of Duty", "PUBG MOBILE", CATALOG_NAME, *SINGLE_NAMES}
PARALLEL_FILES = 4
HTTP_CONNECTIONS_PER_FILE = 8
TG_PARTS_PER_FILE = 6
DISK_RESERVE = 1024 * 1024 * 1024


def source_expiry(game: Game) -> int:
    """Order expiring links first without changing the source URL."""
    original = parse_qs(urlsplit(game.url).query).get("url", [""])[0]
    value = parse_qs(urlsplit(original).query).get("e", [""])[0]
    try:
        return int(value)
    except (ValueError, TypeError):
        return 2**63 - 1


def load_mobile_legends() -> list[Game]:
    with requests.get(CATALOG_URL, timeout=(15, 60)) as response:
        response.raise_for_status()
        data = response.json()
    rows = data if isinstance(data, list) else data.get("apps", [])
    if not isinstance(rows, list):
        raise RuntimeError("Unexpected catalog format")
    matches = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        name = str(row.get("name") or row.get("title") or "").strip()
        if not re.search(r"\bmobile\s+legends\b", name, re.I):
            continue
        versions = row.get("versions")
        entry = versions[0] if isinstance(versions, list) and versions and isinstance(versions[0], dict) else {}
        version = str(entry.get("version") or row.get("version") or "").strip()
        url = str(entry.get("downloadURL") or entry.get("downloadUrl") or entry.get("url") or row.get("downloadURL") or row.get("downloadUrl") or row.get("download_url") or row.get("url") or "").strip()
        icon = str(row.get("iconURL") or row.get("iconUrl") or row.get("icon") or "").strip()
        if not version or urlsplit(url).scheme != "https" or not urlsplit(url).hostname:
            continue
        filename = safe_filename(f"{CATALOG_NAME} - {version} [ {USER_TAG} ].ipa")
        matches[(version, url)] = Game(CATALOG_NAME, version, url, icon, filename)
    if len(matches) != 1:
        raise RuntimeError(f"Expected exactly one Mobile Legends catalog match; found {len(matches)}")
    return list(matches.values())


def load_batch(raw: str, batch: str, alturath_url: str = "") -> list[Game]:
    """Validate exact titles/versions before using signed URLs; don't log them."""
    if batch == UNBRANDED_BATCH:
        return [Game(UNBRANDED_NAME, "1.23.0", UNBRANDED_URL, "", "tencent_tmgp_codev-1.23.0.ipa")]
    if batch == CATALOG_BATCH:
        return load_mobile_legends()
    if batch == SINGLE_BATCH:
        return [Game(SINGLE_NAME, "", SINGLE_URL, "", safe_filename(f"SideKit [ {USER_TAG} ].ipa"))]
    if batch in SIDEKIT_INPUT_BATCHES:
        url = alturath_url.strip()
        if not re.fullmatch(r"https://sidekit\.pro/api/app-library/signed/[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}", url):
            raise RuntimeError("Provide a valid signed SideKit URL in source_url")
        return [Game(SINGLE_NAME, "", url, "", safe_filename(f"SideKit [ {USER_TAG} ].ipa"))]
    if batch == ALTURATH_BATCH:
        url = alturath_url.strip()
        parsed = urlsplit(url)
        params = parse_qs(parsed.query)
        if ((parsed.scheme, parsed.netloc) != ("https", "alturath-store.com")
                or not parsed.path.startswith("/a/download/") or not parsed.path.removeprefix("/a/download/")
                or not params.get("e") or not params.get("t")
                or any(c.isspace() for c in url)):
            raise RuntimeError("Provide a valid signed Alturath download URL in source_url or ALTURATH_SOURCE_URL")
        return [Game(ALTURATH_NAME, "", url, "", safe_filename(f"Alturath [ {USER_TAG} ].ipa"))]
    if batch not in BATCHES and batch != "all_batches":
        raise RuntimeError("Choose batch_1, batch_2, batch_3, batch_4, all_batches, single_sidekit, single_sidekit_2, single_sidekit_3, or single_alturath")
    urls = [line.strip() for line in raw.splitlines() if line.strip()]
    if len(urls) != len(MANIFEST) or len(set(urls)) != len(MANIFEST):
        raise RuntimeError("temporary_urls.txt must contain all 15 distinct URLs, one per line")
    games = []
    pubg_number = 0
    for i, (url, (name, version)) in enumerate(zip(urls, MANIFEST), 1):
        u = urlsplit(url)
        if (u.scheme, u.hostname, u.path) != ("https", "shortkira.pages.dev", "/api/alturath-download"):
            raise RuntimeError(f"Link {i} is not the expected download proxy")
        q = parse_qs(u.query)
        if q.get("name") != [name] or q.get("version") != [version] or not q.get("url"):
            raise RuntimeError(f"Link {i} does not match the expected name/version")
        filename_title = name
        if name == "PUBG MOBILE":
            pubg_number += 1
            filename_title = f"{name} ({pubg_number})"
        games.append(Game(name, version, url, "", safe_filename(f"{filename_title} - {version} [ {USER_TAG} ].ipa")))
    return sorted(games, key=source_expiry) if batch == "all_batches" else games[BATCHES[batch]]


class DiskBudget:
    """Reserve total output bytes across all active files, avoiding full-disk races."""
    def __init__(self, root: Path):
        self.capacity = max(0, shutil.disk_usage(root).free - DISK_RESERVE)
        self.used = 0
        self.condition = asyncio.Condition()

    async def acquire(self, size: int):
        if size > self.capacity:
            raise RuntimeError("Insufficient disk for this game")
        async with self.condition:
            await self.condition.wait_for(lambda: self.used + size <= self.capacity)
            self.used += size

    async def release(self, size: int):
        async with self.condition:
            self.used -= size
            self.condition.notify_all()


def probe(url: str) -> int:
    with requests.Session() as http:
        return inspect_remote(http, url)


async def process_game(client, game: Game, index: int, disk: DiskBudget, send_lock: asyncio.Lock,
                       base: Path, download_limit: asyncio.Semaphore,
                       upload_limit: asyncio.Semaphore) -> bool:
    label = f"switch-{index}"
    reserved = 0
    try:
        with tempfile.TemporaryDirectory(prefix=f"{label}-", dir=base) as folder:
            filename = game.filename
            out = Path(folder) / filename
            async with download_limit:
                print(f"[{label}] START: {game.filename}", flush=True)
                if game.name in SINGLE_NAMES or game.name == CATALOG_NAME:
                    # This selection contains only one file; there cannot be
                    # competing disk reservations. Support non-Range sources.
                    size = await asyncio.to_thread(download_single, game.url, out,
                                                   disk.capacity, label=label,
                                                   connections=HTTP_CONNECTIONS_PER_FILE)
                else:
                    size = await asyncio.to_thread(probe, game.url)
                    print(f"[{label}] HTTP Range confirmed: {size:,} bytes", flush=True)
                    await disk.acquire(size)
                    reserved = size
                    await asyncio.to_thread(fast_download, game.url, out, size,
                                            label=label, connections=HTTP_CONNECTIONS_PER_FILE,
                                            block_size=32 * 1024 * 1024, idle_seconds=22)
                if out.stat().st_size != size:
                    raise RuntimeError("Downloaded size mismatch")
                with out.open("rb") as f:
                    if f.read(4) not in (b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08"):
                        raise RuntimeError("Downloaded file is not a ZIP/IPA")
                if game.name in SINGLE_NAMES:
                    filename = await asyncio.to_thread(ipa_filename, out, filename)
                    if game.name == UNBRANDED_NAME:
                        suffix = f" [ {USER_TAG} ].ipa"
                        if filename.endswith(suffix):
                            filename = filename.removesuffix(suffix) + ".ipa"
                    if filename != out.name:
                        renamed = out.with_name(filename)
                        out.rename(renamed)
                        out = renamed
                    print(f"[{label}] IPA name: {filename}", flush=True)
                print(f"[{label}] Download verified; ready to upload", flush=True)
            # Release the download slot immediately so the next expiring URL
            # can begin while this file is sending to Telegram.
            async with upload_limit:
                print(f"[{label}] Uploading to Telegram", flush=True)
                if size <= 10 * 1024 * 1024:
                    uploaded = await client.upload_file(str(out), file_name=filename)
                else:
                    uploaded = await upload_big_parts(client, out, concurrency=TG_PARTS_PER_FILE, label=label)
                async with send_lock:
                    if game.name in MOBILE_TITLES:
                        msg = await send_game_document(client, uploaded, filename, caption="")
                    else:
                        msg = await send_game_document(client, uploaded, filename)
                if not msg:
                    raise RuntimeError("Telegram did not acknowledge delivery")
                print(f"[{label}] SUCCESS: {filename}", flush=True)
        return True
    except Exception as exc:
        detail = str(exc) if isinstance(exc, RuntimeError) else type(exc).__name__
        if "://" in detail or "http" in detail.lower():
            detail = type(exc).__name__
        print(f"[{label}] FAILED: {detail}", flush=True)
        return False
    finally:
        if reserved:
            await disk.release(reserved)


async def run_batch(client, games: list[Game], base: Path) -> list[bool]:
    disk = DiskBudget(base)
    send_lock = asyncio.Lock()
    downloads = asyncio.Semaphore(PARALLEL_FILES)
    uploads = asyncio.Semaphore(PARALLEL_FILES)
    return await asyncio.gather(*(process_game(client, g, i, disk, send_lock, base, downloads, uploads)
                                  for i, g in enumerate(games, 1)))


async def main():
    # Validate all configuration before opening a session.
    batch = os.getenv("GAME_BATCH", "")
    raw = "" if batch in (SINGLE_BATCH, *SIDEKIT_INPUT_BATCHES, ALTURATH_BATCH, CATALOG_BATCH, UNBRANDED_BATCH) else Path(__file__).with_name("temporary_urls.txt").read_text(encoding="utf-8")
    source = ""
    if batch in (ALTURATH_BATCH, *SIDEKIT_INPUT_BATCHES):
        source = os.getenv("ALTURATH_SOURCE_URL", "").strip() if batch == ALTURATH_BATCH else ""
        # Read the optional manual input without interpolating it into shell commands
        # or exposing it in a workflow step's visible environment listing.
        event = os.getenv("GITHUB_EVENT_PATH")
        if event:
            source = json.loads(Path(event).read_text(encoding="utf-8")).get("inputs", {}).get("source_url", "").strip() or source
        if source and not any(c.isspace() for c in source) and os.getenv("GITHUB_ACTIONS") == "true":
            print("::add-mask::" + source.replace("%", "%25"), flush=True)
    games = load_batch(raw, batch, source)
    client = TelegramClient(StringSession(required_env("TG_STRING_SESSION")),
                            int(required_env("TG_API_ID")), required_env("TG_API_HASH"),
                            connection_retries=10, request_retries=8, auto_reconnect=True, timeout=30)
    await client.connect()
    try:
        me = await client.get_me()
        if not me or not await client.is_user_authorized() or getattr(me, "bot", False) or not getattr(me, "premium", False):
            raise RuntimeError("Active PERSONAL Telegram Premium account required")
        print(f"Selected {batch}: {len(games)} game(s), up to 4 parallel downloads and 4 independent uploads -> Saved Messages", flush=True)
        with tempfile.TemporaryDirectory(prefix="switch-parallel-") as root:
            results = await run_batch(client, games, Path(root))
        failed = [g.filename for g, ok in zip(games, results) if not ok]
        if failed:
            print("Failed: " + ", ".join(failed), flush=True)
            raise RuntimeError("One or more games failed; other successful files remain in Saved Messages")
        print("COMPLETE: every selected game sent to Saved Messages", flush=True)
    finally:
        await client.disconnect()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except Exception as error:
        print("ERROR: " + type(error).__name__, flush=True)
        if isinstance(error, RuntimeError) and "://" not in str(error):
            print(str(error), flush=True)
        raise SystemExit(1)
