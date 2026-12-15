#!/usr/bin/env python3
"""One formula, same face: reusable AI image prompt with triple lock."""
import os
from pathlib import Path

ENTRY = """CHARACTER LOCK — Mara Voss, 34: oval face, high cheekbones, straight dark brows, grey-green eyes, scar through left eyebrow, chin-length black bob, one silver streak left side, warm olive skin. Never change: face shape, scar/streak side, eye colour, age.
STYLE LOCK: photoreal editorial, 85mm, shallow depth of field, muted teal-and-amber palette, fine film grain, no text/watermark.
LIGHT LOCK: soft window key light camera-left, warm 3200K fill, gentle shadows, catchlight upper-left both eyes.
TEMPLATE: "Mara Voss [CHARACTER LOCK], [STYLE LOCK], [LIGHT LOCK], wearing {outfit}, {action} in {scene}, {props}, same face, same scar, same streak."
SCENES: 1) rainy neon alley, trench coat, clear umbrella. 2) sunlit Lisbon cafe, linen shirt, laughing over espresso. 3) snowy platform at dawn, wool coat, gripping a ticket.
CHECKLIST: scar/streak side correct? eye colour same? palette held? key light still camera-left? face/age identical x3? Any fail: regenerate, lock verbatim at prompt start."""


def output_path():
    raw = os.environ.get("ENTRY_OUT", "/output/entry.txt")
    p = Path(raw)
    if p.suffix == ".txt" or (p.exists() and p.is_file()):
        return p
    return p / "entry.txt"


def main():
    out = output_path()
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(ENTRY, encoding="utf-8")


if __name__ == "__main__":
    main()
