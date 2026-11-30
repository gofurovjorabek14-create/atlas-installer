# payload/

Exactly what the installer copies into `{app}` (`%LOCALAPPDATA%\AtlasBankDev`), at the same relative paths, minus the heavy
files listed in `tools/payload_manifest.json` with an `asset:*` source (see `docs/EXTERNAL_ASSETS.md`).
Kept 1:1 on purpose: module import paths, `run_atlas.bat` and `start_pc.py` rely on this layout. This README is not installed.
