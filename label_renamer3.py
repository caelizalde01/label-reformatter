#!/usr/bin/env python3
"""
Slide Label Renamer 3
=====================

The export now writes two flat TIFF files per slide:

    Image_<n>.tif            the slide image (page 1)
    Image_<n>_Overview.tif   page 1: photo of the slide label
                             page 2: 2x overview (not needed)

For each slide this app reads the label from page 1 of the overview file,
converts `Image_<n>.tif` to a PNG at

    <slide ID>_<yymmdd>/<slide ID>_<yymmdd>.png

and then removes the overview file (and, unless told to keep it, the
original `Image_<n>.tif`, which the PNG replaces).

Workflow
--------
1. Point the app at the directory that holds the `Image_<n>.tif` files.
2. The lowest-numbered slide is selected and its label is read. The label is
   shown with a coloured highlight over each part of the ID and the date, and
   the proposed name is shown with each part in the matching colour.
3. Check it, then press CONVERT (Enter). The PNG is written and checked
   pixel-for-pixel against the TIFF before anything is removed. The next
   slide is selected automatically.

Olympus .vsi scans
------------------
If the directory holds .vsi files that have not been converted, the app
offers to turn each into Image_<n>.tif + Image_<n>_Overview.tif first (using
Bio-Formats through Java), in the background. The scan kept is the one with
the finest pixel size; the label is the series named "label". The .vsi files
are only read. Converted ones are listed in `.label_renamer3_vsi.json`.

Nothing is written or removed until CONVERT is pressed. Removed files are
parked in a holding folder (`.label_renamer3_undo`) until the next slide is
converted or the app is closed, so Undo (Ctrl+Z) can put the last slide back
exactly as it was.

Cross-platform: Tkinter + Pillow, OCR by rapidocr-onnxruntime (pip only);
.vsi reading needs Java and bftools (bioformats_package.jar).
"""

from __future__ import annotations

import itertools
import json
import os
import platform
import queue
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk

APP_NAME = "Slide Label Renamer 3"
CONFIG_PATH = Path.home() / ".slide_label_renamer3.json"

IMAGE_FILE_RE = re.compile(r"^Image_?(\d+)\.tiff?$", re.IGNORECASE)   # the slide image
RENAMED_DIR_RE = re.compile(r"^.+_\d{6}$")          # <id>_<yymmdd>, already done
OVERVIEW_SUFFIXES = ("_Overview.tif", "_Overview.tiff")
HOLD_DIR = ".label_renamer3_undo"                   # removed files wait here for Undo
PNG_COMPRESS_LEVEL = 6

try:
    from PIL import Image, ImageDraw, ImageTk
    from PIL.PngImagePlugin import PngInfo

    # The slide images are ~9000 x 9000 px and the overview page is larger
    # still; these are the user's own files, not untrusted downloads.
    Image.MAX_IMAGE_PIXELS = None
except Exception:  # pragma: no cover - startup guard
    Image = ImageDraw = ImageTk = PngInfo = None  # type: ignore


# ------------------------------------------------------------------- colours

# One colour per part, in the order the parts appear in the folder name.
# ID parts: red, orange, yellow, then extras for longer IDs.
ID_COLOURS = ["#ff4d4d", "#ff922b", "#ffd43b", "#f783ac", "#63e6be", "#d0a676"]
# Date parts as printed on the label: month, day, year.
DATE_COLOURS = {"month": "#b17cff", "day": "#4dabf7", "year": "#51cf66"}
DATE_ORDER_ON_LABEL = ("month", "day", "year")
DATE_ORDER_IN_NAME = ("year", "month", "day")        # yymmdd
NAME_BG = "#1e1e1e"
NAME_DIM = "#9a9a9a"


def id_colour(index: int) -> str:
    return ID_COLOURS[index % len(ID_COLOURS)]


def hex_rgb(colour: str) -> tuple[int, int, int]:
    return tuple(int(colour[i:i + 2], 16) for i in (1, 3, 5))  # type: ignore


# --------------------------------------------------------------------- items
#
# An "item" in the list is either a slide still to do (the path of its
# Image_<n>.tif) or a finished <id>_<yymmdd> folder.


def is_pending(folder: Path) -> bool:
    """An Image_<n>.tif: a slide waiting to be converted."""
    return IMAGE_FILE_RE.match(folder.name) is not None


def is_renamed(folder: Path) -> bool:
    return not is_pending(folder) and RENAMED_DIR_RE.match(folder.name) is not None


def export_number(folder: Path) -> int:
    m = IMAGE_FILE_RE.match(folder.name)
    return int(m.group(1)) if m else -1


def folder_sort_key(folder: Path) -> tuple:
    """To do first (lowest export number first), then done, then anything else."""
    if is_pending(folder):
        return (0, export_number(folder), folder.name.lower())
    try:
        age = -folder.stat().st_mtime
    except OSError:
        age = 0.0
    return (1 if is_renamed(folder) else 2, age, folder.name.lower())


def find_label(item: Path) -> Path | None:
    """The Image_<n>_Overview.tif that goes with Image_<n>.tif, if it exists.

    Its first page is the photo of the slide label.
    """
    if not is_pending(item):
        return None
    wanted = {(item.stem + suffix).lower() for suffix in OVERVIEW_SUFFIXES}
    try:
        hits = [p for p in item.parent.iterdir()
                if p.name.lower() in wanted and p.is_file()]
    except OSError:
        return None
    return sorted(hits)[0] if hits else None


def find_leftovers(item: Path) -> list[Path]:
    """Extra per-series TIFFs left beside Image_<n>.tif by a bfconvert run
    that wrote every series (Image_<n>_s0.tif, Image_<n>_s1.tif, ...)."""
    if not is_pending(item):
        return []
    pattern = re.compile(rf"^{re.escape(item.stem)}_?s\d+\.tiff?$", re.IGNORECASE)
    try:
        hits = [p for p in item.parent.iterdir() if pattern.match(p.name) and p.is_file()]
    except OSError:
        return []
    return sorted(hits, key=lambda p: [int(t) if t.isdigit() else t.lower()
                                        for t in re.split(r"(\d+)", p.name)])


def describe_files(names: list[str]) -> str:
    """'a', 'a and b', or 'a, 4 series files and b' for status messages."""
    series = [n for n in names if re.search(r"_?s\d+\.tiff?$", n, re.I)
              and not n.lower().endswith("_overview.tif")]
    others = [n for n in names if n not in series]
    if len(series) > 2:
        others.insert(min(1, len(others)), f"{len(series)} series files ({series[0]} …)")
    else:
        others[min(1, len(others)):min(1, len(others))] = series
    return ", ".join(others[:-1]) + (" and " if len(others) > 1 else "") + others[-1]


def folder_age(path: Path) -> float:
    """Seconds since `path` was last written: for a slide, the newer of its
    image and overview files; for a folder, the newest file inside it."""
    try:
        newest = path.stat().st_mtime
        if path.is_dir():
            for root, _dirs, files in os.walk(path):
                for name in files:
                    try:
                        newest = max(newest, (Path(root) / name).stat().st_mtime)
                    except OSError:
                        pass
        else:
            overview = find_label(path)
            if overview is not None:
                newest = max(newest, overview.stat().st_mtime)
    except OSError:
        return -1.0
    return max(0.0, time.time() - newest)


# ------------------------------------------------------------- text clean-up

LETTER_TO_DIGIT = {
    "O": "0", "Q": "0", "D": "0",
    "I": "1", "L": "1", "|": "1", "!": "1",
    "Z": "2", "S": "5", "B": "8", "G": "6", "T": "7", "A": "4",
}


def clean_id(raw: str) -> str:
    """Normalise an OCR'd slide ID like 'G-26-04-01'."""
    txt = raw.upper()
    txt = txt.replace("—", "-").replace("–", "-").replace("_", "-")
    txt = re.sub(r"[^A-Z0-9\-]", "", txt)
    txt = re.sub(r"-{2,}", "-", txt).strip("-")
    if not txt:
        return ""
    parts = txt.split("-")
    out = [parts[0]]  # leading segment may legitimately be letters
    for part in parts[1:]:  # trailing segments are numeric on these labels
        out.append("".join(LETTER_TO_DIGIT.get(ch, ch) for ch in part))
    return "-".join(out)


def to_digits(raw: str) -> str:
    return "".join(LETTER_TO_DIGIT.get(ch, ch) for ch in raw.upper())


def make_yymmdd(month: str, day: str, year: str) -> tuple[str, str]:
    """Return (yymmdd, note). note is '' on success, else why it failed."""
    try:
        m, d, y = int(to_digits(month)), int(to_digits(day)), int(to_digits(year))
    except ValueError:
        return "", "could not parse the date digits"
    if y < 100:
        y += 2000
    if not 1 <= m <= 12:
        return "", f"month {m} out of range"
    if not 1 <= d <= 31:
        return "", f"day {d} out of range"
    return f"{y % 100:02d}{m:02d}{d:02d}", ""


INVALID_NAME_CHARS = set('<>:"/\\|?*')
RESERVED_WIN = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}


def validate_folder_name(name: str) -> str:
    if not name.strip():
        return "name is empty"
    if name != name.strip():
        return "name has leading/trailing spaces"
    bad = sorted(set(name) & INVALID_NAME_CHARS)
    if bad:
        return "illegal character(s): " + " ".join(bad)
    if name.rstrip(". ") != name:
        return "name may not end with '.' or a space (Windows)"
    if name.split(".")[0].upper() in RESERVED_WIN:
        return f"'{name}' is a reserved Windows name"
    if len(name) > 200:
        return "name is too long"
    return ""


# ------------------------------------------------------------ reading a label

DASHES = "—–−_~"
ID_RE = re.compile(r"[A-Z0-9]{1,4}(?:\s*-\s*[A-Z0-9]{1,4}){2,}")
GLUED_AGE_RE = re.compile(r"(?<=-\d\d)\d{1,2}\s*MO(?:S|NTHS?)?\b")
DATE_RE = re.compile(r"([0-9OIL]{1,2})\s*[/\\|]\s*([0-9OIL]{1,2})\s*[/\\|]\s*([0-9OIL]{4}|[0-9OIL]{2})")

OCR_SIDE = 1280        # longest side handed to the OCR engine
WORK_SIDE = 2600       # longest side kept for finding the individual characters
DISPLAY_SIDE = 1500    # longest side of the picture kept for the preview

Box = tuple[int, int, int, int]            # x0, y0, x1, y1


@dataclass
class Part:
    role: str          # "id" or "date"
    key: object        # id: segment index; date: "month" / "day" / "year"
    box: Box           # in display-image pixels


@dataclass
class LabelRead:
    """Everything worked out from one label photo."""

    display: object = None                 # PIL image, upright, cropped to the text
    parts: list[Part] = field(default_factory=list)
    id_text: str = ""
    date_text: str = ""                    # yymmdd
    raw_id: str = ""
    raw_date: str = ""
    note: str = ""                         # anything the user should know
    error: str = ""                        # the photo could not be opened at all
    exact_boxes: bool = True               # False: highlights are estimated


