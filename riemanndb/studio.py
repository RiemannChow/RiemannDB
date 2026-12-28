"""Browse trusted local robot databases without changing memory strength."""

import argparse
import json
import secrets
import time
from dataclasses import asdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from .database import MemoryDB
from .device import read_key_file

ASSETS = {
    "": ("html", "text/html"),
    "studio.js": ("js", "text/javascript"),
    "studio.css": ("css", "text/css"),
}


def timeline(db, query):
    terms = query.get("q", "").casefold().split()
    if len(terms) > 16 or len(query.get("q", "")) > 512:
        raise ValueError
    conditions = ["(expires IS NULL OR expires>?)"]
    args = [time.time()]
    for field in ("episode", "modality", "frame", "fact"):
        if query.get(field):
            conditions.append(field + "=?")
            args.append(query[field])
    for term in terms:
        conditions.append("instr(lower(text),?)>0")
        args.append(term)
    offset = int(query.get("offset", 0))
    if offset < 0:
        raise ValueError
    rows = db._db.execute(
        "SELECT id FROM memories WHERE "
        + " AND ".join(conditions)
        + " ORDER BY observed DESC,id DESC LIMIT 101 OFFSET ?",
        [*args, offset],
    ).fetchall()
    items = []
    for row in rows[:100]:
        item = db.get(row[0])
        if item:
            data = asdict(item)
            data.pop("metadata")
            items.append(data)
    return {"items": items, "more": len(rows) > 100, "stats": db.stats()}


def media(data):
    for marker, mime in [
        (b"\xff\xd8\xff", "image/jpeg"),
        (b"\x89PNG\r\n\x1a\n", "image/png"),
        (b"OggS", "audio/ogg"),
        (b"ID3", "audio/mpeg"),
        (b"\x1aE\xdf\xa3", "video/webm"),
    ]:
        if data.startswith(marker):
            return mime
    if data[:4] == b"RIFF" and data[8:12] == b"WAVE":
        return "audio/wav"
    if data[4:8] == b"ftyp":
        return "video/mp4"
    raise KeyError


def server(paths, port=0, key=None):
    prefix = "/" + secrets.token_urlsafe(24) + "/"

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def reply(self, data, mime, code=200):
            self.send_response(code)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header(
                "Content-Security-Policy",
                "default-src 'self'; frame-ancestors 'none'; object-src 'none'; base-uri 'none'",
            )
            self.end_headers()
            self.wfile.write(data)

        def do_POST(self):
            host = f"127.0.0.1:{self.server.server_port}"
            if self.headers.get("Host") != host or self.path != prefix + "vector":
                return self.reply(b"", "text/plain", 404)
            self.connection.settimeout(5)
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if (
                    not 0 < length <= 524288
                    or self.headers.get("Content-Type") != "application/json"
                ):
                    raise ValueError
                body = json.loads(self.rfile.read(length))
                index = int(body["robot"])
                if not 0 <= index < len(paths) or not isinstance(body["vector"], list):
                    raise ValueError
                with MemoryDB(paths[index], key=key, read_only=True) as db:
                    start = time.perf_counter()
                    ids = db.search_ids(vector=body["vector"], space=body["space"], limit=10)
                    payload = json.dumps(
                        {"ids": ids, "ms": (time.perf_counter() - start) * 1000}
                    ).encode()
            except Exception:
                return self.reply(b"Check vector and space", "text/plain", 400)
            self.reply(payload, "application/json")

        def do_GET(self):
            host = f"127.0.0.1:{self.server.server_port}"
            if self.headers.get("Host") != host or not self.path.startswith(prefix):
                return self.reply(b"", "text/plain", 404)
            try:
                url = urlsplit(self.path)
                route = url.path[len(prefix) :]
                if route in ASSETS:
                    ext, mime = ASSETS[route]
                    return self.reply(Path(__file__).with_suffix("." + ext).read_bytes(), mime)
                params = {k: v[0] for k, v in parse_qs(url.query, max_num_fields=12).items()}
                index = int(params.get("robot", 0))
                if not 0 <= index < len(paths):
                    raise KeyError
                with MemoryDB(paths[index], key=key, read_only=True) as db:
                    if route == "timeline":
                        result = timeline(db, params)
                        result["robots"] = [p.name for p in paths]
                    elif route == "detail":
                        ident = int(params["id"])
                        item = db.get(ident)
                        if item is None:
                            raise KeyError
                        result = {
                            "memory": asdict(item),
                            "trace": [asdict(e) for e in db.trace(ident)],
                        }
                    elif route == "media":
                        ident = int(params["id"])
                        item = db.get(ident)
                        if not item or item.size_bytes > 32 * 1024**2:
                            raise KeyError
                        data = db.read_payload(ident)
                        return self.reply(data, media(data))
                    else:
                        raise KeyError
                payload = json.dumps(result, allow_nan=False).encode()
            except KeyError:
                return self.reply(b"", "text/plain", 404)
            except Exception:  # noqa: BLE001 - redact database errors at the HTTP boundary
                return self.reply(b"Unable to read selection", "text/plain", 400)
            self.reply(payload, "application/json")

    http = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    http.timeout = 1
    return http, f"http://127.0.0.1:{http.server_port}{prefix}"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database", nargs="+", type=Path)
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--key-file", type=Path)
    args = parser.parse_args()
    key = read_key_file(args.key_file) if args.key_file else None
    for path in args.database:
        with MemoryDB(path, key=key, read_only=True):
            pass
    http, url = server(args.database, args.port, key)
    with http:
        print(url, flush=True)
        try:
            http.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
