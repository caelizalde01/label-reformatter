SLIDE LABEL RENAMER 3 — HOW TO INSTALL
======================================

Everything the app needs is included. You do not need to install Python,
Java or anything else.


MAC  (Apple-silicon Macs: M1, M2, M3, M4 ...)
---------------------------------------------
1. Open the file  Slide-Label-Renamer-3-mac-arm64.dmg
2. Drag "Slide Label Renamer 3" onto the Applications folder.
3. Open it from Applications (or Launchpad).

The first time only, the Mac may say it "cannot verify" the app, because it
was made in the lab rather than bought from a company:
   a. Click "Done" (not "Move to Trash").
   b. Open System Settings > Privacy & Security.
   c. Scroll down to the message about "Slide Label Renamer 3" and click
      "Open Anyway", then confirm.
After that it opens normally.


WINDOWS  (Windows 10 or 11, 64-bit)
-----------------------------------
1. Double-click  Slide-Label-Renamer-3-Setup.exe
2. If Windows says "Windows protected your PC", click "More info", then
   "Run anyway".
3. Click through the installer (no administrator password needed).
4. Start it from the Start menu: "Slide Label Renamer 3".


USING IT
--------
1. Click "Browse..." and choose the folder with the scanner's files
   (Image_<n>.tif files, or .vsi files).
2. If there are .vsi files, it asks whether to convert them first — click Yes.
3. For each slide, check the name it read from the label, then press Enter.
   Fix the ID or date in the boxes first if anything is wrong.
4. Ctrl+Z undoes the last slide.


IF SOMETHING DOES NOT WORK
--------------------------
The app can check itself. Open Terminal (Mac) or Command Prompt (Windows)
and run:

  Mac:      "/Applications/Slide Label Renamer 3.app/Contents/MacOS/Slide Label Renamer 3" --selftest
  Windows:  "%LOCALAPPDATA%\Programs\Slide Label Renamer 3\Slide Label Renamer 3.exe" --selftest

Add a folder with a .vsi file after --selftest to test reading one. The
result is saved in your home folder as  slide_label_renamer3_selftest.txt
