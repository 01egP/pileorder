"""Compare the demo's results with the dataset's own labels.

Run after `pileorder export` from this folder:  python score.py [out/results.csv]
Prints how often `category` and `for_kids` match `labels.csv`, and every mismatch.
"""

from __future__ import annotations

import csv
import sys
from pathlib import Path

HERE = Path(__file__).parent
RENAMED = {"Outwear": "Outerwear"}  # the dataset's class name → the store category used in this demo


def truthy(value: str) -> bool:
    return value.strip().lower() in {"true", "1", "yes"}


def main() -> None:
    results_path = Path(sys.argv[1]) if len(sys.argv) > 1 else HERE / "out" / "results.csv"
    with (HERE / "labels.csv").open(encoding="utf-8", newline="") as f:
        gold = {r["file"]: r for r in csv.DictReader(f)}
    with results_path.open(encoding="utf-8", newline="") as f:
        results = {r["id"]: r for r in csv.DictReader(f) if r["status"] == "done"}

    missing = sorted(set(gold) - set(results))
    category_hits = kids_hits = 0
    mismatches = []
    for name, want in sorted(gold.items()):
        got = results.get(name)
        if got is None:
            continue
        label = RENAMED.get(want["label"], want["label"])
        if got["category"] == label:
            category_hits += 1
        else:
            mismatches.append(f"  {name}: category {got['category']!r}, label {label!r} — {got['title']}")
        if truthy(got["for_kids"]) == truthy(want["kids"]):
            kids_hits += 1
        else:
            mismatches.append(f"  {name}: for_kids {got['for_kids']}, label {want['kids']} — {got['title']}")

    n = len(gold) - len(missing)
    print(f"Scored {n} of {len(gold)} photos" + (f" ({len(missing)} without a result)" if missing else ""))
    print(f"category matches the label: {category_hits}/{n}")
    print(f"for_kids matches the label: {kids_hits}/{n}")
    if mismatches:
        print("Mismatches:")
        print("\n".join(mismatches))


if __name__ == "__main__":
    main()
