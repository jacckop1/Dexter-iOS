"""Five independent IPA downloads with verified Telegram document thumbnails."""
import asyncio
import io
import json
import os
import plistlib
import re
import tempfile
import zipfile
from pathlib import Path
from urllib.parse import urlsplit

import requests
from PIL import Image, ImageOps
from telethon import TelegramClient
from telethon.sessions import StringSession
from telethon.tl.types import DocumentAttributeFilename, MessageEntityBlockquote, MessageEntityTextUrl

from parallel_upload import DiskBudget
from upload import MAX_FILE_BYTES, USER_TAG, required_env, safe_filename
from single_download import download_single, ipa_filename
from resilient_transfer import upload_big_parts

BATCHES = ("batch_5", "batch_6")
MAX_ART = 8 * 1024 * 1024
Image.MAX_IMAGE_PIXELS = 20_000_000


def valid_url(value):
    if not isinstance(value, str) or any(c.isspace() for c in value):
        return False
    try:
        u = urlsplit(value)
        return u.scheme == "https" and bool(u.hostname) and not u.username and not u.password
    except ValueError:
        return False


def read_inputs(inputs):
    if inputs.get("batch") not in BATCHES:
        raise RuntimeError("Choose batch_5 or batch_6")
    urls = [str(inputs.get(f"source_url_{i}", "")).strip() for i in range(1, 6)]
    if not all(valid_url(u) for u in urls) or len(set(urls)) != 5:
        raise RuntimeError("Provide exactly five distinct HTTPS download links")
    raw = str(inputs.get("thumbnail_urls", "") or "").strip()
    thumbs = json.loads(raw) if raw else [""] * 5
    if not isinstance(thumbs, list) or len(thumbs) != 5 or not all(u == "" or valid_url(u) for u in thumbs):
        raise RuntimeError("Optional thumbnail_urls must be a JSON array of five HTTPS URLs or empty strings")
    return list(zip(urls, thumbs))


