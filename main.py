#!/usr/bin/env python3
"""Write the Sunday Praline recipe to the entry output path."""

import os
from pathlib import Path

RECIPE = """Sunday Praline — an original inspired-by La Vie Est Belle blend for first-timers
Makes 40 g at 19%. Weigh these fragrance oils:
Base first: praline 1.5 g, vanilla 1.3 g, tonka bean 0.8 g, patchouli 0.5 g.
Heart next: iris 1.0 g, jasmine 0.7 g, orange blossom 0.5 g.
Top last: blackcurrant 0.8 g, pear 0.6 g.
Perfumer's alcohol 32.3 g. Total 40.0 g.
Use a dark glass bottle on a kitchen scale, tare between oils. Swirl after each layer, add alcohol, cap, shake 1 minute. Macerate 14-21 days cool and dark, shaking daily the first week. Sweetness deepens with rest; if alcohol bites, wait another week.
Safety: patch-test on inner wrist, wait a full 24 hours, and do not wear on irritated skin."""


def main() -> None:
    if not 1 <= len(RECIPE) <= 800:
        raise ValueError("recipe must be between 1 and 800 characters")
    target = (os.environ.get("ENTRY_OUT") or "").strip() or "/output/entry.txt"
    output = Path(target)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(RECIPE, encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
