# Slide Label Renamer 3

For the export that writes two flat TIFF files per slide:

| File | Contents |
|---|---|
| `Image_<n>.tif` | the slide image |
| `Image_<n>_Overview.tif` | page 1: photo of the slide label; page 2: 2x overview (not needed) |

For each slide the app reads the ID and date from the label on **page 1 of
`Image_<n>_Overview.tif`**, converts `Image_<n>.tif` to

```
<slide ID>_<yymmdd>/<slide ID>_<yymmdd>.png
```

and then removes the overview file.

Example: label `CH-25-30-06` + `10/16/2026` →
`CH-25-30-06_261016/CH-25-30-06_261016.png`

## Install

Python 3.9+ with Tkinter.

```
pip install pillow rapidocr-onnxruntime
```

Without `rapidocr-onnxruntime` the app still runs, but you type the ID and
date in.

For `.vsi` files you also need:

* **Java** — the free Temurin build from <https://adoptium.net>.
* **bftools** — `bftools.zip` from
  <https://www.openmicroscopy.org/bio-formats/downloads/>, unzipped. The app
  looks in `~/bftools`; anywhere else, it asks for the folder once and
  remembers it.

## Olympus .vsi scans

If the directory has `.vsi` files that have not been converted yet, the app
asks whether to convert them first (there is also a **Convert N .vsi files to
TIFF…** button). Each one becomes `Image_<n>.tif` (the scan) and
`Image_<n>_Overview.tif` (the label photo), which then go through the steps
below like any other slide. It runs in the background, so slides that are
ready can be done meanwhile; the progress shows under the slide list, and the
same button stops it.

* The `.vsi` file and its `_<name>_` folder are only read — never changed,
  moved or deleted. The `_<name>_` folder must be beside the `.vsi`: it holds
  the scan itself.
* A `.vsi` named `Image_<n>.vsi` keeps its number; any other name gets the
  next free `Image_<n>`.
* The scan kept is the one with the finest pixel size (e.g. the 20x scan,
  not the 2x overview scan). The label is the image Bio-Formats calls
  `label`. If there is no label, the slide still appears; type the ID and
  date in.
* Converted `.vsi` files are remembered in `.label_renamer3_vsi.json` in the
  directory, so they are not offered again. A `.vsi` with a `.tif` of the same
  name beside it is also treated as done.
* Java's memory limit is 2 GB; set `"java_mem": "8g"` in the settings file if
  a very large scan fails with an out-of-memory error.

## Run

```
python label_renamer3.py
```

On Windows double-click `run_windows.bat`; on macOS, `run_mac.command`.

## How to use it

1. **Export directory** — paste or browse to the directory holding the
   `Image_<n>.tif` files. It is remembered next time.
2. The lowest-numbered slide is selected and its label is read. You see the
   label, upright, with a coloured highlight over each part of the ID and the
   date, and the new name with each part in the matching colour (same colours
   as version 2).
3. If it is right, press **Enter** (or the CONVERT button). It takes about
   five seconds per slide; the next slide is then selected, with its label
   already read.
4. If it is wrong, fix the **ID** or **Date** field first, or use
   **Manual name…**.

Keys: `Enter` convert · `F5` re-read the label · `Ctrl+M` manual name ·
`Ctrl+Z` undo the last slide · `F2` rescan.

## What happens to the files

* The PNG is lossless. Before anything is removed it is read back and
  compared pixel-for-pixel with the TIFF; if that fails, nothing is changed.
* The microscope's OME-XML metadata is copied into the PNG (text chunk
  `Description`) and the pixel size into the PNG's resolution field.
* `Image_<n>_Overview.tif` is removed, and so are any per-series leftovers
  of the same slide (`Image_<n>_s0.tif`, `Image_<n>_s1.tif`, … — what
  bfconvert/batchConvert writes when it converts every series of a .vsi).
* `Image_<n>.tif` is removed too, since the PNG replaces it. Untick
  **Remove Image_<n>.tif once converted** to keep it: it is then moved into
  the new folder beside the PNG instead.
* Removed files are not deleted straight away. They wait in a holding folder,
  `.label_renamer3_undo`, inside the export directory, and are deleted when
  the **next** slide is converted or the app is **closed**. Until then
  **Undo** puts the slide back exactly as it was. If the app is killed
  mid-way the holding folder is left behind with the last slide's originals
  in it.
* It refuses names that already exist, are empty, or are illegal on Windows.
* If the files were written in the last 10 seconds it asks first, in case the
  export is still running.
* A slide with no overview file can still be converted by typing the values
  in. Overview files with no matching `Image_<n>.tif` are ignored.

Settings live in `~/.slide_label_renamer3.json`.

## Building the installers (for whoever maintains the app)

The `packaging/` folder makes a stand-alone app with Python, the OCR engine,
a small Java runtime and Bio-Formats inside, so lab users install nothing
else. `packaging/INSTALL.md` is the instruction sheet to hand out with it.

**Mac** — on a Mac with Python (with Tkinter), a Java JDK (Temurin, from
<https://adoptium.net>) and bftools in `~/bftools`:

```
./packaging/build_mac.sh
```

Gives `packaging/dist/Slide-Label-Renamer-3-mac-<arch>.dmg` (about 175 MB).
It runs only on Macs with the same processor type as the one that built it:
build on an Apple-silicon Mac for M1–M4 Macs, on an Intel Mac for Intel ones.

**Windows** — on a 64-bit Windows PC with Python from python.org and, for a
proper installer, Inno Setup 6 (<https://jrsoftware.org/isinfo.php>):
double-click `packaging\build_windows.bat`. Java and bftools are downloaded
automatically if they are not on the PC. Gives
`packaging\dist\Slide-Label-Renamer-3-Setup.exe` (or a `.zip` without Inno
Setup). It installs per user, without admin rights.

**App icon** — run `python packaging/make_icons.py my_icon.png` (a square
PNG, ideally 1024 × 1024) before building. It writes `packaging/icon.icns`
and `packaging/icon.ico`, which both builds pick up automatically; without
them the app gets PyInstaller's default icon.

Both builds run the app's self-test at the end. You can run it any time:
`<app> --selftest [folder with a .vsi]`.

The apps are not signed with a paid Apple / Microsoft certificate, so the
first launch shows a warning; `INSTALL.md` explains how to get past it.

Licences: Bio-Formats is GPL v2, so if the app is shared outside the lab,
include this source folder with it. Temurin (GPL v2 + Classpath Exception)
and the Python libraries allow redistribution.
