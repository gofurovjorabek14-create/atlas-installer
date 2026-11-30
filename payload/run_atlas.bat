@echo off
rem =====================================================================
rem  Atlas -- business profile of the shared tree. Since 2026-09-06 the gov
rem  packages (finint/linkgraph/integrity/metatron/sovereign) live in this
rem  tree again (one codebase, two products), but they are OFF here: no
rem  IKI_METATRON / IKI_FININT / ... below, so nothing imports them. The gov
rem  profile is run_metatron.bat, which sets those flags on top of these.
rem  ASCII only in this file: Cyrillic in .bat breaks cmd's parser.
rem =====================================================================
chcp 65001 >nul
setlocal
cd /d "%~dp0"
set PYTHONIOENCODING=utf-8

rem -- FLAGS LIVE IN ONE PLACE: backend\market-brain\start_pc.py
rem    (its default list, applied with setdefault). That file is what BOTH
rem    launchers run: this script, and the window shell Atlas.exe, which
rem    starts .venv\Scripts\pythonw.exe backend\market-brain\start_pc.py.
rem    Until 2026-10-09 the flags were listed here as well, and twelve of them
rem    (EVENTS_DAEMON, INTEGRATIONS_DAEMON, SCALE, MACRO, HYPOTHESES, ...) lived
rem    only here and inside Atlas.exe: a direct start_pc.py run (tests, manual
rem    start, the macOS build) came up without client sync. A guard test
rem    compares the launchers: backend\market-brain\tests\test_flagi_odno_mesto.py.
rem    To switch a contour off for one run, set IKI_<NAME>=0 before calling this
rem    script (setdefault keeps your value). Atlas.exe forces its own 24 flags
rem    to 1 regardless (verified by launching it), so for the window that
rem    override does not work.
rem    The open cabinet (ATLAS_OPEN=1) is in the same list: a deliberate product
rem    decision, not a disabled safeguard -- serve() still refuses to bind a
rem    network interface without a code. Keep the machine behind a private
rem    channel (VPN/Tailscale), never on the open internet.
rem
rem -- IKI_FEDERATION and IKI_INDUSTRY are OFF at a client by the owner's
rem    decision (decided 2026-10-09). Atlas.exe forces them on, and the shell is
rem    signed, so its strings are not patched: start_pc.py switches them back off
rem    when the window starts it. This script sets nothing. To keep one on at a
rem    particular install: set IKI_FEDERATION_ON=1 (or IKI_INDUSTRY_ON=1).

rem -- An existing .venv is NOT the same as a working one, and checking for the
rem    file was the bug. A folder copied off a flash drive carries the
rem    environment of the machine that built it: pyvenv.cfg points at THAT
rem    machine's Python (no such path -> the interpreter does not start at all),
rem    and the editable installs carry ABSOLUTE paths into that machine's Atlas
rem    folder, so iki_core resolves into a directory that does not exist here.
rem    On the owner's PC both copies are identical and this stayed invisible; on
rem    a client's laptop the platform came up half-built and failed later, in the
rem    middle of the demo -- while this script, seeing the file present, skipped
rem    the very setup that would have fixed it. So: check that the environment
rem    RUNS and resolves THIS tree (backend\market-brain\envcheck.py).
if not exist ".venv\Scripts\python.exe" goto :make_env
".venv\Scripts\python.exe" -c "import sys" >nul 2>nul
if errorlevel 1 goto :env_foreign
".venv\Scripts\python.exe" backend\market-brain\envcheck.py
if errorlevel 1 goto :env_relink
goto :run

:env_foreign
echo [setup] The bundled Python environment was built on another machine and
echo [setup] cannot run here. Setting it aside as .venv-foreign and rebuilding.
if exist ".venv-foreign" rmdir /s /q ".venv-foreign"
move ".venv" ".venv-foreign" >nul 2>nul
goto :make_env

:env_relink
echo [setup] The environment points at another folder -- re-linking it to this
echo [setup] one. Nothing is downloaded: the same vendored wheels are reused.
goto :install_pkgs

:make_env
echo [setup] First run: creating environment (1-2 min)...
python -m venv .venv
if errorlevel 1 (
    echo ERROR: Python not found. Install Python 3.10+ from python.org
    echo and check "Add Python to PATH" during installation.
    if not defined IKI_NOPAUSE pause
    exit /b 1
)

