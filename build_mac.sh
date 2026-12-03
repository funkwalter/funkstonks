#!/bin/bash
# Builds a Mac version that runs without a Python installation: dist/funkSTONKS.app
# (run on a Mac; Apple Silicon and Intel each need their own build). Hand over
# the dist/funkSTONKS.app folder as a ZIP; on first start right-click -> Open
# (unsigned app). The database is created next to the app.
set -e
cd "$(dirname "$0")"
if [ ! -x ".venv/bin/python" ]; then python3 -m venv .venv; fi
.venv/bin/python -m pip install --quiet --upgrade pip
.venv/bin/python -m pip install --quiet -r requirements-build.txt
# the PyInstaller options live in funkstonks/release.py (shared with build.bat and the GitHub workflow)
.venv/bin/python -m funkstonks.release build
echo "Fertig: dist/funkSTONKS.app"