def jpeg(raw, dest):
    with Image.open(io.BytesIO(raw)) as im:
        im.load()
        rgba = ImageOps.contain(im.convert("RGBA"), (320, 320))
        canvas = Image.new("RGB", (320, 320), "white")
        canvas.paste(rgba, ((320-rgba.width)//2, (320-rgba.height)//2), rgba)
        for quality in (90, 80, 70, 60, 50):
            canvas.save(dest, "JPEG", quality=quality, optimize=True)
            if dest.stat().st_size < 200000:
                return True
    return False


def app_icon(ipa, dest):
    with zipfile.ZipFile(ipa) as archive:
        plists = [i for i in archive.infolist() if re.fullmatch(r"Payload/[^/]+\.app/Info\.plist", i.filename)
                  and 0 < i.file_size <= 1024*1024]
        if len(plists) != 1:
            raise RuntimeError("Not a valid single-app IPA")
        info = plistlib.loads(archive.read(plists[0]))
        prefix = plists[0].filename.removesuffix("Info.plist")
        names = list(info.get("CFBundleIconFiles", []))
        names.append(info.get("CFBundleIconFile", ""))
        for key in ("CFBundleIcons", "CFBundleIcons~ipad"):
            primary = info.get(key, {}).get("CFBundlePrimaryIcon", {})
            names.extend(primary.get("CFBundleIconFiles", []))
            names.append(primary.get("CFBundleIconName", ""))
        bases = [Path(n).stem.lower() for n in names if isinstance(n, str) and n]
        candidates = []
        for entry in archive.infolist():
            if not entry.filename.startswith(prefix) or not 0 < entry.file_size <= MAX_ART:
                continue
            relative = entry.filename[len(prefix):]
            if "/" in relative:
                continue
            stem = Path(relative).stem.lower()
            if relative.lower() in ("itunesartwork", "itunesartwork@2x") or (
                relative.lower().endswith((".png", ".jpg", ".jpeg")) and
                (stem.startswith("appicon") or any(stem == b or stem.startswith(b+"@") or stem.startswith(b+"~") for b in bases))
            ):
                candidates.append(entry)
        for entry in sorted(candidates, key=lambda e: ("@3x" in e.filename, e.file_size), reverse=True)[:32]:
            try:
                if jpeg(archive.read(entry), dest):
                    return True, info.get("CFBundleIdentifier", "")
            except (OSError, ValueError, RuntimeError, Image.DecompressionBombError):
                continue
        return False, info.get("CFBundleIdentifier", "")


def fetch_art(http, url, dest):
    if not valid_url(url):
        return False
    with http.get(url, stream=True, timeout=(10, 30)) as response:
        response.raise_for_status()
        raw = bytearray()
        for chunk in response.iter_content(65536):
            raw.extend(chunk)
            if len(raw) > MAX_ART:
                raise RuntimeError("Artwork exceeds size limit")
    return jpeg(raw, dest)


def strict_square_thumbnail(url, dest):
    if not valid_url(url):
        raise RuntimeError("Missing catalog artwork")
    with requests.Session() as http:
        with http.get(url, stream=True, timeout=(10, 30)) as response:
            response.raise_for_status()
            raw = bytearray()
            for chunk in response.iter_content(65536):
                raw.extend(chunk)
                if len(raw) > MAX_ART:
                    raise RuntimeError("Artwork exceeds size limit")
    with Image.open(io.BytesIO(raw)) as im:
        im.load()
        rgb = im.convert("RGB")
        w, h = rgb.size
        if w != h:
            raise RuntimeError(f"Catalog artwork is not square: {w}x{h}")
        rgb = rgb.resize((320, 320), Image.Resampling.LANCZOS)
        for quality in (90, 80, 70, 60, 50):
            rgb.save(dest, "JPEG", quality=quality, optimize=True)
            if dest.stat().st_size < 200000:
                return f"strict catalog square ({w}x{h} -> 320x320)"
    raise RuntimeError("Square artwork could not be encoded")


def make_thumbnail(ipa, dest, supplied="", prefer_supplied=False):
    if supplied and prefer_supplied:
        try:
            with requests.Session() as http:
                if fetch_art(http, supplied, dest):
                    return "catalog artwork"
        except (requests.RequestException, OSError, ValueError, RuntimeError, Image.DecompressionBombError):
            pass
    found, bundle = app_icon(ipa, dest)
    if found:
        return "IPA icon"
    with requests.Session() as http:
        if supplied:
            try:
                if fetch_art(http, supplied, dest):
                    return "provided artwork"
            except (requests.RequestException, OSError, ValueError, RuntimeError, Image.DecompressionBombError):
                pass
        if bundle:
            # Exact bundle match only: never attach an unrelated app's artwork.
            for country in ("us", "iq"):
                try:
                    response = http.get("https://itunes.apple.com/lookup",
                                        params={"bundleId": bundle, "country": country}, timeout=(10, 25))
                    response.raise_for_status()
                    for row in response.json().get("results", []):
                        if row.get("bundleId", "").casefold() != bundle.casefold():
                            continue
                        url = row.get("artworkUrl512") or row.get("artworkUrl100") or ""
                        if valid_url(url) and (urlsplit(url).hostname or "").endswith(".mzstatic.com") and fetch_art(http, url, dest):
                            return "App Store artwork"
                except (requests.RequestException, OSError, ValueError, RuntimeError, Image.DecompressionBombError):
                    continue
    raise RuntimeError("No readable IPA icon or matching artwork; provide the optional thumbnail URL")


def certificate_caption(note):
    """Append a native Telegram blockquote with two clickable text links."""
    footer = 'Buy a Certificate "Tab Here"\nشراء شهادة سنوية "اضغط هنا"'
    caption = note.rstrip() + "\n\n" + footer
    def units(value):
        return len(value.encode("utf-16-le")) // 2
    start = units(note.rstrip() + "\n\n")
    entities = [MessageEntityBlockquote(offset=start, length=units(footer))]
    for label in ("Tab Here", "اضغط هنا"):
        entities.append(MessageEntityTextUrl(
            offset=start + units(footer[:footer.index(label)]),
            length=units(label), url="https://t.me/iKira18"))
    return caption, entities


async def process(client, pair, i, root, disk, slots, send_lock, catalog=None):
    url, art = pair
    label = f"ipa-{i}"
    expected = int((catalog or {}).get("sizeBytes") or 0)
    reserve = min(expected or MAX_FILE_BYTES, MAX_FILE_BYTES, disk.capacity)
    if reserve <= 0:
        print(f"[{label}] FAILED: insufficient disk", flush=True)
        return False
    acquired = False
    try:
        async with slots:
            await disk.acquire(reserve)
            acquired = True
            with tempfile.TemporaryDirectory(dir=root, prefix=f"{label}-") as work:
                out = Path(work) / "download.ipa"
                thumb = Path(work) / "thumb.jpg"
                strict = catalog is not None and os.getenv("CATALOG_STRICT_SQUARE") == "1"
                if strict:
                    method = await asyncio.to_thread(strict_square_thumbnail, art, thumb)
                    print(f"[{label}] {catalog['name']}; verified {method}", flush=True)
                print(f"[{label}] Download started", flush=True)
                size = await asyncio.to_thread(download_single, url, out, reserve,
                                               label=label, connections=8)
                if out.stat().st_size != size or (expected and size != expected) or not zipfile.is_zipfile(out):
                    raise RuntimeError("Invalid or incomplete IPA")
                filename = await asyncio.to_thread(ipa_filename, out, f"IPA {i} [ {USER_TAG} ].ipa")
                caption = ""
                formatting = {}
                if catalog is not None:
                    filename = safe_filename(f"{catalog['name']} - {catalog['version']} [ {USER_TAG} ].ipa")
                    caption = catalog["note"]
                    if catalog.get("certificate_footer"):
                        caption, entities = certificate_caption(caption)
                        formatting["formatting_entities"] = entities
                if not strict:
                    method = await asyncio.to_thread(make_thumbnail, out, thumb, art, catalog is not None)
                renamed = out.with_name(filename)
                if renamed != out:
                    out.rename(renamed)
                    out = renamed
                print(f"[{label}] {filename}; thumbnail ready from {method}", flush=True)
                if size <= 10*1024*1024:
                    uploaded = await client.upload_file(str(out), file_name=filename)
                else:
                    uploaded = await upload_big_parts(client, out, concurrency=6, label=label)
                async with send_lock:
                    existing = getattr(client, "_catalog_repair_messages", {}).get(filename)
                    if existing is not None:
                        msg = await client.edit_message("me", existing, text=caption, file=uploaded,
                            thumb=str(thumb), force_document=True, parse_mode=None,
                            attributes=[DocumentAttributeFilename(filename)], **formatting)
                        print(f"[{label}] Replaced existing document {existing}", flush=True)
                    else:
                        msg = await client.send_file("me", uploaded, thumb=str(thumb), force_document=True,
                                                     mime_type="application/octet-stream", caption=caption, parse_mode=None,
                                                     attributes=[DocumentAttributeFilename(filename)], **formatting)
                doc = getattr(msg, "document", None)
                if not doc or doc.size != size or not getattr(doc, "thumbs", None) or (getattr(msg, "raw_text", None) or "") != caption:
                    raise RuntimeError("Telegram delivery/thumbnail not verified; inspect Saved Messages before retry")
                print(f"[{label}] SUCCESS: file size and thumbnail verified", flush=True)
                return True
    except Exception as exc:
        detail = str(exc) if isinstance(exc, RuntimeError) else type(exc).__name__
        if "://" in detail:
            detail = type(exc).__name__
        print(f"[{label}] FAILED: {detail}", flush=True)
        return False
    finally:
        if acquired:
            await disk.release(reserve)


async def main():
    event = json.loads(Path(required_env("GITHUB_EVENT_PATH")).read_text(encoding="utf-8"))
    pairs = read_inputs(event.get("inputs", {}))
    if os.getenv("GITHUB_ACTIONS") == "true":
        for pair in pairs:
            for url in pair:
                if url:
                    print("::add-mask::" + url.replace("%", "%25"), flush=True)
    client = TelegramClient(StringSession(required_env("TG_STRING_SESSION")),
                            int(required_env("TG_API_ID")), required_env("TG_API_HASH"),
                            connection_retries=10, request_retries=8, auto_reconnect=True, timeout=30)
    await client.connect()
    try:
        me = await client.get_me()
        if not me or not await client.is_user_authorized() or getattr(me, "bot", False) or not getattr(me, "premium", False):
            raise RuntimeError("Active PERSONAL Telegram Premium account required")
        with tempfile.TemporaryDirectory(prefix="five-ipa-") as folder:
            root = Path(folder)
            disk = DiskBudget(root)
            slots = asyncio.Semaphore(3)
            send_lock = asyncio.Lock()
            results = await asyncio.gather(*(process(client, p, i, root, disk, slots, send_lock)
                                             for i, p in enumerate(pairs, 1)))
        print(f"COMPLETE: {sum(results)}/5 verified uploads", flush=True)
        if not all(results):
            raise RuntimeError("Failed link positions: " + ", ".join(str(i) for i, ok in enumerate(results, 1) if not ok))
    finally:
        await client.disconnect()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except Exception as exc:
        print("ERROR: " + (str(exc) if isinstance(exc, RuntimeError) and "://" not in str(exc) else type(exc).__name__), flush=True)
        raise SystemExit(1)