:install_pkgs
rem -- OFFLINE FIRST. A client contour has no internet, and an install step
rem    that needs one is an install step that fails. backend\wheels holds
rem    setuptools/wheel/numpy/llama-cpp for Python 3.10-3.14 (win_amd64), so a
rem    machine straight off a flash drive installs with the network unplugged.
rem    --no-build-isolation matters: without it pip builds the editable
rem    packages in a fresh env and fetches setuptools from PyPI anyway, and
rem    Python 3.12+ venvs no longer ship setuptools at all.
if not exist "backend\wheels\setuptools-*.whl" goto :online
echo [setup] Installing engine from vendored wheels (no internet needed)...
".venv\Scripts\python.exe" -m pip install --no-index --find-links backend\wheels setuptools wheel -q
".venv\Scripts\python.exe" -m pip install -e backend -q --no-build-isolation
".venv\Scripts\python.exe" -m pip install -e backend\market-brain -q --no-deps --no-build-isolation
rem -- pydantic + pyyaml serve atlas.core.llm (typed LLM contour). Optional:
rem    the engine core runs without them, so a failure here must not stop
rem    the install -- the contour just reports itself unavailable.
".venv\Scripts\python.exe" -m pip install --no-index --find-links backend\wheels pydantic pyyaml -q >nul 2>nul
goto :numpy

:online
echo [setup] Installing engine (no vendored wheels -- using the network)...
".venv\Scripts\python.exe" -m pip install -e backend -q
".venv\Scripts\python.exe" -m pip install -e backend\market-brain -q --no-deps
".venv\Scripts\python.exe" -m pip install pydantic pyyaml -q >nul 2>nul

:numpy
rem -- numpy is OPTIONAL: it only speeds up large populations, the engine runs
rem    in pure Python without it. Its wheel is version-specific, so a Python
rem    newer than this build knows about will not find one -- and that must not
rem    stop the install. Try the shipped wheel, then the network, then continue.
".venv\Scripts\python.exe" -m pip install --no-index --find-links backend\wheels numpy -q >nul 2>nul
if not errorlevel 1 goto :run
".venv\Scripts\python.exe" -m pip install numpy -q >nul 2>nul
if not errorlevel 1 goto :run
echo [setup] numpy unavailable for this Python -- Atlas runs in pure Python (slower on big runs).

:run
rem -- Local model engine, installed ON DEMAND and only when a model file is
rem    actually present. Checked on every launch, not just the first: the model
rem    travels BESIDE the installer (a 3 GB file does not fit inside a .NET
rem    assembly), so it can appear after the environment was already built.
rem    A MISSING model file is announced, not skipped in silence. Skipping it
rem    quietly is how the platform ended up saying "search runs without the
rem    LLM" with no reason given: the file simply never got copied off the USB
rem    folder, and nothing on screen ever said so.
if exist "backend\market-brain\models\*.gguf" goto :model_found
echo [setup] No model file in backend\market-brain\models -- Atlas runs WITHOUT
echo [setup] the local model. To enable it, copy the .gguf file from the
echo [setup] Atlas-USB folder into backend\market-brain\models and relaunch.
goto :launch

:model_found
".venv\Scripts\python.exe" -c "import llama_cpp" >nul 2>nul
if not errorlevel 1 goto :launch
echo [setup] Local model found -- installing its engine (offline)...
".venv\Scripts\python.exe" -m pip install --no-index --find-links backend\wheels llama-cpp-python -q
if errorlevel 1 echo [setup] Engine wheel unavailable -- Atlas runs without the local model.

:launch
rem -- Mass rollout hook. With ATLAS_SETUP_ONLY the launcher builds the Python
rem    environment and STOPS, without starting the server or opening a browser.
rem    Deploy-Atlas.ps1 needs exactly that: it must run the node self-check with
rem    the interpreter the product will actually use, and a rollout that leaves
rem    a server running on every machine it touched is not a rollout.
if defined ATLAS_SETUP_ONLY (
    echo [setup] Environment ready. ATLAS_SETUP_ONLY is set -- not starting.
    exit /b 0
)
".venv\Scripts\python.exe" backend\market-brain\start_pc.py
if not defined IKI_NOPAUSE pause
