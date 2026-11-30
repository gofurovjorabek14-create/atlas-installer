# -*- coding: utf-8 -*-
"""Snapshot an Inno Setup stage folder into this repository.

Reads a prepared stage folder (read-only), copies the source-like files into
payload/ and writes tools/payload_manifest.json: every directory and file the
installer packs, with size, SHA-256 and modification time (Inno Setup stores
file times, so the manifest is what makes a byte-identical rebuild possible).

Heavy or binary files are not copied; they are listed in the manifest with
``source`` set to an asset group and must be supplied at build time
(see docs/EXTERNAL_ASSETS.md).

Usage:
    python -I tools/snapshot_stage.py --stage <stage dir> --cutoff-from <installer.exe>
"""
import argparse
import fnmatch
import hashlib
import json
import os
import shutil
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
PAYLOAD = REPO / "payload"
MANIFEST = REPO / "tools" / "payload_manifest.json"

# Mirrors the Excludes list of src/installer/content/files.iss (paths relative
# to the stage root, compared case-insensitively with forward slashes).
JUNK_NAMES = {"__pycache__", ".pytest_cache"}
JUNK_SUFFIXES = (".pyc", ".pyo", ".seed", ".log")
EXCLUDED_DIR_PATTERNS = [
    "*/data/ключи", "*/keys", "*/data/users", "*/data/поток", "*/data/webcache",
    "*/data/банк/платформа", "*/data/банк_как_настоящий/платформа",
    "window-profile", "*/window-profile", "webview2", "*/webview2",
]
EXCLUDED_FILE_NAMES = {"запуск_ошибка.txt"}

# Asset groups: files kept out of git (rule: no binaries, databases, weights,
# distributions or files larger than 50 MB in the repository).
LIMIT = 50 * 1024 * 1024


def asset_group(rel: str, size: int) -> str:
    low = rel.lower()
    if low.startswith(".venv/"):
        return "asset:python-runtime"
    if low.startswith("backend/wheels/"):
        return "asset:wheels"
    if low.endswith(".gguf"):
        return "asset:model"
    if low.endswith((".sqlite", ".db", ".sqlite3")):
        return "asset:demo-databases"
    if "/" not in low and low.endswith((".exe", ".dll")):
        return "asset:window-shell"
    if size > LIMIT:
        return "asset:large"
    return "repo"


def excluded(rel: str, is_dir: bool) -> bool:
    low = rel.lower()
    name = low.rsplit("/", 1)[-1]
    if name in JUNK_NAMES:
        return True
    if not is_dir and (name.endswith(JUNK_SUFFIXES) or name in EXCLUDED_FILE_NAMES):
        return True
    for pat in EXCLUDED_DIR_PATTERNS:
        if fnmatch.fnmatchcase(low, pat) or fnmatch.fnmatchcase("/" + low, pat):
            return True
        if any(fnmatch.fnmatchcase(low[: i], pat) for i in range(len(low)) if low[i] == "/"):
            return True
    return False


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--stage", required=True, type=Path)
    ap.add_argument("--cutoff-from", required=True, type=Path,
                    help="the compiled installer; anything created later is a post-build artifact")
    ap.add_argument("--no-copy", action="store_true", help="only rewrite the manifest")
    a = ap.parse_args()

    stage = a.stage.resolve()
    cutoff = a.cutoff_from.stat().st_mtime_ns
    dirs, files, skipped = [], [], []
    for root, dnames, fnames in os.walk(stage):
        rroot = Path(root).relative_to(stage).as_posix()
        rroot = "" if rroot == "." else rroot
        keep = []
        for d in sorted(dnames):
            rel = f"{rroot}/{d}" if rroot else d
            st = (Path(root) / d).stat()
            if excluded(rel, True) or st.st_ctime_ns > cutoff:
                skipped.append(rel + "/")
                continue
            keep.append(d)
            dirs.append(rel)
        dnames[:] = keep
        for fn in sorted(fnames):
            rel = f"{rroot}/{fn}" if rroot else fn
            p = Path(root) / fn
            st = p.stat()
            if excluded(rel, False) or st.st_ctime_ns > cutoff or st.st_mtime_ns > cutoff:
                skipped.append(rel)
                continue
            src = asset_group(rel, st.st_size)
            files.append({"path": rel, "size": st.st_size, "sha256": sha256(p),
                          "mtime_ns": st.st_mtime_ns, "source": src})
            if src == "repo" and not a.no_copy:
                dst = PAYLOAD / rel
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(p, dst)

    MANIFEST.write_text(json.dumps({"dirs": dirs, "files": files}, ensure_ascii=False, indent=1) + "\n",
                        encoding="utf-8", newline="\n")
    groups = {}
    for f in files:
        g = groups.setdefault(f["source"], [0, 0])
        g[0] += 1
        g[1] += f["size"]
    for g, (n, size) in sorted(groups.items()):
        print(f"{g:28} {n:6} files {size / 1048576:10.1f} MB")
    print("dirs:", len(dirs), "skipped (excluded or post-build):", len(skipped))
    for s in skipped:
        if "__pycache__" not in s and not s.endswith((".pyc", ".pyo")):
            print("  skipped:", s)
    return 0


if __name__ == "__main__":
    sys.exit(main())
