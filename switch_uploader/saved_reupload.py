#!/usr/bin/env python3
"""Re-send exactly one existing Saved Messages IPA with new document metadata."""
import asyncio
import io
import json
import math
import os
from pathlib import Path
import plistlib
import re
import shutil
import tempfile
import time
from urllib.parse import urlsplit
import zipfile

PART = 512 * 1024
MAX_SIZE = 8000 * PART
DOWNLOAD_WORKERS = 4

def checked_name(value):
    if (not value or len(value.encode("utf-8")) > 220 or
            not value.lower().endswith(".ipa") or
            re.search(r'[\\/\x00-\x1f<>:"|?*]', value) or value != value.strip()):
        raise ValueError("Expected a safe IPA filename")
    return value

def inputs():
    data = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text()).get("inputs") or {
        "source_filename": os.environ["SOURCE_FILENAME"], "new_filename": os.environ["NEW_FILENAME"],
        "source_size": os.environ["SOURCE_SIZE"], "app_store_id": os.environ.get("APP_STORE_ID", "")
    }
    source = checked_name(data["source_filename"])
    target = checked_name(data["new_filename"])
    size = int(data["source_size"])
    app_id = data.get("app_store_id", "").strip()
    if not 0 < size <= MAX_SIZE or (app_id and not app_id.isdecimal()):
        raise ValueError("Invalid expected size or App Store ID")
    if source == target:
        raise ValueError("New filename must differ from original")
    return source, target, size, app_id

def matches(message, filename, size):
    f = getattr(message, "file", None)
    return bool(getattr(message, "document", None) and f and f.name == filename and f.size == size)

async def find_original(client, filename, size):
    # Read document metadata from Saved Messages only. No contact or channel access.
    async for msg in client.iter_messages("me", search=filename.split(" - ")[0], limit=100):
        if matches(msg, filename, size):
            return msg
    async for msg in client.iter_messages("me", limit=250):
        if matches(msg, filename, size):
            return msg
    raise RuntimeError("Matching original document was not found in Saved Messages")

