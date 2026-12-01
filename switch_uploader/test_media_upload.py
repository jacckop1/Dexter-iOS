import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from telethon.tl import functions
from media_upload import MediaLane, MediaUploadPool, media_options


def dc(endpoint, *, media=True, id=2, **flags):
    return SimpleNamespace(ip_address=endpoint, port=443, id=id, media_only=media,
                           cdn=flags.get("cdn", False), ipv6=flags.get("ipv6", False),
                           tcpo_only=flags.get("tcpo_only", False), secret=None)


def part(index=0):
    return functions.upload.SaveBigFilePartRequest(file_id=1, file_part=index,
                                                   file_total_parts=8, bytes=b"abc")


class MediaTests(unittest.IsolatedAsyncioTestCase):
    def test_only_media_same_dc_and_not_main(self):
        allowed = dc("192.0.2.1")
        config = SimpleNamespace(dc_options=[allowed, dc("192.0.2.2", media=False),
            dc("192.0.2.2"), dc("192.0.2.3", cdn=True), dc("192.0.2.4", id=3),
            dc("192.0.2.5", tcpo_only=True), dc("192.0.2.6", ipv6=True), dc("192.0.2.7")])
        self.assertEqual(media_options(config, 2, ("192.0.2.7", 443)), [allowed])

    async def test_pool_uses_real_separate_lane_objects(self):
        config = SimpleNamespace(dc_options=[dc("192.0.2.1"), dc("192.0.2.2", media=False)])
        client = AsyncMock(return_value=config)
        client.session = SimpleNamespace(dc_id=2, server_address="192.0.2.2", port=443,
                                         auth_key=SimpleNamespace(key=b"x"*256))
        client._log = {}
        client._connection = lambda address, port, dc_id, **kw: (address, port, dc_id)
        client._proxy = None
        client._local_addr = None
        client._init_request = SimpleNamespace(query=None)
        senders = []

        def make_sender(*args, **kwargs):
            sender = SimpleNamespace(connect=AsyncMock(), disconnect=AsyncMock(), send=AsyncMock(return_value=True))
            senders.append(sender)
            return sender

        with patch("media_upload.MTProtoSender", side_effect=make_sender):
            pool = await MediaUploadPool.open(client, connections=4)
            self.assertEqual(len(pool.lanes), 4)
            # No actual API connection in this test.
            for sender in senders:
                sender.connect.assert_awaited_once_with(("192.0.2.1", 443, 2))
            await asyncio.gather(*(pool.send_part(part(i)) for i in range(8)))
            self.assertEqual([sender.send.await_count for sender in senders], [2, 2, 2, 2])
            self.assertEqual(client.await_count, 1)  # only GetConfig
            await pool.close()
            for sender in senders:
                sender.disconnect.assert_awaited_once()

    async def test_no_media_fallback_and_no_main_duplicate(self):
        client = AsyncMock(return_value=SimpleNamespace(dc_options=[dc("192.0.2.1", media=False)]))
        client.session = SimpleNamespace(dc_id=2, server_address="192.0.2.1", port=443,
                                         auth_key=SimpleNamespace(key=b"x"*256))
        with patch("media_upload.MTProtoSender") as constructor:
            pool = await MediaUploadPool.open(client)
            self.assertEqual(pool.lanes, [])
            constructor.assert_not_called()
        client.return_value = True
        self.assertTrue(await pool.send_part(part()))
        self.assertEqual(client.await_count, 2)

    async def test_fatal_auth_does_not_fallback(self):
        client = AsyncMock()
        pool = MediaUploadPool(client)
        sender = SimpleNamespace(send=AsyncMock(side_effect=RuntimeError("AUTH_KEY_DUPLICATED")))
        lane = MediaLane(client, sender)
        lane.initialized = True
        pool.lanes = [lane]
        with self.assertRaisesRegex(RuntimeError, "AUTH_KEY_DUPLICATED"):
            await pool.send_part(part())
        with self.assertRaisesRegex(RuntimeError, "AUTH_KEY_DUPLICATED"):
            await pool.send_part(part(1))
        client.assert_not_awaited()

    async def test_transport_failure_retries_through_main(self):
        client = AsyncMock(return_value=True)
        pool = MediaUploadPool(client)
        sender = SimpleNamespace(send=AsyncMock(side_effect=ConnectionError()))
        lane = MediaLane(client, sender)
        lane.initialized = True
        pool.lanes = [lane]
        request = part()
        with self.assertRaises(ConnectionError):
            await pool.send_part(request)
        self.assertFalse(lane.active)
        self.assertTrue(await pool.send_part(request))
        client.assert_awaited_once_with(request)
