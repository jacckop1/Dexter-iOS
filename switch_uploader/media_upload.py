"""Upload-only MTProto connections on Telegram-advertised media DC endpoints.

The normal TelegramClient remains the only main RPC connection. Never open
an extra main DC connection or start a second TelegramClient with this key.
"""
import asyncio
import copy
import time

from telethon.crypto import AuthKey
from telethon.network import MTProtoSender
from telethon.tl import functions
from telethon.tl.alltlobjects import LAYER


def media_options(config, dc_id, primary_address):
    """Only same-DC, non-CDN media-only IPv4 endpoints supporting normal TCP."""
    options = config.dc_options
    main_endpoints = {(o.ip_address, o.port) for o in options if not o.media_only}
    main_endpoints.add(primary_address)
    return sorted(
        (o for o in options
         if o.id == dc_id and o.media_only and not o.cdn and not o.ipv6
         and not o.tcpo_only and not getattr(o, "secret", None)
         and (o.ip_address, o.port) not in main_endpoints),
        key=lambda o: (o.port != 443, o.ip_address, o.port),
    )


class MediaLane:
    def __init__(self, client, sender):
        self.client = client
        self.sender = sender
        self.initialized = False
        self.init_lock = asyncio.Lock()
        self.active = True

    async def send(self, request):
        if not self.initialized:
            async with self.init_lock:
                if not self.initialized:
                    init = copy.copy(self.client._init_request)
                    init.query = functions.InvokeWithoutUpdatesRequest(request)
                    result = await self.sender.send(functions.InvokeWithLayerRequest(LAYER, init))
                    self.initialized = True
                    return result
        return await self.sender.send(request)


class MediaUploadPool:
    def __init__(self, client):
        self.client = client
        self.lanes = []
        self.next_lane = 0
        self.flood_until = 0.0
        self.failed_auth = False

    @classmethod
    async def open(cls, client, connections=4):
        pool = cls(client)
        try:
            config = await asyncio.wait_for(client(functions.help.GetConfigRequest()), timeout=18)
            session = client.session
            choices = media_options(config, session.dc_id, (session.server_address, session.port))
            key = session.auth_key.key
            if not choices or not key:
                print("No compatible media-only endpoint; continuing with one main connection", flush=True)
                return pool
        except Exception as error:
            if cls.is_fatal_auth(error):
                raise
            print(f"Media endpoint discovery unavailable ({type(error).__name__}); using main connection", flush=True)
            return pool

        async def connect(index):
            endpoint = choices[index % len(choices)]
            # Independent MTProto session IDs and sequence state, using the
            # existing authorization key ONLY on a verified media endpoint.
            sender = MTProtoSender(AuthKey(key), loggers=client._log,
                                   retries=2, delay=1, auto_reconnect=True,
                                   connect_timeout=10, updates_queue=None)
            try:
                connection = client._connection(endpoint.ip_address, endpoint.port, endpoint.id,
                                                loggers=client._log, proxy=client._proxy,
                                                local_addr=client._local_addr)
                await asyncio.wait_for(sender.connect(connection), timeout=15)
                return MediaLane(client, sender)
            except Exception as error:
                await asyncio.gather(sender.disconnect(), return_exceptions=True)
                if cls.is_fatal_auth(error):
                    raise
                print(f"Media connection {index + 1} unavailable ({type(error).__name__})", flush=True)
                return None

        results = await asyncio.gather(*(connect(i) for i in range(connections)), return_exceptions=True)
        pool.lanes = [lane for lane in results if isinstance(lane, MediaLane)]
        fatal = next((error for error in results if isinstance(error, BaseException)), None)
        if fatal is not None:
            await pool.close()
            raise fatal
        print(f"Telegram upload transport: {len(pool.lanes)} dedicated media TCP connections; one main RPC connection", flush=True)
        return pool

    @staticmethod
    def is_fatal_auth(error):
        name = type(error).__name__
        message = str(error).upper()
        return (name in {"AuthKeyDuplicatedError", "SessionRevokedError", "UserDeactivatedError",
                         "UserDeactivatedBanError", "SessionExpiredError"}
                or any(code in message for code in ("AUTH_KEY_DUPLICATED", "SESSION_REVOKED",
                                                     "USER_DEACTIVATED", "SESSION_EXPIRED")))

    async def send_part(self, request):
        """Route only file-part calls; respect rate limits across all lanes."""
        if not isinstance(request, (functions.upload.SaveBigFilePartRequest, functions.upload.SaveFilePartRequest)):
            raise ValueError("Media sender accepts upload file parts only")
        if self.failed_auth:
            raise RuntimeError("AUTH_KEY_DUPLICATED or account session invalidated; stopping uploads")
        while self.flood_until > time.monotonic():
            await asyncio.sleep(self.flood_until - time.monotonic())
        available = [lane for lane in self.lanes if lane.active]
        lane = None
        if available:
            lane = available[self.next_lane % len(available)]
            self.next_lane += 1
        try:
            if lane is not None:
                return await asyncio.wait_for(lane.send(request), timeout=35)
            return await self.client(request)
        except asyncio.CancelledError:
            if asyncio.current_task().cancelling():
                raise
            if lane is not None:
                lane.active = False
            raise ConnectionError("Media request interrupted; retry same part") from None
        except Exception as error:
            if self.is_fatal_auth(error):
                self.failed_auth = True
                raise
            wait = getattr(error, "seconds", None)
            if isinstance(wait, (int, float)) and wait > 0:
                self.flood_until = max(self.flood_until, time.monotonic() + wait + 2)
                raise
            # There is no safe reason to open additional main sessions.
            # Retire an unavailable media transport and let the existing
            # retry loop resend the same part through remaining lanes/main.
            if lane is not None and (isinstance(error, (ConnectionError, OSError, TimeoutError))
                                     or type(error).__name__ in {"AuthKeyNotFound", "AuthKeyUnregisteredError",
                                                                 "ConnectionNotInitedError", "ConnectionLayerInvalidError",
                                                                 "InvalidBufferError", "SecurityError", "DcIdInvalidError",
                                                                 "BadRequestError", "UnauthorizedError", "RpcError"}):
                if lane.active:
                    lane.active = False
                    print(f"Media transport disabled ({type(error).__name__}); remaining media lanes: "
                          f"{sum(item.active for item in self.lanes)}", flush=True)
                # Disconnect only after all in-flight workers finish; closing
                # immediately would cancel other pending parts on this lane.
                # Avoid retry loop treating an unavailable media endpoint as
                # permanent account key failure; the main key stays untouched.
                raise ConnectionError("Media transport unavailable; retry same part") from None
            raise

    async def close(self):
        await asyncio.gather(*(lane.sender.disconnect() for lane in self.lanes), return_exceptions=True)
