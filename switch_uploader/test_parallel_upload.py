import asyncio
import tempfile
import unittest
from pathlib import Path
from urllib.parse import urlencode
from unittest.mock import AsyncMock, patch

from parallel_upload import MANIFEST, BATCHES, load_batch, run_batch, process_game, DiskBudget


def fake_urls():
    return "\n".join("https://shortkira.pages.dev/api/alturath-download?" +
                     urlencode({"url": f"https://example.invalid/{i}.ipa?e={1000-i}",
                                "name": name, "version": ver})
                     for i, (name, ver) in enumerate(MANIFEST, 1))


class BatchTests(unittest.IsolatedAsyncioTestCase):
    def test_batch_counts_and_no_overlap(self):
        raw = fake_urls()
        batches = [load_batch(raw, b) for b in BATCHES]
        self.assertEqual([len(b) for b in batches], [4, 4, 3, 4])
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
        games = load_batch(fake_urls(), "batch_4")
        seen = []
        all_started = asyncio.Event()

        async def fake_process(client, game, index, disk, lock, base, downloads, uploads):
            seen.append(index)
            if len(seen) == 4:
                all_started.set()
            await asyncio.wait_for(all_started.wait(), 1)
            return index != 2

        with tempfile.TemporaryDirectory() as root, patch("parallel_upload.process_game", side_effect=fake_process):
            result = await run_batch(object(), games, Path(root))
        self.assertEqual(seen, [1, 2, 3, 4])
        self.assertEqual(result, [True, False, True, True])


    def test_all_prioritizes_expiring_links(self):
        games = load_batch(fake_urls(), "all_batches")
        self.assertEqual([(g.name, g.version) for g in games], list(reversed(MANIFEST)))

    async def test_next_download_starts_while_first_upload_is_pending(self):
        games = load_batch(fake_urls(), "batch_1")[:2]
        with tempfile.TemporaryDirectory() as root:
            base = Path(root)
            downloading = asyncio.Semaphore(1)
            uploading = asyncio.Semaphore(1)
            disk = DiskBudget(base)
            lock = asyncio.Lock()
            first_upload = asyncio.Event()
            release_upload = asyncio.Event()
            second_download = asyncio.Event()
            loop = asyncio.get_running_loop()

            def fake_download(url, output, size, **kwargs):
                output.write_bytes(b"PK\x03\x04")
                if url == games[1].url:
                    loop.call_soon_threadsafe(second_download.set)

            async def fake_upload(*args, **kwargs):
                first_upload.set()
                await release_upload.wait()
                return object()

            client = AsyncMock()
            client.upload_file.side_effect = fake_upload
            with patch("parallel_upload.probe", return_value=4), patch("parallel_upload.fast_download", side_effect=fake_download), patch("parallel_upload.send_game_document", new=AsyncMock(return_value=object())):
                tasks = [asyncio.create_task(process_game(client, game, i, disk, lock, base, downloading, uploading)) for i, game in enumerate(games, 1)]
                try:
                    await asyncio.wait_for(first_upload.wait(), 2)
                    await asyncio.wait_for(second_download.wait(), 2)
                finally:
                    release_upload.set()
                    results = await asyncio.gather(*tasks)
                self.assertEqual(results, [True, True])


    def test_fourth_batch_preserves_all_four_distinct_files(self):
        games = load_batch(fake_urls(), "batch_4")
        self.assertEqual([g.name for g in games], ["Call of Duty"] + ["PUBG MOBILE"] * 3)
        self.assertEqual(len({g.filename for g in games}), 4)
        self.assertEqual(len({g.url for g in games}), 4)
        self.assertTrue(all(f"PUBG MOBILE ({i})" in games[i].filename for i in (1, 2, 3)))

    async def test_mobile_game_does_not_receive_switch_caption(self):
        game = load_batch(fake_urls(), "batch_4")[0]
        client = AsyncMock()
        with tempfile.TemporaryDirectory() as root:
            base = Path(root)
            def fake_download(url, output, size, **kwargs):
                output.write_bytes(b"PK\x03\x04")
            send = AsyncMock(return_value=object())
            with patch("parallel_upload.probe", return_value=4), patch("parallel_upload.fast_download", side_effect=fake_download), patch("parallel_upload.send_game_document", new=send):
                self.assertTrue(await process_game(client, game, 1, DiskBudget(base), asyncio.Lock(), base, asyncio.Semaphore(1), asyncio.Semaphore(1)))
            self.assertEqual(send.await_args.kwargs, {"caption": ""})


    def test_sidekit_is_independent_of_old_manifest(self):
        games = load_batch("", "single_sidekit")
        self.assertEqual(len(games), 1)
        self.assertTrue(games[0].url.startswith("https://sidekit.pro/api/app-library/signed/"))
        self.assertTrue(games[0].filename.endswith(" [ @iKiraPlus ].ipa"))

    def test_second_sidekit_is_independent_of_old_manifest(self):
        source = "https://sidekit.pro/api/app-library/signed/12345678-1234-1234-1234-123456789abc"
        games = load_batch("", "single_sidekit_2", source)
        self.assertEqual(len(games), 1)
        self.assertEqual(games[0].url, source)
        self.assertNotEqual(load_batch("", "single_sidekit")[0].url, source)
        self.assertEqual(len(load_batch(fake_urls(), "all_batches", source)), 15)
        for invalid in ("", "https://example.invalid/abc", "https://sidekit.pro/api/app-library/signed/not-a-uuid"):
            with self.assertRaises(RuntimeError):
                load_batch("", "single_sidekit_2", invalid)

    def test_third_sidekit_is_independent_of_previous_batches(self):
        source = "https://sidekit.pro/api/app-library/signed/87654321-1234-1234-1234-123456789abc"
        previous = "https://sidekit.pro/api/app-library/signed/12345678-1234-1234-1234-123456789abc"
        games = load_batch("", "single_sidekit_3", source)
        self.assertEqual(len(games), 1)
        self.assertEqual(games[0].url, source)
        self.assertNotEqual(load_batch("", "single_sidekit_2", previous)[0].url, source)
        self.assertNotEqual(load_batch("", "single_sidekit")[0].url, source)
        self.assertEqual(len(load_batch(fake_urls(), "all_batches", source)), 15)
        for invalid in ("", "https://example.invalid/abc", "https://sidekit.pro/api/app-library/signed/not-a-uuid"):
            with self.assertRaises(RuntimeError):
                load_batch("", "single_sidekit_3", invalid)

    def test_alturath_is_independent_of_old_manifest(self):
        source = "https://alturath-store.com/a/download/example?e=12345&t=test"
        games = load_batch("", "single_alturath", source)
        self.assertEqual(len(games), 1)
        self.assertEqual(games[0].url, source)
        self.assertTrue(games[0].filename.endswith(" [ @iKiraPlus ].ipa"))
        self.assertEqual(len(load_batch(fake_urls(), "all_batches", source)), 15)
        for invalid in ("", "https://example.invalid/a/download/a?e=1&t=x", "https://alturath-store.com/a/download/a?e=1"):
            with self.assertRaises(RuntimeError):
                load_batch("", "single_alturath", invalid)

    async def test_alturath_reads_real_name_and_sends_without_caption(self):
        import plistlib
        import zipfile
        game = load_batch("", "single_alturath", "https://alturath-store.com/a/download/example?e=123&t=test")[0]
        client = AsyncMock()
        with tempfile.TemporaryDirectory() as root:
            base = Path(root)
            def fake_download(url, output, available, **kwargs):
                with zipfile.ZipFile(output, "w") as archive:
                    archive.writestr("Payload/Test.app/Info.plist", plistlib.dumps({
                        "CFBundleDisplayName": "Test App", "CFBundleShortVersionString": "2.3.4"}))
                return output.stat().st_size
            send = AsyncMock(return_value=object())
            with patch("parallel_upload.download_single", side_effect=fake_download), patch("parallel_upload.send_game_document", new=send):
                self.assertTrue(await process_game(client, game, 1, DiskBudget(base), asyncio.Lock(), base, asyncio.Semaphore(1), asyncio.Semaphore(1)))
            self.assertEqual(send.await_args.args[2], "Test App - 2.3.4 [ @iKiraPlus ].ipa")
            self.assertEqual(send.await_args.kwargs, {"caption": ""})

    async def test_codev_only_omits_brand_from_filename(self):
        import plistlib
        import zipfile
        game = load_batch("", "single_codev_unbranded")[0]
        self.assertEqual(game.url, "https://dl.ikiraplus.workers.dev/dl/tencent_tmgp_codev-1.23.0")
        self.assertEqual(game.filename, "tencent_tmgp_codev-1.23.0.ipa")
        self.assertTrue(load_batch("", "single_sidekit")[0].filename.endswith(" [ @iKiraPlus ].ipa"))
        client = AsyncMock()
        with tempfile.TemporaryDirectory() as root:
            base = Path(root)
            def fake_download(url, output, available, **kwargs):
                with zipfile.ZipFile(output, "w") as archive:
                    archive.writestr("Payload/Test.app/Info.plist", plistlib.dumps({
                        "CFBundleDisplayName": "Test Game", "CFBundleShortVersionString": "1.23.0"}))
                return output.stat().st_size
            send = AsyncMock(return_value=object())
            with patch("parallel_upload.download_single", side_effect=fake_download), patch("parallel_upload.send_game_document", new=send):
                self.assertTrue(await process_game(client, game, 1, DiskBudget(base), asyncio.Lock(), base, asyncio.Semaphore(1), asyncio.Semaphore(1)))
            self.assertEqual(send.await_args.args[2], "Test Game - 1.23.0.ipa")
            self.assertEqual(send.await_args.kwargs, {"caption": ""})
