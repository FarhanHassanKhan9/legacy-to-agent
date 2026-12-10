"""Asterisk AudioSocket wire protocol.

Each message is: 1-byte kind, 2-byte big-endian payload length, payload.
Audio is signed 16-bit little-endian PCM, 8 kHz, mono (320 bytes = 20 ms).
Reference: https://docs.asterisk.org/Configuration/Channel-Drivers/AudioSocket/
"""

from __future__ import annotations

import asyncio
import struct
import uuid
from dataclasses import dataclass

KIND_HANGUP = 0x00
KIND_UUID = 0x01
KIND_DTMF = 0x03
KIND_AUDIO = 0x10
KIND_ERROR = 0xFF

SAMPLE_RATE = 8000
FRAME_BYTES = 320  # 20 ms of 8 kHz 16-bit mono
FRAME_SECONDS = 0.02


@dataclass
class Message:
    kind: int
    payload: bytes


async def read_message(reader: asyncio.StreamReader) -> Message | None:
    """Read one message. Returns None when the socket closes cleanly."""
    try:
        header = await reader.readexactly(3)
    except asyncio.IncompleteReadError:
        return None
    kind, length = header[0], struct.unpack(">H", header[1:3])[0]
    payload = await reader.readexactly(length) if length else b""
    return Message(kind, payload)


def encode(kind: int, payload: bytes = b"") -> bytes:
    if len(payload) > 0xFFFF:
        raise ValueError("AudioSocket payload too large")
    return bytes([kind]) + struct.pack(">H", len(payload)) + payload


def encode_audio(pcm: bytes) -> bytes:
    return encode(KIND_AUDIO, pcm)


def encode_hangup() -> bytes:
    return encode(KIND_HANGUP)


def parse_uuid(payload: bytes) -> str:
    return str(uuid.UUID(bytes=payload))
