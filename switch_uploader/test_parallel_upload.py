import asyncio
import tempfile
import unittest
from pathlib import Path
from urllib.parse import urlencode
from unittest.mock import AsyncMock, patch

from parallel_upload import MANIFEST, BATCHES, load_batch, run_batch


def fake_urls():
    return "\n".join("https://shortkira.pages.dev/api/alturath-download?" +
                     urlencode({"url": f"https://example.invalid/{i}.ipa",
                                "name": name, "version": ver})
                     for i, (name, ver) in enumerate(MANIFEST, 1))


class BatchTests(unittest.IsolatedAsyncioTestCase):
    def test_batch_counts_and_no_overlap(self):
        raw = fake_urls()
        batches = [load_batch(raw, b) for b in BATCHES]
        self.assertEqual([len(b) for b in batches], [4, 4, 3])
        self.assertEqual([(g.name, g.version) for b in batches for g in b], list(MANIFEST))

    def test_mismatch_rejected(self):
        raw = fake_urls().replace("version=1.0&", "version=9.0&")
        lines = raw.splitlines()
        lines[0], lines[1] = lines[1], lines[0]
        with self.assertRaises(RuntimeError):
            load_batch("\n".join(lines), "batch_1")
        with self.assertRaises(RuntimeError):
            load_batch(fake_urls(), "all")
        with self.assertRaises(RuntimeError):
            load_batch("\n".join(lines[:4]), "batch_1")

    async def test_four_tasks_start_before_finishing(self):
        games = load_batch(fake_urls(), "batch_1")
        seen = []
        all_started = asyncio.Event()

        async def fake_process(client, game, index, disk, lock, base, semaphore):
            seen.append(index)
            if len(seen) == 4:
                all_started.set()
            await asyncio.wait_for(all_started.wait(), 1)
            return index != 2

        with tempfile.TemporaryDirectory() as root, patch("parallel_upload.process_game", side_effect=fake_process):
            result = await run_batch(object(), games, Path(root))
        self.assertEqual(seen, [1, 2, 3, 4])
        self.assertEqual(result, [True, False, True, True])
