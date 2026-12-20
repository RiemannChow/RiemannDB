"""Replay a household search, consolidate sensor labels and inspect the evidence."""

from riemanndb import MemoryDB


def run():
    with MemoryDB(":memory:", clock=lambda: 100) as db:
        label = {"subject": "keys", "property": "location", "value": "table"}
        for modality, source, timestamp in [("image", "camera", 91), ("audio", "mic", 90.5)]:
            db.remember(
                "Keys on table",
                episode="arrival",
                modality=modality,
                source=source,
                observed_at=timestamp,
                metadata=label,
            )
        audio, image = db.replay_episode("arrival")
        assert db.associated(image.id)[0].id == audio.id
        summary = db.consolidate("arrival", "keys", "location", valid_for_s=300)
        assert len(db.trace(summary)) == 3
        answer = db.recall("keys", "location")
        print(answer.status, answer.value)
        db.manage_episode("arrival", "archive")
        removed = db.manage_episode("arrival", "purge")
        assert removed == 3
        print(db.recall("keys", "location").status)


if __name__ == "__main__":
    run()
