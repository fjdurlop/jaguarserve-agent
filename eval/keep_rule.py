"""Keep the adapter or not? The small model with its adapter against the big model with the long prompt.

uv run python -m eval.keep_rule data/lora/results/<run>

Reads the summaries that eval.run_extract --summary wrote. The limits were fixed before the first training.
"""

import argparse
import json
import sys
from pathlib import Path

MAX_POINTS_LOWER = 1.0  # fields right
MIN_SPEED = 2.0  # times the sheets per second
# Test file: (title, group of the scores). Generated sheets count only in layouts never trained on.
SETS = {
    "test": ("clean sheets", "unseen layouts"),
    "test_scan": ("scans", "unseen layouts"),
    "hard_sheets_3": ("real texts and new sheets", "all"),
}


def verdict(big: dict, small: dict, group: str) -> list[tuple[bool, str]]:
    fields, target = (x["groups"][group]["field_score"] for x in (small, big))
    invented, limit = (x["groups"]["all"]["invented"] for x in (small, big))
    speed, base = small["sheets_per_s"], big["sheets_per_s"]
    target -= MAX_POINTS_LOWER
    return [
        (round(fields, 1) >= round(target, 1), f"fields right {fields:.1f} %, needs {target:.1f} %"),
        (invented <= limit, f"invented {invented:.1f} %, at most {limit:.1f} %"),
        (speed >= MIN_SPEED * base, f"{speed:.2f} sheets/s, needs {MIN_SPEED * base:.2f}"),
    ]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("run", type=Path)
    ap.add_argument("--big", default="14b-fewshot")
    ap.add_argument("--small", default="catalog-short")
    args = ap.parse_args(argv)
    keep = True
    for data, (label, group) in SETS.items():
        big, small = (
            json.loads((args.run / f"{name}-{data}.summary.json").read_text())
            for name in (args.big, args.small)
        )
        print(label)
        for ok, text in verdict(big, small, group):
            print(f"  {'ok  ' if ok else 'FAIL'} {text}")
            keep &= ok
    print("KEEP the adapter" if keep else "DO NOT KEEP the adapter")
    return 0 if keep else 1


if __name__ == "__main__":
    sys.exit(main())
