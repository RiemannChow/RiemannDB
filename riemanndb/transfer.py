"""One authenticated feed entry per transfer. Media travels as raw bytes."""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import sqlite3
import struct
import zlib
from contextlib import contextmanager

from . import governance, recovery, security, sync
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
        blocks = (
            part.blocks(size)
            if isinstance(part, Media)
            else (part[start : start + size] for start in range(0, len(part), size))
        )
        for chunk in blocks:
            nonce = secrets.token_bytes(12)
            header = _HEADER.pack(mode, token, total, offset, nonce)
            body = header + (cipher.encrypt(nonce, chunk, header) if cipher else chunk)
            yield hmac.digest(secret, body, "sha256") + body
            offset += len(chunk)


def export(db, replica, now, after, secret, key, size, limit, *, streaming=False):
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
            else sync._describe(db, local, now, binary=media, streaming=streaming)
        )
    if streaming and media:
        media = [Media(db, local, limit)]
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


def unpack(chunk, secret, mode, cipher, limit):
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
    data = body[_HEADER.size :]
    if cipher:
        from cryptography.exceptions import InvalidTag

        try:
            data = cipher.decrypt(nonce, data, body[: _HEADER.size])
        except InvalidTag as exc:
            raise ValueError("frame decryption failed") from exc
    if not 0 < len(data) <= _MAX_CHUNK or offset + len(data) > total:
        raise ValueError("invalid frame length")
    return token, total, offset, data


class Media:
    """Read and verify one immutable payload in bounded blocks within a read snapshot."""

    def __init__(self, db, key, limit):
        self.db, self.key = db, key
        self.compressed, self.expected, self.stored = db.execute(
            """SELECT compressed,digest,length(payload) FROM memories
            LEFT JOIN media USING(id) WHERE id=?""",
            (key,),
        ).fetchone()
        self.length = 0
        if self.stored is None and self.expected is None:
            return
        if not self.stored or self.expected is None:
            raise recovery.IntegrityError("missing media")
        digest = hashlib.sha256()
        for part in self.blocks(256 << 10):
            self.length += len(part)
            if self.length > limit:
                raise CapacityError("transfer exceeds byte limit")
            digest.update(part)
        if digest.digest() != self.expected:
            raise recovery.IntegrityError("payload checksum mismatch")

    def __len__(self):
        return self.length

    def _read(self, size):
        if hasattr(self.db, "blobopen"):
            with self.db.blobopen("media", "payload", self.key, readonly=True) as blob:
                while part := blob.read(size):
                    yield part
        else:
            for pos in range(0, self.stored, size):
                yield self.db.execute(
                    "SELECT substr(payload,?,?) FROM media WHERE id=?",
                    (pos + 1, size, self.key),
                ).fetchone()[0]

    def blocks(self, size):
        if not self.stored:
            return
        decoder = zlib.decompressobj() if self.compressed else None
        for data in self._read(size):
            if decoder is None:
                yield data
                continue
            while data:
                try:
                    block = decoder.decompress(data, size)
                except zlib.error as exc:
                    raise recovery.IntegrityError("invalid compressed media") from exc
                if block:
                    yield block
                data = decoder.unconsumed_tail
                if decoder.unused_data:
                    raise recovery.IntegrityError("trailing compressed media")
        if decoder and not decoder.eof:
            raise recovery.IntegrityError("truncated compressed media")


class FrameStore:
    """Single-transfer spool. Persist only authenticated wire frames, never keys."""

    def __init__(self, path, *, secret, encryption_key=None, max_bytes=DEFAULT_LIMIT):
        mode, cipher = _settings(secret, encryption_key, max_bytes)
        self.settings = (secret, mode, cipher, max_bytes)
        self.db = sqlite3.connect(path)
        try:
            self.db.execute("""CREATE TABLE IF NOT EXISTS frames(
                pos INTEGER PRIMARY KEY, next INTEGER, token BLOB, total INTEGER, frame BLOB)""")
        except BaseException:
            self.db.close()
            raise

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.db.close()

    @property
    def offset(self):
        return self.db.execute(
            "SELECT coalesce((SELECT next FROM frames ORDER BY pos DESC LIMIT 1),0)"
        ).fetchone()[0]

    def append(self, frames):
        """Commit a received range atomically. Resume from the committed offset."""
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            last = self.db.execute(
                "SELECT token,total,next FROM frames ORDER BY pos DESC LIMIT 1"
            ).fetchone()
            for frame in frames:
                token, total, pos, data = unpack(frame, *self.settings)
                if (last is None and pos) or (last is not None and (token, total, pos) != last):
                    raise ValueError("mixed, missing or out-of-order frames")
                last = (token, total, pos + len(data))
                self.db.execute(
                    "INSERT INTO frames VALUES(?,?,?,?,?)", (pos, last[2], token, total, frame)
                )
        return self.offset

    def frames(self, offset=0):
        sync._integer(offset, 0)
        if (
            offset
            and offset != self.offset
            and not self.db.execute("SELECT 1 FROM frames WHERE pos=?", (offset,)).fetchone()
        ):
            raise ValueError("not a frame boundary")
        for (frame,) in self.db.execute(
            "SELECT frame FROM frames WHERE pos>=? ORDER BY pos", (offset,)
        ):
            yield frame

    def blocks(self):
        identity = None
        expected = 0
        for frame in self.frames():
            token, total, pos, data = unpack(frame, *self.settings)
            if identity is None:
                identity = token, total
            if (token, total) != identity or pos != expected:
                raise ValueError("invalid staged range")
            expected += len(data)
            yield data
        if not identity or expected != identity[1]:
            raise ValueError("incomplete transfer")


class Payload:
    def __init__(self, store, skip, length, digest):
        self.store, self.skip, self.length, self.digest = store, skip, length, digest

    def __len__(self):
        return self.length

    def blocks(self):
        skip = self.skip
        for data in self.store.blocks():
            if skip < len(data):
                yield data[skip:]
            skip = max(0, skip - len(data))

    def save(self, db, key):
        if not hasattr(db, "blobopen"):
            db.execute(
                "INSERT INTO media(id,payload) VALUES(?,?)", (key, b"".join(self.blocks()))
            )
            return
        db.execute("INSERT INTO media(id,payload) VALUES(?,zeroblob(?))", (key, self.length))
        with db.blobopen("media", "payload", key) as blob:
            for part in self.blocks():
                blob.write(part)


@contextmanager
def receive(chunks, peer, secret, key, limit, *, memory=False):
    with FrameStore(
        ":memory:" if memory else "", secret=secret, encryption_key=key, max_bytes=limit
    ) as store:
        total = store.append(chunks)
        header = bytearray()
        need = _LENGTH.size
        digest = hashlib.sha256()
        for block in store.blocks():
            if len(header) < 4:
                take = min(4 - len(header), len(block))
                header.extend(block[:take])
                block = block[take:]
                if len(header) < 4:
                    continue
                need = 4 + _LENGTH.unpack(header)[0]
                if need > total or need > sync.MAX_PACKET + 4:
                    raise ValueError("invalid manifest length")
            take = min(need - len(header), len(block))
            header.extend(block[:take])
            digest.update(block[take:])
        if len(header) != need:
            raise ValueError("incomplete manifest")
        after, entries, low = sync.validate(json.loads(header[4:]), peer)
        if len(entries) != 1:
            raise ValueError("expected a single change")
        payload = Payload(store, need, total - need, digest.digest())
        value = entries[0][2]
        if payload and (value is None or isinstance(value, dict) or "supersedes" in value[0]):
            raise ValueError("unexpected attachment")
        yield after, entries, low, payload
