@echo off
cd /d "%~dp0"
python label_renamer3.py
if errorlevel 1 pause
