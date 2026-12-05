#!/bin/bash
cd "$(dirname "$0")"
PY=python3
[ -x ../labelAutomation/.venv/bin/python ] && PY=../labelAutomation/.venv/bin/python
exec "$PY" label_renamer3.py
