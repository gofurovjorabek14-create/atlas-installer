# tools/

- `build.py` — reassembles the original single-file sources, rebuilds the stage, compiles the installer (output in `dist/`).
- `snapshot_stage.py` — refreshes `payload/` and `payload_manifest.json` from a stage folder.
- `payload_manifest.json` — every installed file and directory with size, SHA-256, mtime and source (repo or asset group).