class OcrEngine:
    """rapidocr-onnxruntime: pip only, no separate program, no admin rights."""

    install_hint = "pip install rapidocr-onnxruntime"

    def __init__(self) -> None:
        self._engine = None
        self.problem = ""
        try:
            from rapidocr_onnxruntime import RapidOCR

            self._engine = RapidOCR()
        except Exception as exc:
            self.problem = f"{exc.__class__.__name__}: {exc}"

    @property
    def ok(self) -> bool:
        return self._engine is not None

    def read(self, img) -> list[tuple[Box, str]]:
        """Text lines found in `img`, as (bounding box, text)."""
        import numpy as np

        result, _ = self._engine(np.ascontiguousarray(np.array(img.convert("RGB"))))
        lines = []
        for item in result or []:
            quad, text = item[0], str(item[1])
            xs = [float(p[0]) for p in quad]
            ys = [float(p[1]) for p in quad]
            lines.append(((int(min(xs)), int(min(ys)), int(max(xs)), int(max(ys))), text))
        return lines


def normalise(text: str) -> str:
    """Upper-case and unify dashes WITHOUT changing the length, so positions
    in the result are positions in the OCR text."""
    out = text.upper()
    if len(out) != len(text):
        out = text
    for ch in DASHES:
        out = out.replace(ch, "-")
    return out


def load_label(path: Path):
    """Open the label photo (page 1 of the overview TIFF) at a workable size.

    Only the first page is decoded; the 2x overview on page 2 is never read.
    """
    with Image.open(path) as im:
        im.seek(0)
        img = im.convert("RGB")
    if max(img.size) > WORK_SIDE:
        img.thumbnail((WORK_SIDE, WORK_SIDE), Image.LANCZOS)
    return img


def turned(img, rotation: int):
    """`img` rotated clockwise by `rotation` degrees (a multiple of 90)."""
    op = {90: Image.ROTATE_270, 180: Image.ROTATE_180, 270: Image.ROTATE_90}.get(rotation % 360)
    return img.transpose(op) if op is not None else img


def otsu_level(hist: list[int]) -> int:
    total = sum(hist)
    if total == 0:
        return 128
    sum_all = sum(i * h for i, h in enumerate(hist))
    sum_b = 0.0
    w_b = 0
    best = 0.0
    level = 128
    for i in range(256):
        w_b += hist[i]
        if w_b == 0:
            continue
        w_f = total - w_b
        if w_f == 0:
            break
        sum_b += i * hist[i]
        between = w_b * w_f * (sum_b / w_b - (sum_all - sum_b) / w_f) ** 2
        if between > best:
            best = between
            level = i
    return level


def find_glyphs(img, box: Box) -> list[Box]:
    """The individual printed characters inside a text line, left to right.

    Returned in `img` coordinates. Each character on these labels is a single
    blob of ink (capitals, digits, '-' and '/'), so the blobs are the letters.
    """
    import cv2
    import numpy as np

    x0, y0, x1, y1 = box
    h = y1 - y0
    pad = max(2, int(h * 0.12))
    cx0, cy0 = max(0, x0 - pad), max(0, y0 - pad)
    cx1, cy1 = min(img.size[0], x1 + pad), min(img.size[1], y1 + pad)
    if cx1 - cx0 < 4 or cy1 - cy0 < 4:
        return []
    crop = img.crop((cx0, cy0, cx1, cy1)).convert("L")
    level = otsu_level(crop.histogram())
    ink = (np.array(crop) <= level).astype("uint8")
    if ink.mean() > 0.5:       # mostly "ink": not black text on a pale label
        return []
    count, _labels, stats, _centres = cv2.connectedComponentsWithStats(ink, connectivity=8)
    blobs: list[list[int]] = []
    for i in range(1, count):
        bx, by, bw, bh, area = (int(v) for v in stats[i])
        if max(bw, bh) < 0.14 * h or area < (0.04 * h) ** 2:
            continue                       # paper texture, dust
        if bh > 1.6 * h:
            continue                       # the label's edge, not a character
        blobs.append([bx, by, bx + bw, by + bh])
    blobs.sort(key=lambda b: b[0])
    merged: list[list[int]] = []
    for b in blobs:                        # re-join a character that broke in two
        if merged:
            a = merged[-1]
            overlap = min(a[2], b[2]) - max(a[0], b[0])
            if overlap > 0.6 * min(a[2] - a[0], b[2] - b[0]):
                merged[-1] = [min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3])]
                continue
        merged.append(b)
    return [(b[0] + cx0, b[1] + cy0, b[2] + cx0, b[3] + cy0) for b in merged]


def char_weight(ch: str) -> float:
    if ch.isspace():
        return 0.5
    if ch in "-/\\|":
        return 0.55
    if ch.isdigit():
        return 1.0
    return 1.25


def char_boxes(img, box: Box, text: str, span: tuple[int, int]) -> tuple[dict[int, Box], bool]:
    """Where each character of text[span] sits. Returns ({index: box}, exact)."""
    start, end = span
    wanted = [i for i in range(start, end) if not text[i].isspace()]
    everything = [i for i in range(len(text)) if not text[i].isspace()]
    try:
        glyphs = find_glyphs(img, box)
    except Exception:
        glyphs = []

    if glyphs and len(glyphs) == len(everything):
        lookup = dict(zip(everything, glyphs))
        return {i: lookup[i] for i in wanted}, True

    if glyphs:
        # the line holds more than the OCR text accounts for (a neighbouring
        # word, say): look for a run of characters of exactly the right length
        h = box[3] - box[1]
        groups: list[list[Box]] = [[glyphs[0]]]
        for g in glyphs[1:]:
            if g[0] - groups[-1][-1][2] > 0.8 * h:
                groups.append([g])
            else:
                groups[-1].append(g)
        fits = [grp for grp in groups if len(grp) == len(wanted)]
        if len(fits) == 1:
            return dict(zip(wanted, fits[0])), True

    # estimate: share the line out by typical character widths
    x0, y0, x1, y1 = box
    if glyphs:
        x0, x1 = min(g[0] for g in glyphs), max(g[2] for g in glyphs)
        y0, y1 = min(g[1] for g in glyphs), max(g[3] for g in glyphs)
    weights = [char_weight(ch) for ch in text]
    total = sum(weights) or 1.0
    out: dict[int, Box] = {}
    at = float(x0)
    for i, w in enumerate(weights):
        step = (x1 - x0) * w / total
        if start <= i < end and not text[i].isspace():
            out[i] = (int(at), y0, int(at + step), y1)
        at += step
    return out, False


def union(boxes: list[Box]) -> Box:
    return (min(b[0] for b in boxes), min(b[1] for b in boxes),
            max(b[2] for b in boxes), max(b[3] for b in boxes))


def interpret(lines: list[tuple[Box, str]]) -> dict:
    """Pick the slide ID and the date out of the text lines of one label."""
    found: dict = {}
    for box, text in sorted(lines, key=lambda ln: (ln[0][1], ln[0][0])):
        norm = normalise(text)
        if "date" not in found:
            m = DATE_RE.search(norm)
            if m:
                value, why = make_yymmdd(m.group(1), m.group(2), m.group(3))
                if value:
                    found["date"] = {"box": box, "text": text, "value": value,
                                     "raw": m.group(0), "span": m.span(),
                                     "spans": [m.span(1), m.span(2), m.span(3)]}
                    continue
        if "id" not in found:
            # The age printed after the ID ("CH-26-01-01   6mo") is sometimes
            # read with the gap missing ("CH-26-01-016mo"): blank it out.
            norm = GLUED_AGE_RE.sub(lambda g: " " * len(g.group(0)), norm)
            m = ID_RE.search(norm)
            if m and re.search(r"[A-Z]", m.group(0).split("-")[0] + "A"):
                value = clean_id(m.group(0))
                spans = [(m.start() + s.start(), m.start() + s.end())
                         for s in re.finditer(r"[A-Z0-9]+", m.group(0))]
                if value and len(spans) == len(value.split("-")):
                    found["id"] = {"box": box, "text": text, "value": value,
                                   "raw": m.group(0), "span": m.span(), "spans": spans}
    return found


def orientation_score(found: dict) -> int:
    """How well one rotation of a label read: 1 per value found, +1 if the
    label is the right way up.

    The OCR engine quietly reads upside-down and sideways text too, so finding
    both values does not prove the picture is upright. Upright means: both
    lines run across (wider than tall), and the ID, which is the top line on
    these labels, sits above the date, which is the bottom one.
    """
    score = len(found)
    if "id" in found and "date" in found:
        id_box, date_box = found["id"]["box"], found["date"]["box"]
        across = all((b[2] - b[0]) > 1.5 * (b[3] - b[1]) for b in (id_box, date_box))
        if across and id_box[3] <= date_box[1] + 0.5 * (date_box[3] - date_box[1]):
            score += 1
    return score


def read_label(path: Path, engine: OcrEngine | None, rotation_hint: int = 90) -> tuple[LabelRead, int]:
    """Read one label photo. Returns (result, rotation that worked)."""
    out = LabelRead()
    try:
        img = load_label(path)
    except Exception as exc:
        out.error = f"could not open {path.name} ({exc})"
        return out, rotation_hint

    if engine is None or not engine.ok:
        out.display = turned(img, rotation_hint)
        out.display.thumbnail((DISPLAY_SIDE, DISPLAY_SIDE), Image.LANCZOS)
        out.note = "no OCR engine — type the ID and date in"
        return out, rotation_hint

    best = None
    rotations = [rotation_hint] + [r for r in (90, 0, 270, 180) if r != rotation_hint]
    for rot in rotations:
        upright = turned(img, rot)
        small = upright.copy()
        small.thumbnail((OCR_SIDE, OCR_SIDE), Image.LANCZOS)
        scale = upright.size[0] / small.size[0]
        try:
            lines = engine.read(small)
        except Exception as exc:
            out.note = f"OCR failed ({exc})"
            lines = []
        lines = [(tuple(int(v * scale) for v in box), text) for box, text in lines]
        found = interpret(lines)
        score = orientation_score(found)
        if best is None or score > best[0]:
            best = (score, rot, upright, found, lines)
        if score == 3:                 # both read, and the right way up
            break
    _score, rot, upright, found, lines = best

    parts: list[Part] = []
    if "id" in found:
        f = found["id"]
        out.id_text, out.raw_id = f["value"], f["raw"]
        chars, exact = char_boxes(upright, f["box"], f["text"], f["span"])
        out.exact_boxes &= exact
        for k, (s, e) in enumerate(f["spans"]):
            boxes = [chars[i] for i in range(s, e) if i in chars]
            if boxes:
                parts.append(Part("id", k, union(boxes)))
    if "date" in found:
        f = found["date"]
        out.date_text, out.raw_date = f["value"], f["raw"]
        chars, exact = char_boxes(upright, f["box"], f["text"], f["span"])
        out.exact_boxes &= exact
        for key, (s, e) in zip(DATE_ORDER_ON_LABEL, f["spans"]):
            boxes = [chars[i] for i in range(s, e) if i in chars]
            if boxes:
                parts.append(Part("date", key, union(boxes)))

    missing = [name for key, name in (("id", "ID"), ("date", "date")) if key not in found]
    if missing and not out.note:
        out.note = "could not read the " + " or the ".join(missing) + " — type it in"

    # show just the printed part of the label, so the text is as big as possible
    W, H = upright.size
    if lines:
        x0, y0, x1, y1 = union([box for box, _t in lines])
        mx, my = int((x1 - x0) * 0.06) + 20, int((y1 - y0) * 0.12) + 20
        crop = (max(0, x0 - mx), max(0, y0 - my), min(W, x1 + mx), min(H, y1 + my))
    else:
        crop = (0, 0, W, H)
    display = upright.crop(crop)
    k = min(1.0, DISPLAY_SIDE / max(display.size))
    if k < 1.0:
        display = display.resize((max(1, int(display.size[0] * k)),
                                  max(1, int(display.size[1] * k))), Image.LANCZOS)
    for p in parts:
        bx0, by0, bx1, by1 = p.box
        p.box = (int((bx0 - crop[0]) * k), int((by0 - crop[1]) * k),
                 int((bx1 - crop[0]) * k), int((by1 - crop[1]) * k))
    out.display = display
    out.parts = parts
    return out, rot


