"""One authenticated feed entry per transfer. Media travels as raw bytes."""

from __future__ import annotations

import hmac
import io
import json
import secrets
import struct

from . import governance, security, sync
from .retention import CapacityError

DEFAULT_LIMIT = 128 << 20
_MAX_CHUNK = 4 << 20
# Version and mode, transfer ID, total plaintext length, byte offset, nonce.
_HEADER = struct.Struct(">4s16sQQ12s")
_LENGTH = struct.Struct(">I")


def _settings(secret, key, limit):
    security.raw_key(secret)
    sync._integer(limit, 1, 1 << 30)
    if key is None:
        return b"RDC1", None
    security.raw_key(key)
    if hmac.compare_digest(key, secret):
        raise ValueError("use a dedicated transfer encryption key")
    try:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    except ImportError as exc:
        raise security.EncryptionError("install riemanndb[transport]") from exc
    return b"RDE1", AESGCM(key)


def _frames(parts, size, secret, mode, cipher):
    token = secrets.token_bytes(16)
    total = sum(map(len, parts))
    offset = 0
    for part in parts:
        for start in range(0, len(part), size):
            chunk = part[start : start + size]
            nonce = secrets.token_bytes(12)
            header = _HEADER.pack(mode, token, total, offset, nonce)
            body = header + (cipher.encrypt(nonce, chunk, header) if cipher else chunk)
            yield hmac.digest(secret, body, "sha256") + body
            offset += len(chunk)


def export(db, replica, now, after, secret, key, size, limit):
    mode, cipher = _settings(secret, key, limit)
    sync._integer(size, 1024, _MAX_CHUNK)
    sync._integer(after, 0)
    row = db.execute(
        "SELECT seq,local_id,removed FROM outbox WHERE seq>? ORDER BY seq LIMIT 1", (after,)
    ).fetchone()
    after = governance.boundary(db, after)
    media = []
    if not row:
        if isinstance(after, int):
            return None
        sequence, local, value = after[1], 1, {"checkpoint": True}
    else:
        sequence, local, removed = row
        value = (
            sync._withdrawal(db, local)
            if removed
            else sync._describe(db, local, now, binary=media)
        )
    manifest = json.dumps(
        [replica, after, [[sequence, local, value]]],
        ensure_ascii=False,
        allow_nan=False,
        separators=(",", ":"),
    ).encode()
    parts = [_LENGTH.pack(len(manifest)) + manifest, *media]
    if len(manifest) > sync.MAX_PACKET or sum(map(len, parts)) > limit:
        raise CapacityError("transfer exceeds byte limit")
    return _frames(parts, size, secret, mode, cipher)


def receive(chunks, peer, secret, key, limit):
    mode, cipher = _settings(secret, key, limit)
    stream = io.BytesIO()
    identity = None
    for chunk in chunks:
        if (
            type(chunk) is not bytes
            or not 32 + _HEADER.size < len(chunk) <= 32 + _HEADER.size + _MAX_CHUNK + 16
        ):
            raise ValueError("invalid frame size")
        body = chunk[32:]
        if not hmac.compare_digest(chunk[:32], hmac.digest(secret, body, "sha256")):
            raise ValueError("frame authentication failed")
        kind, token, total, offset, nonce = _HEADER.unpack_from(body)
        if kind != mode:
            raise ValueError("unexpected transfer encryption mode")
        if total > limit:
            raise CapacityError("transfer exceeds byte limit")
        if identity is None:
            identity = (token, total)
        if identity != (token, total) or offset != stream.tell():
            raise ValueError("mixed, missing or out-of-order frames")
        data = body[_HEADER.size :]
        if cipher:
            from cryptography.exceptions import InvalidTag

            try:
                data = cipher.decrypt(nonce, data, body[: _HEADER.size])
            except InvalidTag as exc:
                raise ValueError("frame decryption failed") from exc
        if not 0 < len(data) <= _MAX_CHUNK or offset + len(data) > total:
            raise ValueError("invalid frame length")
        stream.write(data)
    if not identity or stream.tell() != identity[1] or stream.tell() < _LENGTH.size:
        raise ValueError("incomplete transfer")
    stream.seek(0)
    size = _LENGTH.unpack(stream.read(_LENGTH.size))[0]
    if size > sync.MAX_PACKET or size + _LENGTH.size > identity[1]:
        raise ValueError("invalid manifest length")
    after, entries, low = sync.validate(json.loads(stream.read(size)), peer)
    if len(entries) != 1:
        raise ValueError("expected a single change")
    payload = stream.read()
    value = entries[0][2]
    if payload and (value is None or isinstance(value, dict) or "supersedes" in value[0]):
        raise ValueError("unexpected attachment")
    return after, entries, low, payload
