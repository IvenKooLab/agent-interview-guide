"""Simulate a lost acknowledgement after local commit, using only sqlite3."""
import sqlite3
from contextlib import closing


def replay(deduplicate):
    with closing(sqlite3.connect(":memory:")) as db:
        db.executescript("""
            CREATE TABLE inbox(event_id TEXT PRIMARY KEY NOT NULL);
            CREATE TABLE usage(task TEXT PRIMARY KEY, units INTEGER NOT NULL);
            INSERT INTO usage VALUES ('t1', 0);
        """)
        # e1 commits but its acknowledgement is lost. e2 is a new charge.
        for event_id, units in [("e1", 8), ("e1", 8), ("e2", 3)]:
            with db:
                if deduplicate:
                    inserted = db.execute(
                        "INSERT INTO inbox VALUES (?) ON CONFLICT(event_id) DO NOTHING",
                        (event_id,),
                    )
                    if inserted.rowcount == 0:
                        continue
                changed = db.execute(
                    "UPDATE usage SET units = units + ? WHERE task = ?", (units, "t1")
                )
                if changed.rowcount != 1:
                    raise RuntimeError("unknown task")
        return db.execute("SELECT units FROM usage").fetchone()[0]


if __name__ == "__main__":
    before, after = replay(False), replay(True)
    print(f"without_inbox={before} with_inbox={after}")
    assert (before, after) == (19, 11)
