"""Five self-contained applications. Run from the checkout with --help."""

import argparse
import base64
import tempfile
from pathlib import Path
from types import SimpleNamespace as Message

from riemanndb import MemoryDB
from riemanndb.device import profile_for
from riemanndb.ros2 import SensorMapper

PIXEL = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)


def home(path):
    with MemoryDB(path) as db:
        db.remember("keys at door", fact="keys", position=(0, 0, 0), observed_at=10)
        db.remember("keys on desk", fact="keys", position=(2, 1, 0), observed_at=12)
        return db.search("keys", near=(2, 1, 0), radius=0.3, reinforce=False)[0].text


def assistant(path):
    with MemoryDB(path) as db:
        for i, drink in enumerate(["tea", "coffee"]):
            db.remember(drink, fact="user.drink", observed_at=i + 1)
    with MemoryDB(path, read_only=True) as db:
        return "Offer " + db.search(fact="user.drink")[0].text


def rag(path):
    # Replace the fixture vectors with outputs of one shared image/text encoder.
    with MemoryDB(path) as db:
        db.remember("Turn power off", vector=[0, 1], space="manual")
        db.remember(
            "Reset switch is blue",
            vector=[1, 0],
            space="manual",
            payload=PIXEL,
            modality="image",
        )
        row = db.search(vector=[1, 0.1], space="manual", limit=1, reinforce=False)[0]
        assert db.read_payload(row.id) == PIXEL
        return f"[{row.id}] {row.text}"


def replay(path):
    with MemoryDB(path) as db:
        for t in [3, 1, 2]:
            db.remember(
                f"frame {t}", episode="hall", payload=PIXEL, modality="image", observed_at=t
            )
    with MemoryDB(path, read_only=True) as db:
        return ", ".join(
            m.text for m in db.replay_episode("hall") if db.read_payload(m.id) == PIXEL
        )


def ros(path):
    mapper = SensorMapper("rover", profile_for("generic"))
    header = Message(stamp=Message(sec=5, nanosec=0), frame_id="camera")
    frame = Message(header=header, data=PIXEL, format="png")
    row = mapper.map("image", "/camera/image/compressed", frame)
    with MemoryDB(path) as db:
        key = db.remember(**row)
        assert db.remember(**row) == key
        return db.get(key).metadata["topic"]


APPS = {fn.__name__: fn for fn in (home, assistant, rag, replay, ros)}

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("application", choices=APPS)
    parser.add_argument("--save", type=Path, help="new database for Studio")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        target = args.save or Path(tmp) / "sample.db"
        with target.open("xb"):
            pass
        print(APPS[args.application](target))
