"""Build historical Python wheels from pinned Git trees and test upgrades."""

from __future__ import annotations

import argparse
import io
import json
import secrets
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

from riemanndb import FORMAT_VERSION, MemoryDB, __version__

# First-parent merge commits, independent of branch names and mutable tags.
TREES = (
    "c66387d599e0024330ac59200d082ee1d1137ded",
    "f14db7b46207096d7a84d5bf8bcf0157fadff3ce",
    "f86d90c8ca9f3926801cff2c0e41a02282e27811",
    "e8eaaca6345a1a8525a4c19513585fcc2dfb8a5c",
    "8e40ce9fb9c70d95083a3bb953326c37070f6b03",
    "0e7a96bcadfcad7a3863da2da6a8a32cc09b2a9b",
    "b326471c80c830ca1c7219f4ed01a205ed76ba81",
    "ecc5b951ac516b3d56f333c22f278e5441ebccc2",
    "e5b7b8f2b93c1e2cd1ad511ee2f7a2609742bd52",
    "9cbf39b034720879bd72bb70c759ad8d17ebc731",
    "42d3d5740876d2add99b9a43e1a56b4a62630b34",
    "1f48c1d2bcade0a1a4a161890ebdb52922d18262",
    "7819c5dc7d8319dab1fe8d59b8adccea94c631f9",
    "920ce11b826d2a705e461aeba10e86bb1664611c",
    "e29c401ded8350f7789a9e1a14c1b8ae39569b68",
    "d74f65f72587d89e5e4329c0c389ebce3e9ed6fe",
    "123ef313649eedc7a84b7fec60140a61a13b1b82",
    "f6ea3e8391c36fd92d66b2cce5331f34ab329af0",
)

WRITE = """
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from riemanndb import MemoryDB, __version__
assert __version__ == sys.argv[2]
release = tuple(map(int, __version__.split(".")))
options = {"clock":lambda:100}
if sys.argv[3] == "encrypted":
    options["key"] = Path("key").read_bytes()
with MemoryDB("previous.db", **options) as db:
    db.remember("old",fact="cup.place",observed_at=80)
    event = {"source":"cam","event_id":"42"} if release >= (0,2) else {}
    key = db.remember("cup 茶杯",fact="cup.place",observed_at=90,position=(1,2,3),
                      vector=[1,2],payload=b"jpeg"*300,**event)
    assert key == 2
    if release >= (0, 5):
        db.claim("cup","place","shelf",source="vision",confidence=1,evidence=[key])
    if release >= (0, 8):
        db.publish([key,3])
        Path("sender").write_text(db.replica_id)
        old = db.remember("old desk", fact="test.location", observed_at=91)
        db.publish([old])
        replacement = db.remember("new desk", fact="test.location", observed_at=92)
        db.publish([replacement])
        db.forget(replacement)
"""


def build(root, revision):
    archive = subprocess.check_output(
        [
            "git",
            "archive",
            "--format=zip",
            revision,
            "riemanndb",
            "README.md",
            "pyproject.toml",
            "LICENSE",
        ]
    )
    with zipfile.ZipFile(io.BytesIO(archive)) as source:
        source.extractall(root)
    subprocess.run(
        [
            sys.executable,
            "-m",
            "pip",
            "wheel",
            "--no-index",
            "--no-deps",
            "--no-build-isolation",
            "--disable-pip-version-check",
            "--quiet",
            ".",
        ],
        cwd=root,
        check=True,
    )
    return next(root.glob("riemanndb-*.whl"))


def exercise(wheel, root, version, encrypted):
    release = tuple(map(int, version.split(".")))
    mode = "encrypted" if encrypted else "plain"
    work = root / mode
    work.mkdir()
    key = secrets.token_bytes(32) if encrypted else None
    if key:
        (work / "key").write_bytes(key)
    subprocess.run(
        [sys.executable, "-I", "-Werror", "-c", WRITE, str(wheel), version, mode],
        cwd=work,
        check=True,
        timeout=60,
    )
    source = work / "previous.db"
    original = source.read_bytes()
    new = MemoryDB.upgrade(source, work / "upgraded.db", key=key)
    assert source.read_bytes() == original
    if key:
        assert b"SQLite format" not in new.read_bytes()
    with MemoryDB(new, key=key, auto_migrate=False, clock=lambda: 100) as db:
        assert db.health_check()["schema_version"] == FORMAT_VERSION
        assert db.check_integrity()
        assert db.read_payload(2) == b"jpeg" * 300
        assert [m.id for m in db.search("茶杯", vector=[1, 2], near=(1, 2, 3), radius=0)] == [2]
        assert [m.id for m in db.search(fact="cup.place")] == [2]
        assert len(db.search(fact="cup.place", history=True)) == 2
        if release >= (0, 2):
            assert (
                db.remember(
                    "cup 茶杯",
                    fact="cup.place",
                    observed_at=90,
                    position=(1, 2, 3),
                    vector=[1, 2],
                    payload=b"jpeg" * 300,
                    source="cam",
                    event_id="42",
                )
                == 2
            )
        if release >= (0, 5):
            assert db.recall("cup", "place").value == "shelf"
            assert db.trace(3)[-1].parents == (2,)
        if release >= (0, 8):
            assert db.replica_id == (work / "sender").read_text()
            secret = secrets.token_bytes(32)
            with MemoryDB(":memory:", clock=lambda: 100) as peer:
                packet = db.export_changes(after=0, secret=secret)
                assert (
                    peer.apply_changes(packet, peer=db.replica_id, secret=secret).inserted == 2
                )
                assert peer.recall("cup", "place").value == "shelf"
                assert not peer.search(fact="test.location")
        snapshot = db.backup(work / "new-backup.db")
    restored = MemoryDB.restore(snapshot, work / "restored.db", key=key)
    with MemoryDB(restored, key=key, clock=lambda: 100) as db:
        assert db.check_integrity() and db.read_payload(2) == b"jpeg" * 300
    return f"{version}/{mode}"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--encrypted", action="store_true", help="also exercise SQLCipher from v0.6"
    )
    args = parser.parse_args()
    if not __debug__:
        parser.error("assertions must be enabled")
    results = []
    with tempfile.TemporaryDirectory() as tmp:
        versions = (
            [f"0.{i}.0" for i in range(1, 10)]
            + ["1.0.0", "1.0.1", "1.1.0", "1.1.1"]
            + [f"1.{i}.0" for i in range(2, 7)]
        )
        for version, revision in zip(versions, TREES, strict=True):
            root = Path(tmp) / version
            wheel = build(root, revision)
            results.append(exercise(wheel, root, version, False))
            if tuple(map(int, version.split("."))) >= (0, 6) and args.encrypted:
                results.append(exercise(wheel, root, version, True))
    print(
        json.dumps(
            {"version": __version__, "format": FORMAT_VERSION, "passed": results}, indent=2
        )
    )


if __name__ == "__main__":
    main()
