"""Run from the checkout with python -m examples.home_robot. No network or model needed."""

import argparse
from pathlib import Path
from tempfile import TemporaryDirectory

from riemanndb import MemoryDB, Policy


def run(path: Path, lang: str = "en"):
    """Use the same records and queries for both language examples."""

    def local(en: str, zh: str) -> str:
        return zh if lang == "zh" else en

    now = 1_800_000_000

    # The simulated clock makes the retention example reproducible.
    def clock():
        return now

    with MemoryDB(path, policy=Policy(budget_bytes=32_768, cold_after_s=60), clock=clock) as db:
        db.remember(
            local("Keys by the front door", "钥匙在玄关"),
            fact="keys.location",
            observed_at=now - 40,
            position=(0, 0, 1),
            vector=[0.9, 0.1, 0.0],
            space="demo",
        )
        # A tiny valid PPM image, not an actual camera capture.
        frame = b"P6\n32 32\n255\n" + bytes([224, 155, 45]) * 1024
        image = db.remember(
            local("Keys on the coffee table", "钥匙在客厅茶几上"),
            modality="image",
            payload=frame,
            metadata={"mime": "image/x-portable-pixmap", "sensor": "front"},
            episode="living-room",
            position=(2, 1, 0.6),
            observed_at=now - 10,
            fact="keys.location",
            confidence=0.92,
            importance=0.8,
            vector=[1, 0.2, 0],
            space="demo",
        )
        db.remember(
            local("Keys jingling", "听到钥匙声"),
            modality="audio",
            payload=b"\x00\x00" * 800,
            metadata={"format": "pcm_s16le", "sample_rate": 8000},
            episode="living-room",
            position=(2, 1.2, 0.6),
            observed_at=now - 12,
            vector=[0.6, 0.4, 0.1],
            space="demo",
        )
        # A delayed packet cannot override a newer observation.
        db.remember(
            local("Keys in the hallway", "钥匙在过道"),
            position=(1, 0.5, 0.8),
            fact="keys.location",
            observed_at=now - 20,
        )
        hits = db.search(
            local("keys", "钥匙"),
            vector=[1, 0.2, 0],
            space="demo",
            near=(2, 1, 0.5),
            radius=0.5,
            since=now - 15,
            until=now,
        )
        assert [m.modality for m in hits] == ["image", "audio"]
        print(local("Nearby observations", "附近的观测"), [m.text for m in hits])
        assert [m.id for m in db.search(fact="keys.location")] == [image]
        history = db.search(fact="keys.location", history=True, reinforce=False)
        print(
            local("Location history", "位置变更"),
            [m.text for m in sorted(history, key=lambda m: m.observed_at)],
        )
        now += 61
        print(local("Maintenance", "自动维护策略"), db.maintain())
    with MemoryDB(path, clock=clock) as db:
        assert db.read_payload(image) == frame
        assert db.get(image).cold
        print(local("After reopening", "重开数据库"), db.stats())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Replay the home robot memory example.")
    parser.add_argument(
        "--lang", choices=("en", "zh"), default="en", help="English (default) or 中文"
    )
    args = parser.parse_args()
    with TemporaryDirectory() as directory:
        run(Path(directory) / "robot.db", args.lang)
