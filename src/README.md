# src/

Source of the Atlas Bank installer, split from the original build files.
- `installer/` — Inno Setup script (`atlas-bank-dev.iss` + include parts); compiled by ISCC.
- `atlas_installer/` — Python package that prepares the stage folder the script packs.
Neither depends on `payload/` at import time; `tools/build.py` ties them together.