def ranges(size, workers=DOWNLOAD_WORKERS):
    parts = math.ceil(size / PART)
    count = min(parts, workers)
    return [(i * parts // count * PART, min(size, (i+1) * parts // count * PART)) for i in range(count)]

async def download_saved(client, message, output, size, source_name):
    start = time.monotonic()
    deadline = start + 3 * 3600
    downloaded = 0
    last_mark = -1
    with output.open("wb") as f:
        f.truncate(size)

    async def worker(begin, end):
        nonlocal downloaded, last_mark
        pos = begin
        failures = 0
        current = message
        with output.open("r+b") as handle:
            while pos < end:
                if time.monotonic() >= deadline:
                    raise RuntimeError("Saved Messages download deadline exceeded")
                stream = None
                try:
                    limit = math.ceil((end-pos)/PART)
                    stream = client.iter_download(current.media, offset=pos, request_size=PART,
                                                  chunk_size=PART, limit=limit, file_size=size)
                    async for data in stream:
                        expected = min(PART, end-pos)
                        if len(data) != expected:
                            raise RuntimeError("Short or oversized Telegram download part")
                        handle.seek(pos)
                        handle.write(data)
                        pos += len(data)
                        downloaded += len(data)
                        failures = 0
                        mark = min(100, downloaded * 100 // size // 5 * 5)
                        if mark > last_mark:
                            last_mark = mark
                            rate = downloaded / max(time.monotonic()-start, .01) / 1048576
                            print(f"Download from Saved Messages {mark}% | {downloaded:,}/{size:,} bytes | {rate:.2f} MiB/s", flush=True)
                        if pos == end:
                            break
                    if pos < end:
                        raise RuntimeError("Telegram ended a range early")
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    failures += 1
                    if failures > 12:
                        raise RuntimeError("Saved Messages download retry limit reached") from None
                    wait = max(min(60, 2 ** min(failures, 5)), getattr(exc, "seconds", 0) or 0)
                    if time.monotonic() + wait >= deadline:
                        raise RuntimeError("Saved Messages download retry deadline reached") from None
                    print(f"Download range interrupted ({type(exc).__name__}); resuming same offset", flush=True)
                    await asyncio.sleep(wait)
                    refreshed = await client.get_messages("me", ids=message.id)
                    if not matches(refreshed, source_name, size):
                        raise RuntimeError("Original document changed while downloading")
                    current = refreshed
                finally:
                    if stream is not None:
                        try:
                            await stream.close()
                        except Exception:
                            pass

    tasks = [asyncio.create_task(worker(a, b)) for a, b in ranges(size)]
    try:
        await asyncio.gather(*tasks)
    finally:
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
    if downloaded != size or output.stat().st_size != size:
        raise RuntimeError("Saved Messages byte count mismatch")
    print("Saved Messages download fully verified", flush=True)

def as_jpeg(raw, path):
    from PIL import Image, ImageOps
    with Image.open(io.BytesIO(raw)) as im:
        im.load()
        # Flatten transparency safely and preserve the artwork's aspect ratio.
        rgba = ImageOps.contain(im.convert("RGBA"), (320, 320))
        canvas = Image.new("RGB", (320, 320), "white")
        canvas.paste(rgba, ((320-rgba.width)//2, (320-rgba.height)//2), rgba)
        for q in (90, 80, 70, 60, 50):
            canvas.save(path, "JPEG", quality=q, optimize=True)
            if path.stat().st_size < 200_000:
                return True
    return False

def thumbnail_from_ipa(ipa, thumb):
    with zipfile.ZipFile(ipa) as z:
        root_plists = [n for n in z.namelist() if re.fullmatch(r"Payload/[^/]+\.app/Info\.plist", n)]
        if len(root_plists) != 1:
            raise RuntimeError("Expected exactly one main app in the IPA")
        info = plistlib.loads(z.read(root_plists[0]))
        prefix = root_plists[0].removesuffix("Info.plist")
        icon_files = []
        for key in ("CFBundleIcons", "CFBundleIcons~ipad"):
            primary = info.get(key, {}).get("CFBundlePrimaryIcon", {})
            icon_files.extend(primary.get("CFBundleIconFiles", []))
            if primary.get("CFBundleIconName"):
                icon_files.append(primary["CFBundleIconName"])
        icon_files.extend(info.get("CFBundleIconFiles", []))
        if info.get("CFBundleIconFile"):
            icon_files.append(info["CFBundleIconFile"])
        bases = [Path(str(n)).stem.lower() for n in icon_files]
        candidates = []
        for item in z.infolist():
            if not item.filename.startswith(prefix):
                continue
            relative = item.filename[len(prefix):]
            if "/" in relative or not 0 < item.file_size <= 8*1024*1024:
                continue
            stem = Path(relative).stem.lower()
            if (relative.lower().endswith(".png") and
                (stem.startswith("appicon") or any(stem == b or stem.startswith(b+"@") or stem.startswith(b+"~") for b in bases))):
                candidates.append(item)
        # Prefer high-resolution assets, then fall back to the next valid image.
        for item in sorted(candidates, key=lambda i: ("@3x" in i.filename, i.file_size), reverse=True)[:24]:
            try:
                if as_jpeg(z.read(item), thumb):
                    return True
            except (OSError, ValueError, zipfile.BadZipFile):
                continue
    return False

def app_store_thumbnail(app_id, thumb):
    import requests
    if not app_id:
        raise RuntimeError("IPA has no readable icon and no App Store fallback ID was supplied")
    with requests.Session() as http:
        response = http.get("https://itunes.apple.com/lookup", params={"id": app_id, "country":"us"}, timeout=(10, 25))
        response.raise_for_status()
        rows = response.json().get("results", [])
        record = next((r for r in rows if str(r.get("trackId")) == app_id), None)
        if not record:
            raise RuntimeError("App Store icon not found")
        url = record.get("artworkUrl512") or record.get("artworkUrl100")
        parsed = urlsplit(url or "")
        if parsed.scheme != "https" or not (parsed.hostname or "").endswith(".mzstatic.com"):
            raise RuntimeError("Unexpected App Store artwork URL")
        with http.get(url, timeout=(10, 25), stream=True) as response:
            response.raise_for_status()
            raw = bytearray()
            for block in response.iter_content(65536):
                raw.extend(block)
                if len(raw) > 8*1024*1024:
                    raise RuntimeError("Artwork exceeds size limit")
    if not as_jpeg(raw, thumb):
        raise RuntimeError("Could not create the document thumbnail")

async def main():
    from telethon import TelegramClient
    from telethon.sessions import StringSession
    from telethon.tl.types import DocumentAttributeFilename
    from resilient_transfer import upload_big_parts
    source, target, size, app_id = inputs()
    client = TelegramClient(StringSession(os.environ["TG_STRING_SESSION"]), int(os.environ["TG_API_ID"]),
                            os.environ["TG_API_HASH"], connection_retries=10,
                            request_retries=8, auto_reconnect=True, timeout=30)
    await client.connect()
    try:
        me = await client.get_me()
        if not me or getattr(me, "bot", False) or not getattr(me, "premium", False):
            raise RuntimeError("Personal Telegram Premium session required")
        original = await find_original(client, source, size)
        print("Found exact original IPA in Saved Messages by filename and size", flush=True)
        with tempfile.TemporaryDirectory(prefix="saved-ipa-") as folder:
            root = Path(folder)
            if shutil.disk_usage(root).free < size + 1024**3:
                raise RuntimeError("Not enough disk space")
            ipa = root / target
            thumb = root / "cover.jpg"
            await download_saved(client, original, ipa, size, source)
            if not zipfile.is_zipfile(ipa):
                raise RuntimeError("Downloaded document is not an IPA/ZIP")
            supplied = os.environ.get("THUMBNAIL_PATH", "")
            if supplied:
                raw = Path(supplied).read_bytes()
                if not as_jpeg(raw, thumb):
                    raise RuntimeError("Could not encode provided thumbnail")
                print("Thumbnail ready from the user-provided cover", flush=True)
            elif not await asyncio.to_thread(thumbnail_from_ipa, ipa, thumb):
                await asyncio.to_thread(app_store_thumbnail, app_id, thumb)
                print("Thumbnail ready from the official App Store artwork", flush=True)
            else:
                print("Thumbnail ready from the IPA's app icon", flush=True)
            if size <= 10*1024*1024:
                uploaded = await client.upload_file(str(ipa), file_name=target)
            else:
                uploaded = await upload_big_parts(client, ipa, concurrency=6, label="saved-reupload")
            # A new document is created; the original message is never modified/deleted.
            result = await client.send_file("me", uploaded, thumb=str(thumb), force_document=True,
                                            mime_type="application/octet-stream", caption=original.raw_text or "",
                                            parse_mode=None, attributes=[DocumentAttributeFilename(target)])
            if not result or not matches(result, target, size):
                raise RuntimeError("New document could not be verified; inspect Saved Messages before retry")
            if not getattr(result.document, "thumbs", None):
                raise RuntimeError("New document delivered but Telegram did not return a thumbnail; inspect before retry")
            print("SUCCESS: new filename, exact original size and document thumbnail verified by Telegram", flush=True)
    finally:
        await client.disconnect()

if __name__ == "__main__":
    try:
        asyncio.run(main())
    except Exception as exc:
        # Do not disclose session data or private message identifiers/contents.
        print("ERROR: " + type(exc).__name__, flush=True)
        if isinstance(exc, RuntimeError) and "://" not in str(exc):
            print(str(exc), flush=True)
        raise SystemExit(1)