def draw_highlights(display, parts: list[Part]):
    """The label picture with a translucent coloured box over each part."""
    base = display.convert("RGBA")
    layer = Image.new("RGBA", base.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(layer)
    line = max(2, base.size[1] // 160)
    for p in parts:
        colour = id_colour(p.key) if p.role == "id" else DATE_COLOURS[p.key]
        rgb = hex_rgb(colour)
        x0, y0, x1, y1 = p.box
        pad = max(3, (y1 - y0) // 10)
        rect = (x0 - pad, y0 - pad, x1 + pad, y1 + pad)
        draw.rectangle(rect, fill=rgb + (95,), outline=rgb + (255,), width=line)
    return Image.alpha_composite(base, layer).convert("RGB")


# ------------------------------------------------------------ TIFF -> PNG

PNG_MODES = {"1", "L", "LA", "P", "RGB", "RGBA", "I;16"}


def convert_slide(tif: Path, png: Path) -> None:
    """Write page 1 of `tif` to `png`, losslessly, and prove it.

    The PNG is written under a temporary name, read back and compared
    pixel-for-pixel with the TIFF, and only then given its real name. Raises
    on any problem, leaving no file behind. The TIFF is not modified.

    The microscope's OME-XML description is copied into the PNG as a text
    chunk, and the pixel size into the PNG's resolution field.
    """
    part = png.with_name(png.name + ".part")
    try:
        with Image.open(tif) as im:
            im.seek(0)
            xml = im.tag_v2.get(270) if hasattr(im, "tag_v2") else None
            img = im.copy()
        if img.mode not in PNG_MODES:
            img = img.convert("RGB")

        options: dict = {}
        if isinstance(xml, str) and xml.strip():
            try:                       # the tag is UTF-8 but arrives as Latin-1
                xml = xml.encode("latin-1").decode("utf-8")
            except UnicodeError:
                pass
            info = PngInfo()
            info.add_itxt("Description", xml)
            options["pnginfo"] = info
            size = [re.search(rf'PhysicalSize{axis}="([0-9.eE+-]+)"', xml) for axis in "XY"]
            unit = re.search(r'PhysicalSizeXUnit="([^"]*)"', xml)
            if all(size) and (unit is None or unit.group(1) in ("µm", "um")):
                try:
                    um = [float(m.group(1)) for m in size]
                    if min(um) > 0:
                        options["dpi"] = (25400.0 / um[0], 25400.0 / um[1])
                except ValueError:
                    pass

        with open(part, "wb") as fh:
            img.save(fh, format="PNG", compress_level=PNG_COMPRESS_LEVEL, **options)
            fh.flush()
            os.fsync(fh.fileno())

        with Image.open(part) as check:
            check.load()
            if check.mode != img.mode:
                check = check.convert(img.mode)
            same = check.size == img.size and check.tobytes() == img.tobytes()
        if not same:
            raise RuntimeError("the PNG read back differently from the TIFF")
        os.replace(part, png)
    except BaseException:
        try:
            part.unlink()
        except OSError:
            pass
        raise


# ------------------------------------------------------------ VSI -> TIFF
#
# Olympus .vsi scans are turned into the same two files the export writes,
#
#     Image_<n>.tif            the full-resolution scan
#     Image_<n>_Overview.tif   page 1: the slide label
#
# with Bio-Formats (the Java library behind bftools' bfconvert), so they then
# go through the normal steps. The .vsi file and its _<name>_ pixel-data
# folder are only read, never changed, moved or deleted.

VSI_RECORD = ".label_renamer3_vsi.json"      # which .vsi files were converted
VSI_TMP_PREFIX = ".vsi-convert-"
LABEL_WORDS = ("label",)
NOT_MAIN_WORDS = ("label", "overview", "macro", "thumbnail", "preview")
DEFAULT_JAVA_MEM = "2g"
NO_WINDOW = {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)} if os.name == "nt" else {}

JAVA_HINT = ("Java is needed to read .vsi files. Install the free Temurin Java from "
             "https://adoptium.net (or use the packaged version of this app, which "
             "includes it).")
BIOFORMATS_HINT = ("Bio-Formats (bftools) is needed to read .vsi files. Download "
                   "bftools.zip from https://www.openmicroscopy.org/bio-formats/downloads/, "
                   "unzip it, and choose that folder.")


def app_dir() -> Path:
    """Where bundled tools live: beside this script, or inside the packaged app."""
    if getattr(sys, "frozen", False):
        return Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent))
    return Path(__file__).resolve().parent


def companion_dir(vsi: Path) -> Path:
    """A .vsi holds the label; the scan itself is in the folder _<name>_ beside it."""
    return vsi.parent / f"_{vsi.stem}_"


def is_companion_dir(folder: Path) -> bool:
    name = folder.name
    return (len(name) > 2 and name.startswith("_") and name.endswith("_")
            and any((folder.parent / f"{name[1:-1]}{ext}").is_file() for ext in (".vsi", ".VSI")))


def _vsi_key(vsi: Path) -> list:
    st = vsi.stat()
    return [st.st_size, int(st.st_mtime)]


