# -*- coding: utf-8 -*-
"""Build tooling for atlas-installer.

Subcommands (all output goes to dist/, which is git-ignored):

  sources    Reassemble the three original single-file sources from src/:
             dist/source/atlas-bank-dev.iss, собрать_папку.py, дотесты.py.
             --check DIR compares them byte-for-byte with the originals in DIR.
  stage      Rebuild the installer's stage folder in dist/stage from payload/
             plus the external assets (--assets DIR or ATLAS_ASSETS_DIR),
             verifying SHA-256 and restoring file times from the manifest.
  installer  Compile dist/source/atlas-bank-dev.iss against dist/stage with the
             Inno Setup compiler (--iscc PATH or ISCC env) into dist/out/.
  all        sources + stage + installer.

Nothing here runs the installer or the Atlas application.
"""
import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
SRC = REPO / "src"
PAYLOAD = REPO / "payload"
MANIFEST = REPO / "tools" / "payload_manifest.json"
DIST = REPO / "dist"

PKG_BLOCK = re.compile(rb"# <split:package-only>\n.*?# </split:package-only>\n", re.S)
INCLUDE = re.compile(rb'^#include "([^"]+)"\n', re.M)

# Order of parts in each original file (see docs/ORIGIN_MAP.md).
PY_SOURCES = {
    "собрать_папку.py": [
        "atlas_installer/config/rules.py",
        "atlas_installer/fsutil/copying.py",
        "atlas_installer/pipeline/stage.py",
    ],
    "дотесты.py": ["atlas_installer/pipeline/retests.py"],
}
ISS_MAIN = "installer/atlas-bank-dev.iss"
ISS_NAME = "atlas-bank-dev.iss"


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def expand_includes(path: Path) -> bytes:
    data = path.read_bytes()

    def repl(m):
        inc = path.parent / m.group(1).decode("utf-8").replace("\\", "/")
        return expand_includes(inc)
    return INCLUDE.sub(repl, data)


def cmd_sources(check: Path | None) -> int:
    out = DIST / "source"
    out.mkdir(parents=True, exist_ok=True)
    built = {ISS_NAME: expand_includes(SRC / ISS_MAIN)}
    for name, parts in PY_SOURCES.items():
        built[name] = b"".join(PKG_BLOCK.sub(b"", (SRC / p).read_bytes()) for p in parts)
    bad = 0
    for name, data in built.items():
        (out / name).write_bytes(data)
        line = f"{name:24} {hashlib.sha256(data).hexdigest()}"
        if check:
            orig = check / name
            same = orig.exists() and orig.read_bytes() == data
            line += "  == original" if same else "  DIFFERS from original"
            bad += not same
        print(line)
    return 1 if bad else 0


def cmd_stage(assets: Path | None) -> int:
    man = json.loads(MANIFEST.read_text(encoding="utf-8"))
    stage = DIST / "stage"
    if stage.exists():
        shutil.rmtree(stage)
    for d in man["dirs"]:
        (stage / d).mkdir(parents=True, exist_ok=True)
    missing, mismatched, changed = [], [], []
    for f in man["files"]:
        if f["source"] == "repo":
            src = PAYLOAD / f["path"]
        else:
            if assets is None:
                missing.append(f["path"])
                continue
            src = assets / f["path"]
        if not src.exists():
            missing.append(f["path"])
            continue
        dst = stage / f["path"]
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dst)
        if sha256(dst) != f["sha256"]:
            (changed if f["source"] == "repo" else mismatched).append(f["path"])
        os.utime(dst, ns=(f["mtime_ns"], f["mtime_ns"]))
    print(f"stage: {len(man['files'])} files, {len(man['dirs'])} dirs -> {stage}")
    for p in changed:
        print("  payload differs from the original stage (documented change):", p)
    for p in mismatched:
        print("  ASSET HASH MISMATCH:", p)
    for p in missing[:20]:
        print("  MISSING:", p)
    if len(missing) > 20:
        print(f"  ... and {len(missing) - 20} more missing")
    return 1 if (missing or mismatched) else 0


def find_iscc(explicit: str | None) -> Path:
    cands = [explicit, os.environ.get("ISCC"),
             os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs", "Inno Setup 6", "ISCC.exe"),
             r"C:\Program Files (x86)\Inno Setup 6\ISCC.exe", r"C:\Program Files\Inno Setup 6\ISCC.exe"]
    for c in cands:
        if c and Path(c).exists():
            return Path(c)
    sys.exit("ISCC.exe not found: install Inno Setup 6 or pass --iscc")


def cmd_installer(iscc: str | None) -> int:
    src = DIST / "source" / ISS_NAME
    stage = DIST / "stage"
    out = DIST / "out"
    if not src.exists() or not stage.exists():
        sys.exit("run `sources` and `stage` first")
    out.mkdir(parents=True, exist_ok=True)
    text = src.read_bytes()
    # The script pins the build machine's folders; point them at dist/ for this build only.
    for name, folder in ((b"Src", stage), (b"Out", out)):
        line = b'#define ' + name + b' "' + str(folder).encode("utf-8") + b'"'
        text = re.sub(rb'^#define ' + name + rb' "[^"]*"', lambda _m, ln=line: ln, text, flags=re.M)
    build_iss = DIST / "build" / ISS_NAME
    build_iss.parent.mkdir(parents=True, exist_ok=True)
    build_iss.write_bytes(text)
    r = subprocess.run([str(find_iscc(iscc)), "/Q", str(build_iss)])
    if r.returncode:
        return r.returncode
    exe = out / "Atlas-Bank-Dev-Setup-x64.exe"
    print(f"installer: {exe}\n  size {exe.stat().st_size}\n  sha256 {sha256(exe)}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=["sources", "stage", "installer", "all"])
    ap.add_argument("--check", type=Path, help="folder with the original single-file sources")
    ap.add_argument("--assets", type=Path, default=os.environ.get("ATLAS_ASSETS_DIR"),
                    help="folder with external assets laid out by stage-relative path")
    ap.add_argument("--iscc", help="path to ISCC.exe")
    a = ap.parse_args()
    assets = Path(a.assets) if a.assets else None
    rc = 0
    if a.command in ("sources", "all"):
        rc |= cmd_sources(a.check)
    if a.command in ("stage", "all"):
        rc |= cmd_stage(assets)
    if a.command in ("installer", "all") and rc == 0:
        rc |= cmd_installer(a.iscc)
    return rc


if __name__ == "__main__":
    sys.exit(main())
