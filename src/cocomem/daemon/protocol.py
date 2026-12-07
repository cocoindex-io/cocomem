"""Messages between a cocomem client and the daemon.

One connection carries: a handshake, one request, one or more responses. Messages are
msgpack tagged unions. Every field added after the first release must have a default,
so an old peer can still decode a new message.
"""

from __future__ import annotations

from typing import Any

import msgspec

# --- requests ----------------------------------------------------------------------------


class Handshake(msgspec.Struct, tag=True):
    version: str


class Status(msgspec.Struct, tag=True):
    pass


class WaitReady(msgspec.Struct, tag=True):
    timeout_s: float = 10.0


class Heartbeat(msgspec.Struct, tag=True):
    pass


class Stop(msgspec.Struct, tag=True):
    instance_id: str


Request = Handshake | Status | WaitReady | Heartbeat | Stop

# --- responses ---------------------------------------------------------------------------

PHASE_STARTING = "starting"
PHASE_SCANNING = "scanning"
PHASE_LIVE = "live"


class HandshakeOk(msgspec.Struct, tag=True):
    version: str
    pid: int
    instance_id: str
    store_id: str
    settings_mtime_us: int | None
    supervised: bool = False
    warnings: list[str] = []


class SourceStatus(msgspec.Struct):
    name: str
    agent: str
    root: str
    error: str | None = None


class StatusOk(msgspec.Struct, tag=True):
    phase: str
    instance_id: str
    store_id: str
    sources: list[SourceStatus] = []
    counts: dict[str, int] = {}
    errors: list[str] = []  # recent component failures: "<path>: <message>"
    stats: dict[str, Any] = {}


class Ok(msgspec.Struct, tag=True):
    pass


class WrongInstance(msgspec.Struct, tag=True):
    """A Stop named another daemon instance. This daemon keeps running."""

    instance_id: str


class Error(msgspec.Struct, tag=True):
    message: str


Response = HandshakeOk | StatusOk | Ok | WrongInstance | Error

_encoder = msgspec.msgpack.Encoder()
_request_decoder = msgspec.msgpack.Decoder(Request)
_response_decoder = msgspec.msgpack.Decoder(Response)


def encode(message: Request | Response) -> bytes:
    return _encoder.encode(message)


def decode_request(data: bytes) -> Request:
    return _request_decoder.decode(data)


def decode_response(data: bytes) -> Response:
    return _response_decoder.decode(data)
