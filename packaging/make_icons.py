#!/usr/bin/env python3
"""Make the app icons from one picture.

    python packaging/make_icons.py my_icon.png

Writes packaging/icon.icns (Mac) and packaging/icon.ico (Windows), which the
build scripts pick up automatically. Use a square PNG, ideally 1024 x 1024,
with a transparent background if you want a non-square shape.
"""
import sys
from pathlib import Path

from PIL import Image

HERE = Path(__file__).resolve().parent


def main() -> int:
    if len(sys.argv) != 2:
        print(__doc__)
        return 1
    src = Path(sys.argv[1]).expanduser()
    if not src.is_file():
        print(f"No picture found at {src}\n"
              "Tip: type the command, then drag the image from Finder into Terminal "
              "to paste its exact path.")
        return 1
    try:
        img = Image.open(src).convert("RGBA")
    except Exception as exc:
        print(f"Could not open {src.name} as a picture ({exc}). Use a PNG or JPG.")
        return 1
    w, h = img.size
    if w != h:                       # pad to a square, centred, transparent
        side = max(w, h)
        square = Image.new("RGBA", (side, side), (0, 0, 0, 0))
        square.paste(img, ((side - w) // 2, (side - h) // 2))
        img = square
        print(f"note: {src.name} is {w} x {h}; padded it to a square")
    if img.size[0] < 512:
        print(f"note: {src.name} is only {img.size[0]} px; 1024 px looks sharper on Macs")
    img = img.resize((1024, 1024), Image.LANCZOS)

    img.save(HERE / "icon.icns", format="ICNS")
    img.save(HERE / "icon.ico", format="ICO",
             sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
    print(f"wrote {HERE / 'icon.icns'}\nwrote {HERE / 'icon.ico'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
