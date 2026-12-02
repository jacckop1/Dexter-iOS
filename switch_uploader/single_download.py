"""Download a single direct IPA without requiring HTTP Range."""
import re
import time
import zipfile
import plistlib
from pathlib import Path

import requests

from upload import MAX_FILE_BYTES, USER_TAG, safe_filename
from fast_download import fast_download


def download_single(url: str, target: Path, available_bytes: int, *, label: str, connections: int) -> int:
    limit = min(MAX_FILE_BYTES, available_bytes)
    if limit <= 0:
        raise RuntimeError("Insufficient runner disk space")
    with requests.Session() as session:
        with session.get(url, headers={"Range": "bytes=0-0", "Accept-Encoding": "identity",
                                       "User-Agent": "Mozilla/5.0"},
                         stream=True, timeout=(15, 35)) as response:
            if response.status_code not in (200, 206):
                raise RuntimeError(f"Direct download unavailable (HTTP {response.status_code})")
            content_type = response.headers.get("content-type", "").lower()
            if "text/html" in content_type or "application/json" in content_type:
                raise RuntimeError("Source returned a web page or JSON, not an IPA")
            if response.status_code == 206:
                match = re.fullmatch(r"bytes\s+0-0/(\d+)", response.headers.get("content-range", ""), re.I)
                if not match:
                    raise RuntimeError("Invalid source range")
                size = int(match.group(1))
                if not 0 < size <= limit:
                    raise RuntimeError("File exceeds Telegram Premium or runner disk limit")
            else:
                header = response.headers.get("content-length", "")
                expected = int(header) if header.isdecimal() else None
                if expected is not None and not 0 < expected <= limit:
                    raise RuntimeError("File exceeds Telegram Premium or runner disk limit")
                print(f"[{label}] Source does not support Range; streaming directly", flush=True)
                received = 0
                start = time.monotonic()
                last_log = start
                with target.open("xb") as out:
                    for chunk in response.iter_content(256 * 1024):
                        if not chunk:
                            continue
                        if time.monotonic() - start > 3 * 60 * 60:
                            raise RuntimeError("Download time budget exceeded")
                        if received + len(chunk) > limit:
                            raise RuntimeError("File exceeds Telegram Premium or runner disk limit")
                        out.write(chunk)
                        received += len(chunk)
                        now = time.monotonic()
                        if now - last_log >= 10:
                            print(f"[{label}] Downloaded {received / 1048576:.1f} MiB | "
                                  f"{received / max(now - start, .001) / 1048576:.2f} MiB/s", flush=True)
                            last_log = now
                if not received or (expected is not None and received != expected):
                    raise RuntimeError("Direct download incomplete")
                return received
    fast_download(url, target, size, label=label, connections=connections,
                  block_size=32 * 1024 * 1024, idle_seconds=22)
    return size


def ipa_filename(path: Path, fallback: str) -> str:
    """Read the app display name/version without extracting or altering the IPA."""
    try:
        with zipfile.ZipFile(path) as archive:
            candidates = [i for i in archive.infolist()
                          if re.fullmatch(r"Payload/[^/]+\.app/Info\.plist", i.filename)
                          and 0 < i.file_size <= 1024 * 1024]
            if len(candidates) != 1:
                return fallback
            info = plistlib.loads(archive.read(candidates[0]))
        if not isinstance(info, dict):
            return fallback
        title = info.get("CFBundleDisplayName") or info.get("CFBundleName")
        version = info.get("CFBundleShortVersionString") or info.get("CFBundleVersion")
        if not isinstance(title, str) or not title.strip():
            return fallback
        title = title.strip()
        if isinstance(version, str) and version.strip():
            title += " - " + version.strip()
        return safe_filename(f"{title} [ {USER_TAG} ].ipa")
    except (OSError, ValueError, TypeError, RuntimeError, zipfile.BadZipFile, plistlib.InvalidFileException):
        return fallback