def load_vsi_record(base: Path) -> dict:
    try:
        data = json.loads((base / VSI_RECORD).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_vsi_record(base: Path, record: dict) -> None:
    path = base / VSI_RECORD
    tmp = path.with_name(path.name + ".part")
    tmp.write_text(json.dumps(record, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def pending_vsi(base: Path) -> list[Path]:
    """The .vsi files in `base` that have not been turned into TIFFs yet.

    A .vsi counts as done if this app converted it (it is in the record file)
    or if a TIFF of the same name is already beside it (exported by the
    scanner's own software).
    """
    record = load_vsi_record(base)
    out = []
    try:
        files = [p for p in base.iterdir() if p.suffix.lower() == ".vsi"
                 and not p.name.startswith(".") and p.is_file()]
    except OSError:
        return []
    for vsi in files:
        try:
            if record.get(vsi.name, {}).get("key") == _vsi_key(vsi):
                continue
        except OSError:
            continue
        if any((base / f"{vsi.stem}{ext}").exists() for ext in (".tif", ".tiff")):
            continue
        out.append(vsi)
    out.sort(key=lambda p: [(0, int(t), "") if t.isdigit() else (1, 0, t.lower())
                            for t in re.split(r"(\d+)", p.name)])
    return out


def _java_runs(java: Path) -> bool:
    try:
        result = subprocess.run([str(java), "-version"], capture_output=True, timeout=60,
                                stdin=subprocess.DEVNULL, **NO_WINDOW)
        return result.returncode == 0
    except Exception:
        return False


def find_java() -> str | None:
    """A working `java`: the one packaged with the app first, then the system's."""
    exe = "java.exe" if os.name == "nt" else "java"
    base = app_dir()
    found: list[Path] = [base / "runtime" / "bin" / exe,
                         base / "runtime" / "Contents" / "Home" / "bin" / exe]
    if os.environ.get("JAVA_HOME"):
        found.append(Path(os.environ["JAVA_HOME"]) / "bin" / exe)
    if sys.platform == "darwin":
        found += sorted(Path("/Library/Java/JavaVirtualMachines").glob("*/Contents/Home/bin/java"),
                        reverse=True)
        found.append(Path("/opt/homebrew/opt/openjdk/bin/java"))
    if os.name == "nt":
        for root in {os.environ.get("ProgramFiles", r"C:\Program Files"),
                     os.environ.get("ProgramW6432", r"C:\Program Files")}:
            for vendor in ("Eclipse Adoptium", "Java", "Microsoft", "Zulu"):
                found += sorted(Path(root, vendor).glob("*/bin/java.exe"), reverse=True)
    on_path = shutil.which("java")
    if on_path:
        found.append(Path(on_path))   # last: on macOS this may be a stub with no Java behind it
    seen = set()
    for java in found:
        if java in seen or not java.is_file():
            continue
        seen.add(java)
        if _java_runs(java):
            return str(java)
    return None


def find_bioformats(user_dir: str = "") -> Path | None:
    """bioformats_package.jar: packaged with the app, chosen by the user, or in ~/bftools."""
    dirs = [app_dir() / "bftools"]
    if user_dir:
        dirs += [Path(user_dir).expanduser(), Path(user_dir).expanduser() / "bftools"]
    dirs += [Path.home() / "bftools" / "bftools", Path.home() / "bftools"]
    on_path = shutil.which("bfconvert")
    if on_path:
        dirs.append(Path(on_path).resolve().parent)
    for d in dirs:
        jar = d / "bioformats_package.jar"
        if jar.is_file():
            return jar
    return None


class Cancelled(Exception):
    pass


@dataclass
class Series:
    index: int
    name: str = ""
    width: int = 0
    height: int = 0
    resolutions: int = 1
    flat: int = 0                  # bfconvert's index of this series' full-resolution image
    pixel_um: float | None = None  # physical pixel size
    thumbnail: bool = False

    @property
    def pixels(self) -> int:
        return self.width * self.height


SERIES_HEAD_RE = re.compile(r"^Series #(\d+)(?:\s+--\s+(.*?))?\s*:\s*$")
UNIT_TO_UM = {"µm": 1.0, "um": 1.0, "\u03bcm": 1.0, "mm": 1000.0, "nm": 0.001, "m": 1e6,
              "cm": 1e4, "Å": 1e-4}


def parse_series(text: str) -> list[Series]:
    """Series of a slide from `showinf -nopix -noflat -nometa -omexml` output."""
    series: list[Series] = []
    for raw in text.splitlines():
        line = raw.strip()
        m = SERIES_HEAD_RE.match(line)
        if m:
            series.append(Series(int(m.group(1)), (m.group(2) or "").strip()))
            continue
        if not series or "<" in line:
            continue
        s = series[-1]
        for key, attr in (("Resolutions", "resolutions"), ("Width", "width"), ("Height", "height")):
            m = re.match(rf"{key} = (\d+)", line)
            if m:
                setattr(s, attr, int(m.group(1)))
        if line.startswith("Thumbnail series = true"):
            s.thumbnail = True

    # names and pixel sizes from the OME-XML, one <Image> per series, in order
    xml_start = text.find("<OME")
    if xml_start >= 0:
        images = re.findall(r"<(?:\w+:)?Image\b([^>]*)>.*?<(?:\w+:)?Pixels\b([^>]*)>",
                            text[xml_start:], re.S)
        for s, (img_attrs, px_attrs) in zip(series, images):
            name = re.search(r'\bName="([^"]*)"', img_attrs)
            if name and not s.name:
                s.name = name.group(1)
            size = re.search(r'\bPhysicalSizeX="([0-9.eE+-]+)"', px_attrs)
            unit = re.search(r'\bPhysicalSizeXUnit="([^"]*)"', px_attrs)
            if size:
                try:
                    factor = UNIT_TO_UM.get(unit.group(1) if unit else "µm")
                    if factor:
                        s.pixel_um = float(size.group(1)) * factor
                except ValueError:
                    pass
    flat = 0
    for s in series:
        s.flat = flat
        flat += max(1, s.resolutions)
    return series


def choose_series(series: list[Series]) -> tuple[list[Series], Series | None]:
    """Which series are the scan(s) to keep, and which is the label photo.

    The label is the series named 'label'. The scans are the series with the
    finest pixel size (the highest magnification), so a 2x overview scan is
    never mistaken for the 20x one; series named label/overview/macro and
    thumbnails are never scans.
    """
    def named(s: Series, words) -> bool:
        return any(w in s.name.lower() for w in words)

    label = next((s for s in series if named(s, LABEL_WORDS)), None)
    scans = [s for s in series if not s.thumbnail and not named(s, NOT_MAIN_WORDS)]
    if not scans:
        scans = [s for s in series if s is not label and not s.thumbnail]
    if not scans:
        return [], label
    sized = [s for s in scans if s.pixel_um]
    if sized:
        finest = min(s.pixel_um for s in sized)
        scans = [s for s in sized if s.pixel_um <= finest * 1.5]
    else:
        mags = {}
        for s in scans:
            m = re.match(r"\s*(\d+(?:\.\d+)?)\s*x", s.name, re.I)
            if m:
                mags[s.index] = float(m.group(1))
        if mags:
            top = max(mags.values())
            scans = [s for s in scans if mags.get(s.index) == top]
        else:
            scans = [max(scans, key=lambda s: s.pixels)]
    return scans, label


class BioFormats:
    """Runs Bio-Formats' command-line tools (showinf / bfconvert) through Java."""

    def __init__(self, java: str, jar: Path, mem: str = DEFAULT_JAVA_MEM) -> None:
        self.java, self.jar, self.mem = java, jar, mem
        self.proc: subprocess.Popen | None = None

    def _command(self, program: str, args: list[str]) -> list[str]:
        classpath = f"{self.jar.parent}{os.pathsep}{self.jar}"   # the folder holds logback.xml
        return [self.java, f"-Xmx{self.mem}", "-Dbioformats_can_do_upgrade_check=false",
                "-Djava.awt.headless=true", "-cp", classpath, program, *args]

    def run(self, program: str, args: list[str], cancel: threading.Event) -> str:
        """Run one tool; return its output. Raises Cancelled or RuntimeError."""
        self.proc = subprocess.Popen(self._command(program, args), stdout=subprocess.PIPE,
                                     stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                     text=True, errors="replace", **NO_WINDOW)
        chunks: list[str] = []
        reader = threading.Thread(target=lambda: chunks.append(self.proc.stdout.read()),
                                  daemon=True)
        reader.start()
        try:
            while self.proc.poll() is None:
                if cancel.is_set():
                    self.proc.kill()
                    self.proc.wait()
                    raise Cancelled()
                time.sleep(0.2)
        finally:
            reader.join(timeout=5)
        out = "".join(chunks)
        if self.proc.returncode != 0:
            raise RuntimeError(self.error_line(out) or f"exit code {self.proc.returncode}")
        return out

    @staticmethod
    def error_line(out: str) -> str:
        lines = [ln.strip() for ln in out.splitlines()
                 if ln.strip() and not ln.startswith("Picked up JAVA_TOOL_OPTIONS")]
        for line in reversed(lines):   # Java prints a stack trace; the exception line says why
            if re.search(r"(Exception|Error)\b", line) and not line.startswith("at "):
                return line
        return lines[-1] if lines else ""

    def series(self, vsi: Path, cancel: threading.Event) -> list[Series]:
        out = self.run("loci.formats.tools.ImageInfo",
                       ["-nopix", "-noflat", "-nometa", "-omexml", "-no-upgrade", str(vsi)],
                       cancel)
        found = parse_series(out)
        if not found:
            raise RuntimeError("Bio-Formats found no images in it")
        return found

    def write(self, vsi: Path, flat: int, dest: Path, cancel: threading.Event) -> None:
        """Write one image (by flattened series index) as an uncompressed OME-TIFF."""
        self.run("loci.formats.tools.ImageConverter",
                 ["-no-upgrade", "-series", str(flat), "-tilex", "512", "-tiley", "512",
                  str(vsi), str(dest)], cancel)
        if not dest.is_file():
            raise RuntimeError("no file was written")


def next_image_number(base: Path, taken: set[int]) -> int:
    used = set(taken)
    try:
        for p in base.iterdir():
            m = re.match(r"^Image_?(\d+)(?:_Overview)?\.(?:tiff?|vsi)$", p.name, re.I)
            if m:
                used.add(int(m.group(1)))
    except OSError:
        pass
    n = 1
    while n in used:
        n += 1
    return n


def convert_vsi(bf: BioFormats, vsi: Path, cancel: threading.Event,
                say=lambda text: None) -> list[Path]:
    """Turn one .vsi into Image_<n>.tif (+ Image_<n>_Overview.tif with the label).

    Everything is written into a hidden folder first and moved into place
    only when complete, the overview before the image, so the app never sees
    a half-written slide. Returns the Image_<n>.tif files made.
    """
    base = vsi.parent
    if not companion_dir(vsi).is_dir():
        raise RuntimeError(f"its pixel-data folder {companion_dir(vsi).name} is not beside it")
    say(f"{vsi.name}: reading the slide…")
    series = bf.series(vsi, cancel)
    scans, label = choose_series(series)
    if not scans:
        raise RuntimeError("could not tell which image is the scan")
    tmp = base / f"{VSI_TMP_PREFIX}{os.getpid()}-{int(time.time() * 1000)}"
    tmp.mkdir()
    made: list[Path] = []
    try:
        label_tif = None
        if label is not None:
            say(f"{vsi.name}: writing the label…")
            label_tif = tmp / "label.ome.tif"
            bf.write(vsi, label.flat, label_tif, cancel)
        scan_tifs = []
        for i, scan in enumerate(scans, 1):
            what = f"scan {i} of {len(scans)}" if len(scans) > 1 else "the scan"
            say(f"{vsi.name}: writing {what} ({scan.width} × {scan.height} px)…")
            dest = tmp / f"scan{i}.ome.tif"
            bf.write(vsi, scan.flat, dest, cancel)
            scan_tifs.append(dest)

        m = re.match(r"^Image_?(\d+)$", vsi.stem, re.I)
        taken: set[int] = set()
        for i, scan_tif in enumerate(scan_tifs):
            if cancel.is_set():
                raise Cancelled()
            if i == 0 and m and not any((base / f"{vsi.stem}{ext}").exists()
                                        for ext in (".tif", "_Overview.tif")):
                stem = vsi.stem
            else:
                n = next_image_number(base, taken)
                taken.add(n)
                stem = f"Image_{n:02d}"
            if label_tif is not None:
                over = tmp / f"{stem}_Overview.tif"
                if i == len(scan_tifs) - 1:
                    os.replace(label_tif, over)
                else:
                    shutil.copyfile(label_tif, over)
                os.replace(over, base / over.name)
            target = base / f"{stem}.tif"
            os.replace(scan_tif, target)
            made.append(target)
        return made
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


class VsiConverter(threading.Thread):
    """Converts a list of .vsi files, one after another, off the UI thread.

    Reports through `events`: ("progress", text), ("done", vsi, [tifs]),
    ("failed", vsi, why), ("finished", cancelled).
    """

    def __init__(self, bf: BioFormats, files: list[Path]) -> None:
        super().__init__(daemon=True)
        self.bf, self.files = bf, files
        self.cancel = threading.Event()
        self.events: queue.Queue = queue.Queue()

    def run(self) -> None:
        cancelled = False
        for k, vsi in enumerate(self.files, 1):
            if self.cancel.is_set():
                cancelled = True
                break
            prefix = f"VSI {k}/{len(self.files)} — "
            try:
                made = convert_vsi(self.bf, vsi, self.cancel,
                                   lambda text: self.events.put(("progress", prefix + text)))
                try:
                    record = load_vsi_record(vsi.parent)
                    record[vsi.name] = {"key": _vsi_key(vsi), "made": [p.name for p in made],
                                        "when": time.strftime("%Y-%m-%d %H:%M:%S")}
                    save_vsi_record(vsi.parent, record)
                except OSError:
                    pass
                self.events.put(("done", vsi, made))
            except Cancelled:
                cancelled = True
                break
            except Exception as exc:
                self.events.put(("failed", vsi, f"{exc}"))
        self.events.put(("finished", cancelled))


# ---------------------------------------------------------- background reader


class Reader(threading.Thread):
    """Reads label photos off the UI thread, so the window never freezes.

    Tk is only ever touched from the main thread: this thread does the file
    and OCR work and hands finished results back through a queue.
    """

    def __init__(self) -> None:
        super().__init__(daemon=True)
        self.jobs: queue.PriorityQueue = queue.PriorityQueue()
        self.results: queue.Queue = queue.Queue()
        self._order = itertools.count()
        self._rotation = 90

    def request(self, key: tuple, path: Path, urgent: bool) -> None:
        self.jobs.put((0 if urgent else 1, next(self._order), key, path))

    def run(self) -> None:
        engine = OcrEngine()
        self.results.put(("engine", engine.problem))
        while True:
            _prio, _n, key, path = self.jobs.get()
            try:
                result, self._rotation = read_label(path, engine, self._rotation)
            except Exception as exc:  # never let one bad photo kill the thread
                result = LabelRead(error=f"could not read {path.name} ({exc})")
            self.results.put(("label", key, result))


# -------------------------------------------------------------------- the app


def load_config() -> dict:
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_config(data: dict) -> None:
    try:
        with open(CONFIG_PATH, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2)
    except Exception:
        pass


CACHE_LIMIT = 8        # label reads kept in memory
LOOK_AHEAD = 2         # folders after the current one read in advance


class App(ttk.Frame):
    def __init__(self, master: tk.Tk) -> None:
        super().__init__(master, padding=6)
        self.master.title(APP_NAME)
        self.grid(sticky="nsew")
        master.columnconfigure(0, weight=1)
        master.rowconfigure(0, weight=1)

        self.cfg = load_config()
        self.base_dir: Path | None = None
        self.folders: list[Path] = []
        self._known_names: set[str] = set()
        self.current_folder: Path | None = None
        self.current_key: tuple | None = None
        self.current_read: LabelRead | None = None
        self._cache: dict[tuple, LabelRead] = {}
        self._requested: set[tuple] = set()
        self._user_edited = {"id": False, "date": False}
        self._setting_field = False
        self._last_rename: dict | None = None
        self._busy = False                       # a conversion is running
        self._work: queue.Queue = queue.Queue()  # finished conversions
        self._vsi: VsiConverter | None = None    # .vsi -> TIFF conversion running
        self._vsi_asked: set[str] = set()        # directories already asked about
        self._vsi_made: set[Path] = set()        # TIFFs this app wrote from .vsi files
        self._vsi_failed: list[str] = []
        self._vsi_ok = 0
        self._vsi_pending: list[Path] = []
        self._photo = None
        self._fit_job = None
        self._scan_job = None
        self._poll_job = None

        self._build_ui()
        self._bind_keys()

        self.reader = Reader()
        self.reader.start()
        self._poll_results()

        last = self.cfg.get("last_dir", "")
        if last and Path(last).is_dir():
            self.dir_var.set(last)
            self.after(100, self.rescan)
        self._schedule_scan()

    # ------------------------------------------------------------------ layout
    def _build_ui(self) -> None:
        self.columnconfigure(1, weight=1)
        self.rowconfigure(1, weight=1)

        top = ttk.Frame(self)
        top.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 6))
        top.columnconfigure(1, weight=1)
        ttk.Label(top, text="Export directory:").grid(row=0, column=0, padx=(0, 6))
        self.dir_var = tk.StringVar()
        self.dir_entry = ttk.Entry(top, textvariable=self.dir_var)
        self.dir_entry.grid(row=0, column=1, sticky="ew")
        self.dir_entry.bind("<Return>", lambda _e: (self.rescan(), "break")[1])
        ttk.Button(top, text="Browse…", command=self.browse).grid(row=0, column=2, padx=4)
        ttk.Button(top, text="Rescan (F2)", command=self.rescan).grid(row=0, column=3)
        self.follow_var = tk.BooleanVar(value=bool(self.cfg.get("follow", True)))
        ttk.Checkbutton(top, text="Auto-select next", variable=self.follow_var,
                        command=self._persist).grid(row=0, column=4, padx=(8, 0))
        self.vsi_btn = ttk.Button(top, text="", command=self._vsi_button)
        self.vsi_btn.grid(row=0, column=5, padx=(8, 0))
        self.vsi_btn.grid_remove()          # shown only when there are .vsi files to convert

        left = ttk.Frame(self)
        left.grid(row=1, column=0, sticky="ns", padx=(0, 8))
        left.rowconfigure(1, weight=1)
        self.folders_label = ttk.Label(left, text="Slides")
        self.folders_label.grid(row=0, column=0, sticky="w")
        self.folder_list = tk.Listbox(left, width=26, height=12, exportselection=False,
                                      activestyle="none")
        self.folder_list.grid(row=1, column=0, sticky="ns")
        self.folder_list.bind("<<ListboxSelect>>", self._on_folder_select)
        sb = ttk.Scrollbar(left, orient="vertical", command=self.folder_list.yview)
        sb.grid(row=1, column=1, sticky="ns")
        self.folder_list.configure(yscrollcommand=sb.set)
        self.age_var = tk.StringVar(value="")
        ttk.Label(left, textvariable=self.age_var, wraplength=200,
                  foreground="#555").grid(row=2, column=0, columnspan=2, sticky="w", pady=(6, 0))
        self.vsi_var = tk.StringVar(value="")
        ttk.Label(left, textvariable=self.vsi_var, wraplength=200,
                  foreground="#1c5d99").grid(row=3, column=0, columnspan=2, sticky="w", pady=(6, 0))

        right = ttk.Frame(self)
        right.grid(row=1, column=1, sticky="nsew")
        right.columnconfigure(0, weight=1)
        right.rowconfigure(0, weight=1)

        # the label photo
        self.image_frame = tk.Frame(right, bg="#2b2b2b", height=260)
        self.image_frame.grid(row=0, column=0, sticky="nsew")
        self.image_frame.grid_propagate(False)
        self.image_frame.pack_propagate(False)
        self.image_label = tk.Label(self.image_frame, bg="#2b2b2b", fg="#bbbbbb",
                                    text="Pick the export directory to begin.")
        self.image_label.pack(expand=True, fill="both")
        self.image_frame.bind("<Configure>", self._on_image_resize)

        # the proposed name, each part in the colour of its highlight
        name_box = ttk.LabelFrame(right, text="New folder and .png name", padding=6)
        name_box.grid(row=1, column=0, sticky="ew", pady=(6, 0))
        name_box.columnconfigure(0, weight=1)
        self.name_text = tk.Text(name_box, height=1, wrap="none", bg=NAME_BG, fg=NAME_DIM,
                                 font=("TkFixedFont", 20, "bold"), relief="flat",
                                 padx=10, pady=8, highlightthickness=0, cursor="arrow",
                                 takefocus=False)
        self.name_text.grid(row=0, column=0, sticky="ew")
        self.name_text.tag_configure("dim", foreground=NAME_DIM)
        self.name_text.tag_configure("plain", foreground="#ffffff")
        for i, colour in enumerate(ID_COLOURS):
            self.name_text.tag_configure(f"id{i}", foreground=colour)
        for key, colour in DATE_COLOURS.items():
            self.name_text.tag_configure(key, foreground=colour)
        self.name_text.configure(state="disabled")
        self.preview_note = tk.Label(name_box, text="", justify="left", anchor="w",
                                     foreground="#a00")
        self.preview_note.grid(row=1, column=0, sticky="ew", pady=(4, 0))

        # editable values
        fields = ttk.Frame(right)
        fields.grid(row=2, column=0, sticky="ew", pady=(6, 0))
        ttk.Label(fields, text="ID:").grid(row=0, column=0, sticky="w")
        self.id_var = tk.StringVar()
        ttk.Entry(fields, textvariable=self.id_var, width=22).grid(row=0, column=1, padx=(4, 14))
        ttk.Label(fields, text="Date (yymmdd):").grid(row=0, column=2, sticky="w")
        self.date_var = tk.StringVar()
        ttk.Entry(fields, textvariable=self.date_var, width=10).grid(row=0, column=3, padx=(4, 14))
        self.highlight_var = tk.BooleanVar(value=bool(self.cfg.get("highlights", True)))
        ttk.Checkbutton(fields, text="Show highlights", variable=self.highlight_var,
                        command=self._highlights_toggled).grid(row=0, column=4)
        self.delete_var = tk.BooleanVar(value=bool(self.cfg.get("delete_tif", True)))
        ttk.Checkbutton(fields, text="Remove Image_<n>.tif once converted",
                        variable=self.delete_var,
                        command=self._delete_toggled).grid(row=0, column=5, padx=(14, 0))
        self.raw_var = tk.StringVar(value="")
        ttk.Label(fields, textvariable=self.raw_var, foreground="#666").grid(
            row=1, column=0, columnspan=6, sticky="w", pady=(3, 0))
        self.id_var.trace_add("write", lambda *_a: self._on_field_write("id"))
        self.date_var.trace_add("write", lambda *_a: self._on_field_write("date"))

        actions = ttk.Frame(right)
        actions.grid(row=3, column=0, sticky="ew", pady=(8, 0))
        actions.columnconfigure(0, weight=1)
        self.rename_btn = ttk.Button(actions, text="CONVERT to PNG + delete overview  (Enter)",
                                     command=self.do_rename)
        self.rename_btn.grid(row=0, column=0, sticky="ew", ipady=5)
        ttk.Button(actions, text="Re-read label (F5)",
                   command=self.reread).grid(row=0, column=1, padx=(6, 0))
        ttk.Button(actions, text="Manual name… (Ctrl+M)",
                   command=self.manual_rename).grid(row=0, column=2, padx=(6, 0))
        self.undo_btn = ttk.Button(actions, text="Undo (Ctrl+Z)", command=self.undo_rename,
                                   state="disabled")
        self.undo_btn.grid(row=0, column=3, padx=(6, 0))

        self.status_var = tk.StringVar(value="Pick the directory that holds the Image_<n>.tif files.")
        ttk.Label(self, textvariable=self.status_var, relief="sunken", anchor="w",
                  padding=3).grid(row=2, column=0, columnspan=2, sticky="ew", pady=(6, 0))

    def _bind_keys(self) -> None:
        m = self.master
        for seq in ("<Return>", "<KP_Enter>", "<Control-Return>", "<Control-KP_Enter>",
                    "<Control-r>", "<Control-R>"):
            m.bind(seq, lambda _e: self.do_rename())
        m.bind("<F5>", lambda _e: self.reread())
        m.bind("<F2>", lambda _e: self.rescan())
        m.bind("<Control-m>", lambda _e: self.manual_rename())
        m.bind("<Control-z>", lambda _e: self.undo_rename())

    def _persist(self) -> None:
        self.cfg.update({
            "last_dir": self.dir_var.get(),
            "follow": bool(self.follow_var.get()),
            "highlights": bool(self.highlight_var.get()),
            "delete_tif": bool(self.delete_var.get()),
        })
        save_config(self.cfg)

    def _delete_toggled(self) -> None:
        self._persist()
        self._update_preview()

    # ------------------------------------------------------------- directories
    def browse(self) -> None:
        start = self.dir_var.get() or str(Path.home())
        chosen = filedialog.askdirectory(title="Select the directory holding the Image_<n>.tif files",
                                         initialdir=start)
        if chosen:
            self.dir_var.set(chosen)
            self.rescan()

    @staticmethod
    def _list_folders(base: Path) -> list[Path]:
        """Slides still to do (their Image_<n>.tif) and the folders already made."""
        try:
            subs = [p for p in base.iterdir() if not p.name.startswith(".")
                    and ((p.is_dir() and not is_companion_dir(p))
                         or (is_pending(p) and p.is_file()))]
        except OSError:
            return []
        subs.sort(key=folder_sort_key)
        return subs

    def _fill_folder_list(self) -> None:
        self.folder_list.delete(0, tk.END)
        for i, p in enumerate(self.folders):
            self.folder_list.insert(tk.END, p.stem if is_pending(p) else f"✓ {p.name}")
            if self._last_rename and p == self._last_rename["new"]:
                colour = "#2f7a2f"        # the one just renamed
            elif is_pending(p):
                colour = "#000000"
            else:
                colour = "#8a8a8a"
            try:
                self.folder_list.itemconfig(i, foreground=colour)
            except tk.TclError:
                pass
        todo = sum(1 for p in self.folders if is_pending(p))
        text = f"Slides — {todo} to do" if todo else "Slides — all done"
        if self._vsi_pending:
            text += f"  (+{len(self._vsi_pending)} .vsi)"
        self.folders_label.configure(text=text)

    def next_pending(self) -> Path | None:
        return next((p for p in self.folders if is_pending(p)), None)

    def _highlight_row(self, folder: Path) -> None:
        if folder in self.folders:
            idx = self.folders.index(folder)
            self.folder_list.selection_clear(0, tk.END)
            self.folder_list.selection_set(idx)
            self.folder_list.see(idx)

    def rescan(self, keep_selection: bool = True) -> None:
        text = self.dir_var.get().strip().strip('"')
        if not text:
            self.status_var.set("Enter or browse to the directory holding the Image_<n>.tif files.")
            return
        base = Path(text).expanduser()
        if not base.is_dir():
            self.status_var.set(f"Not a directory: {base}")
            return
        if self._busy:
            return
        if self._vsi is not None and base != self.base_dir:
            self.status_var.set("Stop the .vsi conversion before changing directory.")
            return
        if self.base_dir is not None and base != self.base_dir:
            self._commit_last()          # Undo does not follow to another directory
        self.base_dir = base
        previous = self.current_folder
        self.folders = self._list_folders(base)
        self._known_names = {p.name for p in self.folders}
        self._vsi_pending = pending_vsi(base) if self._vsi is None else self._vsi_pending
        self._fill_folder_list()
        self._persist()
        self._update_vsi_ui()
        if self._vsi_pending and self._vsi is None and str(base) not in self._vsi_asked:
            self._vsi_asked.add(str(base))
            self.after(200, self._offer_vsi)

        if keep_selection and previous is not None and previous in self.folders:
            target = previous
        else:
            target = self.next_pending() or (self.folders[0] if self.folders else None)
        if target is None:
            self._select_folder(None)
            self.status_var.set(f"No Image_<n>.tif files in {base}")
            return
        self._highlight_row(target)
        if target != self.current_folder:
            self._select_folder(target)
        else:
            self._ensure_read()
        self._update_preview()

    def _schedule_scan(self) -> None:
        self._scan_job = self.after(2000, self._auto_scan)

    def _auto_scan(self) -> None:
        """Pick up folders (and label photos) that appear while the app is open."""
        try:
            if self.base_dir and self.base_dir.is_dir():
                found = self._list_folders(self.base_dir)
                if [p.name for p in found] != [p.name for p in self.folders]:
                    fresh = [p for p in found
                             if p.name not in self._known_names and is_pending(p)]
                    self.folders = found
                    self._known_names = {p.name for p in found}
                    self._fill_folder_list()
                    busy = self.current_folder in found and is_pending(self.current_folder)
                    nxt = self.next_pending()
                    if self.follow_var.get() and fresh and not busy and nxt is not None:
                        self._highlight_row(nxt)
                        self._select_folder(nxt)
                    elif self.current_folder in found:
                        self._highlight_row(self.current_folder)
                    elif self.current_folder is not None:
                        self._select_folder(nxt)
                        if nxt is not None:
                            self._highlight_row(nxt)
                if self._vsi is None:
                    found_vsi = pending_vsi(self.base_dir)
                    if [p.name for p in found_vsi] != [p.name for p in self._vsi_pending]:
                        self._vsi_pending = found_vsi
                        self._fill_folder_list()
                        self._update_vsi_ui()
                self._update_age()
                self._ensure_read()      # the label may only just have been written
        except Exception:
            pass
        finally:
            self._schedule_scan()

    def _on_folder_select(self, _event=None) -> None:
        if self._busy:                   # stay on the slide being converted
            if self.current_folder is not None:
                self._highlight_row(self.current_folder)
            return
        sel = self.folder_list.curselection()
        if sel and 0 <= sel[0] < len(self.folders):
            folder = self.folders[sel[0]]
            if folder != self.current_folder:
                self._select_folder(folder)

    def _select_folder(self, folder: Path | None) -> None:
        self.current_folder = folder
        self.current_key = None
        self.current_read = None
        self._user_edited = {"id": False, "date": False}
        self._set_field("id", "")
        self._set_field("date", "")
        self.raw_var.set("")
        self._show_message("" if folder is None else "Reading the label…")
        self._update_age()
        if folder is not None:
            self.status_var.set(f"Selected {folder.name}")
        self._ensure_read()
        self._update_preview()

    def _update_age(self) -> None:
        folder = self.current_folder
        if folder is None or not folder.exists():
            self.age_var.set("")
            return
        age = folder_age(folder)
        try:
            if is_pending(folder):
                what = f"{folder.stat().st_size / 1e6:.0f} MB; " + (
                    "overview found" if find_label(folder) else "NO overview file")
            else:
                what = f"{sum(len(f) for _r, _d, f in os.walk(folder))} file(s)"
        except OSError:
            what = ""
        if age < 0:
            self.age_var.set("")
        elif age < 15:
            self.age_var.set(f"⚠ {what}; last write {age:.0f}s ago — "
                             "export may still be running.")
        else:
            when = f"{age:.0f}s" if age < 90 else f"{age / 60:.1f} min"
            self.age_var.set(f"{what}; last write {when} ago.")

    # ------------------------------------------------------- reading the labels
    @staticmethod
    def _label_key(folder: Path) -> tuple | None:
        """Identifies one version of one label photo; None if there is none."""
        label = find_label(folder)
        if label is None:
            return None
        try:
            st = label.stat()
        except OSError:
            return None
        return (str(label), st.st_mtime_ns, st.st_size)

    def _request(self, key: tuple, urgent: bool) -> None:
        if key in self._cache or key in self._requested:
            return
        self._requested.add(key)
        self.reader.request(key, Path(key[0]), urgent)

    def _ensure_read(self) -> None:
        """Make sure the current folder's label is read (or being read), and
        get a head start on the next few."""
        folder = self.current_folder
        if folder is None:
            return
        key = self._label_key(folder)
        if key != self.current_key:
            self.current_key = key
            self.current_read = None
            if key is None and not is_pending(folder):
                self._show_message(f"{folder.name}\n\ndone")
                self._update_preview()
            elif key is None:
                self._show_message(f"No {folder.stem}_Overview.tif next to {folder.name}.\n"
                                   "Type the ID and date in, or use Manual name.")
                self._update_preview()
            elif key in self._cache:
                self._apply_read(self._cache[key])
            else:
                self._show_message("Reading the label…")
                self._request(key, urgent=True)
        ahead = [p for p in self.folders if is_pending(p) and p != folder][:LOOK_AHEAD]
        for p in ahead:
            k = self._label_key(p)
            if k is not None:
                self._request(k, urgent=False)

    def _poll_results(self) -> None:
        try:
            while True:
                item = self.reader.results.get_nowait()
                if item[0] == "engine":
                    if item[1]:
                        self.status_var.set(
                            "OCR engine not available — values must be typed in. "
                            f"Install it with: {OcrEngine.install_hint}   ({item[1]})")
                    continue
                _kind, key, result = item
                self._requested.discard(key)
                self._cache[key] = result
                while len(self._cache) > CACHE_LIMIT:
                    oldest = next(k for k in self._cache if k != self.current_key)
                    del self._cache[oldest]
                if key == self.current_key:
                    self._apply_read(result)
        except queue.Empty:
            pass
        except Exception:
            pass
        try:
            while self._vsi is not None:
                self._vsi_event(self._vsi.events.get_nowait())
        except queue.Empty:
            pass
        except Exception as exc:
            self.vsi_var.set(f"VSI conversion: unexpected error ({exc})")
        try:
            while True:
                ctx, problem = self._work.get_nowait()
                self._finish_convert(ctx, problem)
        except queue.Empty:
            pass
        except Exception as exc:
            self._busy = False
            self.status_var.set(f"Unexpected error after converting: {exc}")
            self._update_preview()
        finally:
            self._poll_job = self.after(80, self._poll_results)

    def _apply_read(self, result: LabelRead) -> None:
        self.current_read = result
        if result.error:
            self._show_message(result.error + "\nPress F5 to try again.")
            self.raw_var.set("")
            self._update_preview()
            return
        for key, value in (("id", result.id_text), ("date", result.date_text)):
            if value and not self._user_edited[key]:
                self._set_field(key, value)
        bits = []
        if result.raw_id or result.raw_date:
            bits.append(f"read from label:  '{result.raw_id}'   '{result.raw_date}'")
        if result.note:
            bits.append(result.note)
        if result.parts and not result.exact_boxes:
            bits.append("highlight positions are approximate")
        self.raw_var.set("   ·   ".join(bits))
        self._render_image()
        self._update_preview()
        if result.id_text and result.date_text:
            self.status_var.set(f"{self.current_folder.name}: label read — check the name, "
                                "then press Enter to convert.")
        else:
            self.status_var.set(f"{self.current_folder.name}: {result.note or 'label read'}")

    def reread(self) -> None:
        """F5: throw away what was read (and typed) and read the label again."""
        if self.current_folder is None or self._busy:
            return
        if self.current_key is not None:
            self._cache.pop(self.current_key, None)
        self._select_folder(self.current_folder)

    # -------------------------------------------------------- the label picture
    def _show_message(self, text: str) -> None:
        self._photo = None
        self.image_label.configure(image="", text=text)

    def _on_image_resize(self, _event=None) -> None:
        if self._fit_job:
            self.after_cancel(self._fit_job)
        self._fit_job = self.after(60, self._render_image)

    def _highlights_toggled(self) -> None:
        self._persist()
        self._render_image()

    def _render_image(self) -> None:
        self._fit_job = None
        result = self.current_read
        if result is None or result.display is None:
            return
        try:
            img = result.display
            if self.highlight_var.get() and result.parts:
                img = draw_highlights(img, result.parts)
            room_w = max(50, self.image_frame.winfo_width() - 8)
            room_h = max(50, self.image_frame.winfo_height() - 8)
            k = min(room_w / img.size[0], room_h / img.size[1])
            size = (max(1, int(img.size[0] * k)), max(1, int(img.size[1] * k)))
            if size != img.size:
                img = img.resize(size, Image.LANCZOS if k < 1 else Image.BICUBIC)
            self._photo = ImageTk.PhotoImage(img)
            self.image_label.configure(image=self._photo, text="")
        except Exception as exc:
            self._show_message(f"Could not draw the label ({exc})")

    # ---------------------------------------------------------------- the name
    def _set_field(self, key: str, value: str) -> None:
        """Write a value the app worked out, without marking it hand-edited."""
        self._setting_field = True
        try:
            (self.id_var if key == "id" else self.date_var).set(value)
        finally:
            self._setting_field = False

    def _on_field_write(self, key: str) -> None:
        if not self._setting_field:
            self._user_edited[key] = True
        self._update_preview()

    def proposed_name(self) -> str:
        sid = self.id_var.get().strip()
        date = self.date_var.get().strip()
        return f"{sid}_{date}" if sid and date else ""

    def _name_pieces(self) -> list[tuple[str, str]]:
        """The proposed name as (text, colour tag) pieces."""
        sid = self.id_var.get().strip()
        date = self.date_var.get().strip()
        pieces: list[tuple[str, str]] = []
        for i, seg in enumerate(sid.split("-")) if sid else []:
            if i:
                pieces.append(("-", "dim"))
            pieces.append((seg, f"id{i % len(ID_COLOURS)}"))
        pieces.append(("_", "dim"))
        if re.fullmatch(r"\d{6}", date):
            for i, key in enumerate(DATE_ORDER_IN_NAME):
                pieces.append((date[i * 2:i * 2 + 2], key))
        elif date:
            pieces.append((date, "plain"))
        return pieces

    def _update_preview(self) -> None:
        name = self.proposed_name()
        folder = self.current_folder
        problems = []
        if folder is None:
            problems.append("no folder selected")
        if not self.id_var.get().strip():
            problems.append("ID is empty")
        date = self.date_var.get().strip()
        if not date:
            problems.append("date is empty")
        elif not re.fullmatch(r"\d{6}", date):
            problems.append("date must be 6 digits (yymmdd)")
        if name:
            bad = validate_folder_name(name)
            if bad:
                problems.append(bad)
            if folder is not None:
                target = folder.parent / name
                if target.exists() and target != folder:
                    problems.append(f"'{name}' already exists in that directory")

        self.name_text.configure(state="normal")
        self.name_text.delete("1.0", tk.END)
        if folder is not None:
            self.name_text.insert(tk.END, f"{folder.name}  →  ", "dim")
            if not is_pending(folder):
                pass
            elif self.id_var.get().strip() or date:
                for text, tag in self._name_pieces():
                    self.name_text.insert(tk.END, text, tag)
            else:
                self.name_text.insert(tk.END, "—", "dim")
        self.name_text.configure(state="disabled")

        waiting = (folder is not None and self.current_key is not None
                   and self.current_read is None)
        if self._busy:
            self.preview_note.configure(text="converting to PNG and checking it…",
                                        foreground="#666")
            self.rename_btn.state(["disabled"])
        elif folder is not None and not is_pending(folder):
            self.preview_note.configure(text="✔ already converted", foreground="#666")
            self.rename_btn.state(["disabled"])
        elif waiting and problems:
            self.preview_note.configure(text="reading the label…", foreground="#666")
            self.rename_btn.state(["disabled"])
        elif problems:
            self.preview_note.configure(text="✖ " + "; ".join(problems), foreground="#a00")
            self.rename_btn.state(["disabled"])
        else:
            gone = [f"{folder.stem}_Overview.tif"] if self.current_key is not None else []
            gone += [p.name for p in find_leftovers(folder)]
            if self.delete_var.get():
                gone.append(folder.name)
            tail = (", then remove " + describe_files(gone)) if gone else ""
            if not self.delete_var.get():
                tail += f"; {folder.name} moves into the folder too"
            self.preview_note.configure(
                text=f"✔ ready — Enter will write {name}/{name}.png" + tail,
                foreground="#2f7a2f")
            self.rename_btn.state(["!disabled"])

    # ------------------------------------------------------ .vsi -> TIFF
    def _update_vsi_ui(self) -> None:
        if self._vsi is not None:
            self.vsi_btn.configure(text="Stop .vsi conversion")
            self.vsi_btn.grid()
        elif self._vsi_pending:
            n = len(self._vsi_pending)
            self.vsi_btn.configure(text=f"Convert {n} .vsi file{'s' * (n != 1)} to TIFF…")
            self.vsi_btn.grid()
            if not self.vsi_var.get().startswith("VSI:"):
                self.vsi_var.set(f"{n} .vsi scan{'s' * (n != 1)} not converted yet.")
        else:
            self.vsi_btn.grid_remove()
            if not self.vsi_var.get().startswith("VSI:"):
                self.vsi_var.set("")

    def _vsi_button(self) -> None:
        if self._vsi is not None:
            if messagebox.askyesno(APP_NAME, "Stop converting .vsi files?\n\nThe file being "
                                   "converted now is abandoned; the ones already done stay.",
                                   parent=self):
                self._vsi.cancel.set()
                self.vsi_var.set("VSI: stopping…")
            return
        self.start_vsi()

    def _offer_vsi(self) -> None:
        n = len(self._vsi_pending)
        if not n or self._vsi is not None:
            return
        names = "\n".join(f"    {p.name}" for p in self._vsi_pending[:8])
        if n > 8:
            names += f"\n    … and {n - 8} more"
        if messagebox.askyesno(
            APP_NAME,
            f"This directory has {n} .vsi scan{'s' * (n != 1)} that "
            f"{'have' if n != 1 else 'has'} not been converted yet:\n\n{names}\n\n"
            "Convert them to TIFF now, so their labels can be read?\n\n"
            "It runs in the background — slides that are ready can be done meanwhile. "
            "The .vsi files themselves are not changed.", parent=self):
            self.start_vsi()

    def _bioformats(self) -> BioFormats | None:
        """Find Java and Bio-Formats, asking for the bftools folder if needed."""
        self.status_var.set("Looking for Java and Bio-Formats…")
        self.update_idletasks()
        java = find_java()
        if java is None:
            messagebox.showerror(APP_NAME, JAVA_HINT, parent=self)
            return None
        jar = find_bioformats(self.cfg.get("bftools", ""))
        if jar is None:
            messagebox.showinfo(APP_NAME, BIOFORMATS_HINT, parent=self)
            chosen = filedialog.askdirectory(title="Choose the bftools folder", parent=self)
            if chosen:
                jar = find_bioformats(chosen)
                if jar is not None:
                    self.cfg["bftools"] = str(jar.parent)
                    save_config(self.cfg)
            if jar is None:
                self.status_var.set("Bio-Formats not found — .vsi files were not converted.")
                if chosen:
                    messagebox.showerror(APP_NAME, "bioformats_package.jar is not in that folder.",
                                         parent=self)
                return None
        return BioFormats(java, jar, str(self.cfg.get("java_mem", DEFAULT_JAVA_MEM)))

    def start_vsi(self) -> None:
        if self._vsi is not None or self.base_dir is None:
            return
        files = pending_vsi(self.base_dir)
        if not files:
            self._vsi_pending = []
            self._update_vsi_ui()
            return
        missing = [p.name for p in files if not companion_dir(p).is_dir()]
        files = [p for p in files if companion_dir(p).is_dir()]
        if missing:
            messagebox.showwarning(
                APP_NAME, "These .vsi files are skipped: the folder holding their scan "
                "(_<name>_) is not beside them. Copy that folder next to the .vsi and "
                "they can be converted:\n\n    " + "\n    ".join(missing[:10]), parent=self)
        if not files:
            return
        bf = self._bioformats()
        if bf is None:
            return
        self._vsi_failed, self._vsi_ok = [], 0
        self._vsi = VsiConverter(bf, files)
        self._vsi.start()
        self.vsi_var.set(f"VSI: starting ({len(files)} file{'s' * (len(files) != 1)})…")
        self.status_var.set(f"Converting {len(files)} .vsi file(s) in the background.")
        self._update_vsi_ui()

    def _vsi_event(self, event: tuple) -> None:
        kind = event[0]
        if kind == "progress":
            self.vsi_var.set("VSI: " + event[1].replace("VSI ", "", 1))
        elif kind == "done":
            self._vsi_ok += 1
            self._vsi_made.update(event[2])
            self._auto_scan_now()
        elif kind == "failed":
            self._vsi_failed.append(f"{event[1].name}: {event[2]}")
        elif kind == "finished":
            cancelled = event[1]
            self._vsi = None
            ok, failed = self._vsi_ok, self._vsi_failed
            text = f"{ok} .vsi file{'s' * (ok != 1)} converted"
            if failed:
                text += f", {len(failed)} failed"
            if cancelled:
                text += " (stopped)"
            if self.base_dir is not None:
                self._vsi_pending = pending_vsi(self.base_dir)
            self._fill_folder_list()
            self._update_vsi_ui()
            left = len(self._vsi_pending)
            self.vsi_var.set(text + "." + (f" {left} not converted." if left else ""))
            self.status_var.set(text + ".")
            self._auto_scan_now()
            if failed:
                messagebox.showwarning(APP_NAME, "These .vsi files could not be converted:\n\n"
                                       + "\n".join(failed[:12]), parent=self)

    def _auto_scan_now(self) -> None:
        if self._scan_job:
            try:
                self.after_cancel(self._scan_job)
            except Exception:
                pass
        self._auto_scan()

    # ------------------------------------------------------------- the convert
    def _set_busy(self, busy: bool, message: str = "") -> None:
        self._busy = busy
        if message:
            self.status_var.set(message)
        self._update_preview()

    def _commit_last(self) -> None:
        """Give up the chance to undo the last slide: its removed files, which
        were waiting in the holding folder, are deleted for good."""
        if self._last_rename is not None:
            shutil.rmtree(self._last_rename["hold"], ignore_errors=True)
        self._last_rename = None
        self.undo_btn.state(["disabled"])

    def _rename_to(self, new_name: str) -> bool:
        """Start converting the selected slide into <new_name>/<new_name>.png."""
        if self._busy:
            return False
        item = self.current_folder
        if item is None:
            messagebox.showwarning(APP_NAME, "No slide is selected.", parent=self)
            return False
        if not is_pending(item):
            messagebox.showinfo(APP_NAME, f"{item.name} has already been converted.", parent=self)
            return False
        if not item.exists():
            messagebox.showerror(APP_NAME, f"{item} no longer exists. Rescanning.", parent=self)
            self.rescan(keep_selection=False)
            return False
        if self.base_dir is None or item.parent != self.base_dir:
            messagebox.showerror(APP_NAME,
                                 "Refusing to convert: the selected file is not directly inside"
                                 f"\n{self.base_dir}", parent=self)
            return False
        bad = validate_folder_name(new_name)
        if bad:
            messagebox.showerror(APP_NAME, f"Cannot use that name: {bad}", parent=self)
            return False
        target = item.parent / new_name
        if target.exists():
            messagebox.showerror(APP_NAME, f"'{new_name}' already exists in {item.parent}.",
                                 parent=self)
            return False
        age = folder_age(item)
        if 0 <= age < 10 and item not in self._vsi_made:
            if not messagebox.askyesno(
                APP_NAME,
                f"{item.stem} was written {age:.0f} s ago — the export may "
                "still be running.\n\nConvert anyway?", parent=self,
            ):
                return False
        try:
            target.mkdir()
        except OSError as exc:
            messagebox.showerror(APP_NAME, f"Could not create the folder {new_name} — nothing "
                                           f"was changed:\n{exc}", parent=self)
            return False

        ctx = {"item": item, "overview": find_label(item), "leftovers": find_leftovers(item),
               "target": target,
               "png": target / f"{new_name}.png", "key": self.current_key,
               "delete_tif": bool(self.delete_var.get())}
        self._set_busy(True, f"Converting {item.name}  →  {new_name}/{new_name}.png …")
        threading.Thread(target=self._convert_worker, args=(ctx,), daemon=True).start()
        return True

    def _convert_worker(self, ctx: dict) -> None:
        """Runs off the UI thread; touches no Tk."""
        try:
            convert_slide(ctx["item"], ctx["png"])
            problem = ""
        except Exception as exc:
            problem = f"{exc.__class__.__name__}: {exc}"
        self._work.put((ctx, problem))

    def _finish_convert(self, ctx: dict, problem: str) -> None:
        item, target, png = ctx["item"], ctx["target"], ctx["png"]
        self._busy = False
        if problem:
            for leftover in (png, png.with_name(png.name + ".part")):
                try:
                    leftover.unlink()
                except OSError:
                    pass
            try:
                target.rmdir()
            except OSError:
                pass
            self._update_preview()
            self.status_var.set(f"{item.name} was NOT converted.")
            messagebox.showerror(
                APP_NAME, f"Could not convert {item.name} — nothing was changed:\n{problem}",
                parent=self)
            return

        # The PNG is written and verified. Only now take the originals away —
        # into the holding folder, so that Undo can bring them back.
        self._commit_last()
        hold = item.parent / HOLD_DIR
        shutil.rmtree(hold, ignore_errors=True)      # anything left by a crash
        todo: list[tuple[Path, Path]] = []
        if ctx["overview"] is not None:
            todo.append((ctx["overview"], hold / ctx["overview"].name))
        for extra in ctx.get("leftovers", []):
            if extra.exists():
                todo.append((extra, hold / extra.name))
        todo.append((item, (hold if ctx["delete_tif"] else target) / item.name))
        moves: list[tuple[Path, Path]] = []          # (where it is now, where it was)
        failed: list[str] = []
        for src, dst in todo:
            try:
                hold.mkdir(exist_ok=True)
                os.replace(src, dst)
                moves.append((dst, src))
            except OSError as exc:
                failed.append(f"{src.name}: {exc}")
        if failed:
            messagebox.showwarning(
                APP_NAME, f"{png.name} was written and checked, but these files could not be "
                "removed (are they open in another program?). Remove them by hand:\n\n"
                + "\n".join(failed), parent=self)

        if ctx["key"] is not None:
            self._cache.pop(ctx["key"], None)
        self._last_rename = {"new": target, "old": item, "png": png,
                             "moves": moves, "hold": hold}
        self.undo_btn.state(["!disabled"])
        self.current_folder = target
        self.rescan(keep_selection=True)

        removed = [was.name for now, was in moves if now.parent == hold]
        done = f"Converted  {item.name}  →  {target.name}/{png.name}"
        if removed:
            done += ", removed " + describe_files(removed)
        nxt = self.next_pending()
        if self.follow_var.get() and nxt is not None:
            self._highlight_row(nxt)
            self._select_folder(nxt)
            self.status_var.set(f"{done}.   Next up: {nxt.stem}")
        else:
            self._highlight_row(target)
            self._select_folder(target)
            self.status_var.set(f"{done}." + ("   Nothing left to convert." if nxt is None else ""))

    def do_rename(self) -> None:
        if "disabled" in self.rename_btn.state():
            why = self.preview_note.cget("text").lstrip("✖ ")
            if why:
                self.status_var.set("Not ready: " + why)
            return
        name = self.proposed_name()
        if name:
            self._rename_to(name)

    def manual_rename(self) -> None:
        if self._busy:
            return
        if self.current_folder is None or not is_pending(self.current_folder):
            messagebox.showwarning(APP_NAME, "Select a slide that is still to do.", parent=self)
            return
        suggested = self.proposed_name()
        answer = simpledialog.askstring(
            "Manual name",
            f"Folder and .png name for:\n{self.current_folder.name}\n\n(format: <ID>_<yymmdd>)",
            initialvalue=suggested, parent=self,
        )
        if answer and answer.strip():
            self._rename_to(answer.strip())

    def undo_rename(self) -> None:
        """Put the last slide back: originals out of the holding folder, PNG
        and its folder removed."""
        last = self._last_rename
        if not last or self._busy:
            return
        target, original, png = last["new"], last["old"], last["png"]
        missing = [now.name for now, _was in last["moves"] if not now.exists()]
        clash = [was.name for _now, was in last["moves"] if was.exists()]
        if missing or clash:
            why = (f"{', '.join(missing)} can no longer be found" if missing
                   else f"{', '.join(clash)} already exists again")
            messagebox.showerror(APP_NAME, f"Cannot undo: {why}.", parent=self)
            return
        if not original.exists() and not any(was == original for _n, was in last["moves"]):
            messagebox.showerror(APP_NAME, f"Cannot undo: {original.name} is gone.", parent=self)
            return
        try:
            for now, was in last["moves"]:
                os.replace(now, was)
        except OSError as exc:
            messagebox.showerror(APP_NAME, f"Undo failed part-way:\n{exc}\n\nThe original files "
                                           f"are in {original.parent} or in {last['hold']}.",
                                 parent=self)
            return
        try:
            png.unlink()
            target.rmdir()               # only succeeds if nothing else is in it
        except OSError as exc:
            messagebox.showwarning(APP_NAME, "The original files were put back, but "
                                             f"{target.name} could not be removed:\n{exc}",
                                   parent=self)
        shutil.rmtree(last["hold"], ignore_errors=True)
        self._last_rename = None
        self.undo_btn.state(["disabled"])
        self.current_folder = None
        self.rescan(keep_selection=False)
        if original in self.folders:
            self._highlight_row(original)
            self._select_folder(original)
        self.status_var.set(f"Undone — {original.name} and its overview are back.")


def _missing_pillow() -> None:
    msg = ("Pillow is required but is not installed.\n\nInstall it with:\n\n"
           f"    {Path(sys.executable).name} -m pip install pillow rapidocr-onnxruntime\n")
    try:
        root = tk.Tk()
        root.withdraw()
        messagebox.showerror(APP_NAME, msg)
        root.destroy()
    except Exception:
        pass
    print(msg, file=sys.stderr)
    sys.exit(1)


def self_test(folder: str = "") -> int:
    """`--selftest [DIR]`: check that OCR, Java and Bio-Formats work, without
    the window. With DIR, also read the series and label of the first .vsi
    there (nothing in DIR is changed). The report is printed and saved to
    ~/slide_label_renamer3_selftest.txt."""
    lines = [f"{APP_NAME} self-test", f"app folder: {app_dir()}"]
    ok = True

    def check(name, fn):
        nonlocal ok
        try:
            lines.append(f"[ok]   {name}: {fn()}")
        except Exception as exc:
            ok = False
            lines.append(f"[FAIL] {name}: {exc.__class__.__name__}: {exc}")

    engine = OcrEngine()
    check("OCR engine", lambda: "ready" if engine.ok else (_ for _ in ()).throw(
        RuntimeError(engine.problem)))
    java = find_java()
    jar = find_bioformats(load_config().get("bftools", ""))
    check("Java", lambda: java or (_ for _ in ()).throw(RuntimeError("not found")))
    check("Bio-Formats", lambda: str(jar) if jar else (_ for _ in ()).throw(RuntimeError("not found")))
    if folder and java and jar:
        vsis = sorted(Path(folder).expanduser().glob("*.vsi"))
        if not vsis:
            lines.append(f"[--]   no .vsi files in {folder}")
        else:
            vsi = vsis[0]
            bf = BioFormats(java, jar)
            cancel = threading.Event()
            box: dict = {}

            def series():
                found = bf.series(vsi, cancel)
                box["scans"], box["label"] = choose_series(found)
                return ", ".join(f"#{s.index} '{s.name}' {s.width}x{s.height}" for s in found)

            def label():
                if not box.get("label"):
                    raise RuntimeError("no label image in this .vsi")
                tmp = Path(tempfile.gettempdir()) / f"label_renamer3_selftest_{os.getpid()}.ome.tif"
                try:
                    bf.write(vsi, box["label"].flat, tmp, cancel)
                    result, _rot = read_label(tmp, engine)
                finally:
                    tmp.unlink(missing_ok=True)
                if result.error:
                    raise RuntimeError(result.error)
                return f"ID '{result.id_text}', date '{result.date_text}' {result.note}".strip()

            check(f"{vsi.name} series", series)
            check(f"{vsi.name} scan chosen", lambda: ", ".join(
                f"'{s.name}' {s.width}x{s.height}" for s in box.get("scans", [])) or "none")
            check(f"{vsi.name} label", label)
    lines.append("RESULT: " + ("all good" if ok else "something is missing — see above"))
    report = "\n".join(lines)
    print(report)
    try:
        (Path.home() / "slide_label_renamer3_selftest.txt").write_text(report + "\n",
                                                                       encoding="utf-8")
    except OSError:
        pass
    return 0 if ok else 1


def main() -> None:
    if "--selftest" in sys.argv:
        i = sys.argv.index("--selftest")
        sys.exit(self_test(sys.argv[i + 1] if len(sys.argv) > i + 1 else ""))
    if Image is None:
        _missing_pillow()
    if platform.system() == "Windows":  # crisper text on high-DPI laptops
        try:
            import ctypes

            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:
            pass
    root = tk.Tk()
    app = App(root)
    root.minsize(860, 560)
    root.update_idletasks()
    sw, sh = root.winfo_screenwidth(), root.winfo_screenheight()
    root.geometry(f"{max(860, min(1150, sw - 60))}x{max(560, min(720, sh - 90))}+30+30")

    def on_close() -> None:
        if app._busy:
            messagebox.showinfo(APP_NAME, "A slide is being converted — try again in a few "
                                          "seconds.", parent=app)
            return
        if app._vsi is not None:
            if not messagebox.askyesno(APP_NAME, "A .vsi file is being converted. Stop it "
                                                 "and quit?", parent=app):
                return
            app._vsi.cancel.set()
            app._vsi.join(timeout=15)
        app._commit_last()               # removed files are deleted for good here
        for job in (app._scan_job, app._poll_job, app._fit_job):
            if job:
                try:
                    app.after_cancel(job)
                except Exception:
                    pass
        app._persist()
        root.destroy()

    root.protocol("WM_DELETE_WINDOW", on_close)
    root.mainloop()


if __name__ == "__main__":
    main()
