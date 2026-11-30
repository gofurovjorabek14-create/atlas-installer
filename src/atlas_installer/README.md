# src/atlas_installer/

Python package (from the original `собрать_папку.py` and `дотесты.py`) that builds the stage folder for the Inno Setup script.
Run with `src/` on `sys.path`: `python -m atlas_installer stage` or `python -m atlas_installer retests`.
Layering: `pipeline` → `fsutil` → `config` (no cycles). Reads the Atlas source tree and the installed Atlas copy; writes only the stage folder.
