"""Synthetic, already deduplicated line counts. None means not yet observable."""
from datetime import date, timedelta

as_of = date(2026, 5, 31)
# id, first shown (same-day acceptance), offered, accepted, merged, present at D30
rows = [
    ("a", "2026-04-01", 40, 40, 35, 28),
    ("b", "2026-04-02", 30, 10, 5, 2),
    ("c", "2026-04-03", 30, 0, 0, 0),
    ("d", "2026-05-25", 20, 20, 10, None),
]
assert len({r[0] for r in rows}) == len(rows)
mature = [r for r in rows if date.fromisoformat(r[1]) + timedelta(days=30) <= as_of]
for _, _, offered, accepted, merged, kept in mature:
    assert kept is not None and 0 <= kept <= merged <= accepted <= offered
def ratio(n, d):
    return f"{n/d:.1%}" if d else "N/A"
offered, accepted, merged, kept = [sum(r[i] for r in mature) for i in range(2, 6)]
print("mature", len(mature), "pending", len(rows)-len(mature))
print("suggestion", ratio(sum(r[3] > 0 for r in mature), len(mature)))
print("line", ratio(accepted, offered), "merge", ratio(merged, accepted))
print("D30/accepted", ratio(kept, accepted), "D30/merged", ratio(kept, merged))
print("D30/offered", ratio(kept, offered))
assert (offered, accepted, merged, kept) == (100, 50, 40, 30)
