"""Compare the demo's results with labels.csv.

Run after `pileorder export` from this folder:  python score.py [out/results.csv]
Prints how often `category`, `for_kids` and `condition` match the labels, and every mismatch.
An empty `condition` label means the seller's text does not state it: the right answer is an empty field.
Rows with a photo use the clothing dataset's labels for `category` and `for_kids` (see ../clothing/SOURCE.md).
"""

from __future__ import annotations

import csv
import sys
from pathlib import Path

HERE = Path(__file__).parent
FIELDS = ("category", "for_kids", "condition")


def main() -> None:
    results_path = Path(sys.argv[1]) if len(sys.argv) > 1 else HERE / "out" / "results.csv"
    with (HERE / "labels.csv").open(encoding="utf-8", newline="") as f:
        gold = {r["sku"]: r for r in csv.DictReader(f)}
    with results_path.open(encoding="utf-8", newline="") as f:
        results = {r["id"]: r for r in csv.DictReader(f) if r["status"] == "done"}

    scored = [sku for sku in sorted(gold) if sku in results]
    hits = dict.fromkeys(FIELDS, 0)
    mismatches = []
    for sku in scored:
        got, want = results[sku], gold[sku]
        for field in FIELDS:
            if got[field].strip().lower() == want[field].strip().lower():
                hits[field] += 1
            else:
                mismatches.append(f"  {sku}: {field} {got[field]!r}, label {want[field]!r} ({got['title']})")

    n = len(scored)
    print(f"Scored {n} of {len(gold)} rows" + (f" ({len(gold) - n} without a result)" if n < len(gold) else ""))
    for field in FIELDS:
        print(f"{field} matches the label: {hits[field]}/{n}")
    if mismatches:
        print("Mismatches:")
        print("\n".join(mismatches))


if __name__ == "__main__":
    main()
