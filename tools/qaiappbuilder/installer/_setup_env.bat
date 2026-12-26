@echo off
REM ---------------------------------------------------------------------
REM Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
REM SPDX-License-Identifier: BSD-3-Clause
REM ---------------------------------------------------------------------
REM _setup_env.bat - lean, network-tolerant environment setup for QAI Appbuilder.
REM
REM Differences from Setup.bat (which is left untouched):
REM   * network preflight + proxy / mirror profile (scripts\setup\net_config.ps1)
REM   * the vendor-deps.7z bundle is NOT used any more: every dependency comes from PyPI
REM     (ARM64 included). --with-vendor brings the old bundle back (ARM64 only)
REM   * only the pieces needed to run the server are installed by default;
REM     everything heavy is opt-in
REM   * same layout as Setup.bat, so Start.bat / qai.bat / Console.bat / Uninstall.bat
REM     work on the result unchanged:
REM       venv        <repo>\envs\.venv_<arch>_313   (removed with the program on uninstall)
REM       data        <repo>\data   (uv, aria2c, 7zr, config\host_arch, qai.db ...)
REM
REM Usage: installer\_setup_env.bat [options]     (--help for the list)

setlocal EnableExtensions
REM Make sure the Windows system tools (powershell, where, findstr, tar, curl ...) are found even when the
REM user's PATH lacks the system folders. Without this a missing powershell.exe is hidden by 2^>nul and shows
REM up as a misleading "could not read qairt_version" error. Only affects this cmd process.
if not defined SystemRoot set "SystemRoot=C:\Windows"
set "PATH=%SystemRoot%\System32;%SystemRoot%;%SystemRoot%\System32\Wbem;%SystemRoot%\System32\WindowsPowerShell\v1.0;%PATH%"
where powershell >nul 2>nul || ( echo [ERROR] powershell.exe not found. Add %%SystemRoot%%\System32\WindowsPowerShell\v1.0 to the system PATH, then re-run. & exit /b 1 )

REM Started from a PowerShell 7 terminal, PSModulePath lists the pwsh-7 module folders; every powershell.exe
REM (5.1) below then loads the incompatible 7.x Microsoft.PowerShell.Archive and Expand-Archive fails with
REM "Cannot find an overload for ExtractToDirectory". Unset, 5.1 rebuilds its own default module path.
set "PSModulePath="
REM Run state set by :uv_retry; never inherited from the caller's environment.
set "UR_BUILD_FAILED="
set "UR_ACCESS_DENIED="
REM This script lives in <root>\installer\ ; the project root is its parent directory.
for %%I in ("%~dp0..") do set "ROOT_DIR=%%~fI\"
cd /d "%ROOT_DIR%"
set "PYTHONPYCACHEPREFIX=%ROOT_DIR%data\caches\pycache"
REM Python output goes to a log file in the GUI; unbuffered keeps it in order with the uv output.
set "PYTHONUNBUFFERED=1"

REM ---- defaults -------------------------------------------------------------
set "FORCED_ARCH="
set "OPT_PROXY="
set "OPT_MIRROR=auto"
set "WITH_BROWSER=0"
set "WITH_ASTGREP=0"
set "WITH_APPS=0"
set "WITH_BUILDER=0"
set "WITH_VENDOR=0"
set "NO_PROBE=0"
set "NO_PAUSE=0"

:parse
if "%~1"=="" goto :parsed
if /i "%~1"=="--help"         goto :help
if /i "%~1"=="-h"             goto :help
if /i "%~1"=="/?"             goto :help
if /i "%~1"=="--no-pause"     ( set "NO_PAUSE=1"     & shift & goto :parse )
if /i "%~1"=="--no-probe"     ( set "NO_PROBE=1"     & shift & goto :parse )
if /i "%~1"=="--with-browser" ( set "WITH_BROWSER=1" & shift & goto :parse )
if /i "%~1"=="--with-astgrep" ( set "WITH_ASTGREP=1" & shift & goto :parse )
if /i "%~1"=="--with-apps"    ( set "WITH_APPS=1"    & shift & goto :parse )
if /i "%~1"=="--builder"      ( set "WITH_BUILDER=1" & shift & goto :parse )
if /i "%~1"=="--with-vendor"  ( set "WITH_VENDOR=1"  & shift & goto :parse )
if /i "%~1"=="--arch"   goto :opt_arch
if /i "%~1"=="--proxy"  goto :opt_proxy
if /i "%~1"=="--mirror" goto :opt_mirror
echo [ERROR] Unknown option: %~1   ^(see --help^)
exit /b 2

:opt_arch
if /i "%~2"=="arm64" ( set "FORCED_ARCH=arm64" & shift & shift & goto :parse )
if /i "%~2"=="x64"   ( set "FORCED_ARCH=x64"   & shift & shift & goto :parse )
echo [ERROR] --arch needs arm64 or x64
exit /b 2
:opt_proxy
if "%~2"=="" ( echo [ERROR] --proxy needs a URL, e.g. http://host:port & exit /b 2 )
set "OPT_PROXY=%~2"
shift & shift & goto :parse
:opt_mirror
if /i "%~2"=="auto"     ( set "OPT_MIRROR=auto"     & shift & shift & goto :parse )
if /i "%~2"=="official" ( set "OPT_MIRROR=official" & shift & shift & goto :parse )
if /i "%~2"=="cn"       ( set "OPT_MIRROR=cn"       & shift & shift & goto :parse )
echo [ERROR] --mirror needs auto, official or cn
exit /b 2
:parsed

REM ---- timing: :tick <label> prints time since the previous checkpoint ---------
set "TIMING_FILE=data\downloads\_timing.txt"
set "_TOTAL_CS=0"
set "_MAXD=-1"
set "_MAXL="
if not exist "data\downloads" mkdir "data\downloads"
if exist "%TIMING_FILE%" del /f /q "%TIMING_FILE%"
call :tick_init

REM ---- architecture (same priority as Setup.bat: flag > host_arch file > detect) --
set "HOST_ARCH="
if defined FORCED_ARCH set "HOST_ARCH=%FORCED_ARCH%"
if not defined HOST_ARCH if exist "data\config\host_arch" (
    for /f "usebackq tokens=* delims=" %%L in ("data\config\host_arch") do if not defined HOST_ARCH set "HOST_ARCH=%%L"
)
if /i not "%HOST_ARCH%"=="arm64" if /i not "%HOST_ARCH%"=="x64" (
    set "HOST_ARCH=arm64"
    if /i "%PROCESSOR_ARCHITECTURE%"=="AMD64" set "HOST_ARCH=x64"
    if /i "%PROCESSOR_ARCHITEW6432%"=="AMD64" set "HOST_ARCH=x64"
)
if /i "%HOST_ARCH%"=="x64" (
    set "HOST_ARCH=x64"
    set "UV_ARCH=x86_64"
    set "WHL_PLAT=win_amd64"
    set "PY_SPEC=cpython-3.13-windows-x86_64"
    set "VENV_DIR_NAME=.venv_x64_313"
    set "ASTGREP_ASSET=app-x86_64-pc-windows-msvc.zip"
) else (
    set "HOST_ARCH=arm64"
    set "UV_ARCH=aarch64"
    set "WHL_PLAT=win_arm64"
    set "PY_SPEC=cpython-3.13-windows-aarch64"
    set "VENV_DIR_NAME=.venv_arm64_313"
    set "ASTGREP_ASSET=app-aarch64-pc-windows-msvc.zip"
)
set "ENVS_DIR=%ROOT_DIR%envs"
set "VENV_DIR=%ENVS_DIR%\%VENV_DIR_NAME%"
set "VPY=%VENV_DIR%\Scripts\python.exe"
set "DL_DIR=data\downloads"
set "UV_BIN_DIR=data\bin\uv"
REM qai_appbuilder wheel selection.
REM   QAI_AB_RELEASE_TAG  GitHub release tag (v<tag>) of the qai_appbuilder wheel. NOT set here: it is the first three
REM                       numeric parts of qairt_version in scripts\qairt_release.json (2.51.40.260930 -> 2.51.40), so the
REM                       wheel always matches the QAIRT SDK. Same for every architecture.
REM   QAI_AB_WHL_VERSION  version of the wheel to install - depends on the architecture:
REM                         x64   <tag>.1  pure x86_64 build, published on the GitHub release.
REM                                        (The PyPI win_amd64 wheel <tag> is an ARM64EC build: its
REM                                         libappbuilder.dll etc. carry ARM64 entry code and cannot load
REM                                         on an Intel/AMD CPU, so x64 never installs from PyPI.)
REM                         arm64 not downloaded here: pyproject.toml pulls qai-appbuilder>=<tag>,<3 from PyPI
REM                                        (native cp313 win_arm64 wheel) together with the other dependencies.
REM   QAI_GUARD_RELEASE_TAG  release that hosts guard.zip. Pinned on purpose: guard.zip is not republished on every
REM                       release (v2.51.40 has none), so it does NOT follow QAI_AB_RELEASE_TAG.
set "QAIRT_VERSION="
if exist "scripts\qairt_release.json" for /f "usebackq delims=" %%V in (`powershell.exe -NoProfile -ExecutionPolicy Bypass -Command "try { (Get-Content -Raw -LiteralPath 'scripts\qairt_release.json' | ConvertFrom-Json).qairt_version } catch { exit 1 }" 2^>nul`) do set "QAIRT_VERSION=%%V"
if not defined QAIRT_VERSION ( echo [ERROR] could not read qairt_version from scripts\qairt_release.json. & exit /b 1 )
set "QAI_AB_RELEASE_TAG="
for /f "usebackq delims=" %%T in (`powershell.exe -NoProfile -ExecutionPolicy Bypass -Command "if ('%QAIRT_VERSION%' -match '^(\d+\.\d+\.\d+)') { $Matches[1] } else { exit 1 }" 2^>nul`) do set "QAI_AB_RELEASE_TAG=%%T"
if not defined QAI_AB_RELEASE_TAG ( echo [ERROR] qairt_version '%QAIRT_VERSION%' in scripts\qairt_release.json is not A.B.C[.build]. & exit /b 1 )
set "QAI_GUARD_RELEASE_TAG=2.48.40"
if /i "%HOST_ARCH%"=="x64" (
    set "QAI_AB_WHL_VERSION=%QAI_AB_RELEASE_TAG%.1"
) else (
    set "QAI_AB_WHL_VERSION=%QAI_AB_RELEASE_TAG%"
)
set "QAI_AB_WHL_FILE=qai_appbuilder-%QAI_AB_WHL_VERSION%-cp313-cp313-%WHL_PLAT%.whl"
set "RELEASE_BASE=https://github.com/qualcomm/qai-appbuilder/releases/download/v%QAI_AB_RELEASE_TAG%"
set "GUARD_RELEASE_BASE=https://github.com/qualcomm/qai-appbuilder/releases/download/v%QAI_GUARD_RELEASE_TAG%"
REM Any wheel that vendor-deps.7z carries for ARM64 and that this script does not bump: its presence in vendor\whl
REM means the bundle is already unpacked. (qai_appbuilder is NOT used for this any more: the bundle only has the
REM version it was built with, not the one qairt_release.json asks for.)
set "VENDOR_MARKER_WHL=numpy-2.3.1-cp313-cp313-win_arm64.whl"
set "VDEPS_URL=https://www.aidevhome.com/data/adh2/attr/vendor-deps.7z"

echo.
echo  +--------------------------------------------------+
echo  ^|   QAI Appbuilder  -  setup_env                 ^|
echo  +--------------------------------------------------+
echo [INFO] arch=%HOST_ARCH%  venv="%VENV_DIR%"
echo [INFO] source="%ROOT_DIR%"
echo.

if not exist "data\bin\uv"   mkdir "data\bin\uv"
if not exist "%DL_DIR%"      mkdir "%DL_DIR%"
if not exist "%ENVS_DIR%"    mkdir "%ENVS_DIR%"

REM ===========================================================================
REM  Step 1: network preflight -> proxy + mirror environment
REM ===========================================================================
echo -- Step 1/7: network preflight ----------------------------------------------
set "_NEED=core"
if "%WITH_BROWSER%"=="1" set "_NEED=%_NEED%,browser"
if "%WITH_BUILDER%"=="1" set "_NEED=%_NEED%,browser,builder"
if exist "%DL_DIR%\_net_env.bat" del /f /q "%DL_DIR%\_net_env.bat"
set "_NETARGS=-Mirror %OPT_MIRROR% -Need %_NEED% -Emit "%DL_DIR%\_net_env.bat""
if defined OPT_PROXY set "_NETARGS=%_NETARGS% -Proxy "%OPT_PROXY%""
if "%NO_PROBE%"=="1" set "_NETARGS=%_NETARGS% -NoProbe"
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "scripts\setup\net_config.ps1" %_NETARGS%
if exist "%DL_DIR%\_net_env.bat" (
    call "%DL_DIR%\_net_env.bat"
) else (
    echo [WARN] net_config.ps1 produced no settings; continuing with defaults.
)
call :tick "1  network preflight"

REM uv: trust the corporate certificate store. UV_HTTP_TIMEOUT is a read timeout (no bytes for that long), not a
REM limit on a whole download: 120 s x 3 tries gives up on a dead source within minutes and lets :uv_retry switch
REM to the other one, where 300 s x 5 sat for half an hour first. :builder raises it back for the huge wheels.
REM Values the caller set are kept.
set "UV_SYSTEM_CERTS=1"
set "UV_NATIVE_TLS="
set "_UV_TIMEOUT_DEFAULTED=0"
if not defined UV_HTTP_TIMEOUT set "UV_HTTP_TIMEOUT=120" & set "_UV_TIMEOUT_DEFAULTED=1"
if not defined UV_HTTP_RETRIES set "UV_HTTP_RETRIES=3"
REM cryptography (vendored arm64 build) warns "OpenSSL 3's legacy provider failed to load" on
REM import; nothing here needs legacy ciphers, so skip loading it (silences the warning).
if not defined CRYPTOGRAPHY_OPENSSL_NO_LEGACY set "CRYPTOGRAPHY_OPENSSL_NO_LEGACY=1"

REM ===========================================================================
REM  Step 2: uv  (PATH copy first, else download)
REM ===========================================================================
echo.
echo -- Step 2/7: aria2c + uv ----------------------------------------------------
REM aria2c first (all archs): every later GitHub/large download goes multi-connection.
call :ensure_aria2c
call :tick "2a aria2c (download, or reuse)"
set "UV_EXE=data\bin\uv\uv.exe"
if exist "%UV_EXE%" goto :uv_ready
where uv >nul 2>&1
if not errorlevel 1 (
    echo [SKIP] using uv from PATH.
    set "UV_EXE=uv"
    goto :uv_ready
)
REM uv ships win_arm64 / win_amd64 wheels on PyPI (uv.exe inside): no GitHub needed, and the
REM tuna mirror serves them in China. GitHub release zip is the fallback.
call :pypi_exe uv %WHL_PLAT% "uv.exe,uvx.exe" "%UV_BIN_DIR%" ""
if exist "%UV_EXE%" goto :uv_ready
echo [INFO] downloading uv from GitHub ^(%UV_ARCH%^)...
set "DL_ZIPTEST=1"
call :dl "https://github.com/astral-sh/uv/releases/latest/download/uv-%UV_ARCH%-pc-windows-msvc.zip" "%DL_DIR%\_uv_tmp.zip" 5000000 300
if errorlevel 1 goto :fail_uv
powershell.exe -NoProfile -ExecutionPolicy Bypass -Command "$ProgressPreference='SilentlyContinue'; Expand-Archive -Path '%DL_DIR%\_uv_tmp.zip' -DestinationPath '%UV_BIN_DIR%' -Force"
if errorlevel 1 goto :fail_uv
del /f /q "%DL_DIR%\_uv_tmp.zip" 2>nul
:uv_ready
set "PATH=%ROOT_DIR%data\bin\uv;%PATH%"
"%UV_EXE%" --version
if errorlevel 1 goto :fail_uv
call :tick "2b uv (download+unpack, or reuse)"

REM uv writes a cache (<cache>\.lock) and the managed Pythons into per-user shared folders (%LOCALAPPDATA%\uv,
REM %APPDATA%\uv). When one is not writable (created by another account / an elevated run, locked down by policy)
REM uv fails with "Could not acquire lock ... (os error 5)". Try a temp file there first; on failure switch to private
REM folders under data\uv (this install is per user, so a private cache is the more robust choice).
set "_UVC="
for /f "usebackq delims=" %%D in (`"%UV_EXE%" cache dir 2^>nul`) do if not defined _UVC set "_UVC=%%D"
if defined _UVC (
    powershell.exe -NoProfile -ExecutionPolicy Bypass -File "scripts\setup\check_dir_writable.ps1" -Path "%_UVC%"
    if errorlevel 1 (
        set "UV_CACHE_DIR=%ROOT_DIR%data\uv\cache"
        echo [WARN] uv cache folder "%_UVC%" is not writable ^(Access denied / os error 5^).
        echo [WARN] using a private uv cache instead: %ROOT_DIR%data\uv\cache
    )
)
set "_UVP="
for /f "usebackq delims=" %%D in (`"%UV_EXE%" python dir 2^>nul`) do if not defined _UVP set "_UVP=%%D"
if defined _UVP (
    powershell.exe -NoProfile -ExecutionPolicy Bypass -File "scripts\setup\check_dir_writable.ps1" -Path "%_UVP%"
    if errorlevel 1 (
        set "UV_PYTHON_INSTALL_DIR=%ROOT_DIR%data\uv\python"
        echo [WARN] uv Python folder "%_UVP%" is not writable ^(Access denied / os error 5^).
        echo [WARN] installing Python into a private folder instead: %ROOT_DIR%data\uv\python
    )
)
call :tick "2c uv cache / python folder check"

REM ===========================================================================
REM  Step 3: Python 3.13 + venv
REM ===========================================================================
echo.
echo -- Step 3/7: Python 3.13 + venv ---------------------------------------------
REM Always `uv python install` (idempotent, fast when complete). A `uv python find` pre-check is satisfied by the
REM versioned folder cpython-3.13.<patch>-... alone and would never recreate a missing cpython-3.13-...-none link -
REM the path every venv's pyvenv.cfg points at - leaving those venvs unable to start.
echo [INFO] installing / checking %PY_SPEC% ...
set UR_CMD="%UV_EXE%" python install --no-bin --no-registry %PY_SPEC%
call :uv_retry python-install
if errorlevel 1 goto :fail_python
call :tick "3a Python 3.13 interpreter"
set "_VENV_OK=0"
if exist "%VPY%" if exist "%VENV_DIR%\Scripts\activate.bat" (
    "%VPY%" -m pip --version >nul 2>&1
    if not errorlevel 1 set "_VENV_OK=1"
)
if "%_VENV_OK%"=="1" (
    echo [SKIP] venv already complete: "%VENV_DIR%"
) else (
    echo [INFO] creating venv ...
    set UR_CMD="%UV_EXE%" venv "%VENV_DIR%" --python %PY_SPEC% --seed --allow-existing
    call :uv_retry venv
    if errorlevel 1 goto :fail_venv
)
call "%VENV_DIR%\Scripts\activate.bat"
set "PYTHONPATH=%ROOT_DIR%src;%ROOT_DIR%"
"%VPY%" "%ROOT_DIR%scripts\setup\install_pycache_pth.py" --venv "%VENV_DIR%" --repo-root "%ROOT_DIR%." >nul 2>&1
call :tick "3b venv create/check"

REM ===========================================================================
REM  Step 4: vendor bundle (ARM64 only) + guard DLLs
REM ===========================================================================
echo.
echo -- Step 4/7: vendor wheels / native helpers ---------------------------------
set "USE_VENDOR=0"
if /i "%HOST_ARCH%"=="arm64" (
    if "%WITH_VENDOR%"=="1" (
        if not exist "vendor\whl\%VENDOR_MARKER_WHL%" (
            call :fetch_vendor
            if errorlevel 1 echo [WARN] vendor bundle unavailable - continuing without it ^(dependencies come from PyPI^).
        )
        call :tick "4a vendor-deps bundle (arm64)"
        if exist "vendor\whl\%VENDOR_MARKER_WHL%" set "USE_VENDOR=1"
    ) else (
        echo [INFO] ARM64: the vendor-deps bundle is not used ^(--with-vendor to opt in^); dependencies come from PyPI.
        echo [INFO]   Token counting stays exact through a built-in pure-Python tokenizer ^(vocabulary fetched on first start^).
        echo [INFO]   Not available this way: App Builder models that need pyclipper.
    )
) else (
    echo [SKIP] x64: the vendor-deps bundle is ARM64-only and is not used.
)
call :fetch_guard
call :tick "4b guard.zip"
if "%WITH_ASTGREP%"=="1" call :fetch_astgrep
if "%WITH_ASTGREP%"=="1" call :tick "4c ast-grep"

REM ===========================================================================
REM  Step 5: Python dependencies
REM ===========================================================================
echo.
echo -- Step 5/7: Python dependencies --------------------------------------------
set "_EXTRAS="
if "%WITH_BROWSER%"=="1" set "_EXTRAS=--extra search"
if "%WITH_BUILDER%"=="1" set "_EXTRAS=--extra search"
set "_FL="
if "%USE_VENDOR%"=="1" (
    echo [INFO] installing vendored ARM64 wheels ^(--no-deps^)...
    call :install_vendor_whls
    if errorlevel 1 goto :fail_install
    call :tick "5a vendored arm64 wheels"
    set "_FL=--find-links vendor\whl"
    if exist "data\downloads\_constraints.txt" set "_FL=--find-links vendor\whl -c data\downloads\_constraints.txt"
)
REM Always resolve against pyproject.toml: an upgrade may add or bump dependencies, and "the old core imports
REM fine" said nothing about those (they then failed at the first lazy import). When everything is satisfied uv
REM finishes in seconds. If the old environment already imports, a failure here (e.g. Repair while offline) only
REM warns instead of failing the whole setup.
set "_DEPS_OK=0"
"%VPY%" -c "import fastapi, uvicorn, structlog" >nul 2>&1
if not errorlevel 1 set "_DEPS_OK=1"
set "_IDX=%UV_DEFAULT_INDEX%"
if not defined _IDX set "_IDX=pypi.org"
echo [INFO] uv pip install -r pyproject.toml %_EXTRAS% ^(index=%_IDX%^)
set UR_CMD="%UV_EXE%" pip install -r pyproject.toml %_EXTRAS% %_FL%
call :uv_retry deps
if errorlevel 1 if "%_DEPS_OK%"=="1" (
    echo [WARN] dependency update failed; keeping the existing environment, which imports fine.
    goto :deps_done
)
if errorlevel 1 goto :fail_install
:deps_done
call :tick "5b pyproject deps (uv pip install)"

REM Chromium goes into the app's own envs\ms-playwright (removed with the program on uninstall), not Playwright's shared
REM per-user cache %LOCALAPPDATA%\ms-playwright. The backend points Playwright at the same folder at startup.
if "%WITH_BROWSER%"=="1" (
    echo [INFO] installing Playwright Chromium into "%ENVS_DIR%\ms-playwright" ^(non-fatal^)...
    set "PLAYWRIGHT_BROWSERS_PATH=%ENVS_DIR%\ms-playwright"
    REM --only-shell: the app only launches Chromium headless - web_automation session.py and web_search lifecycle.py -
    REM and both accept chromium_headless_shell-*; the full browser was another ~180 MB download nothing used.
    "%VPY%" -m playwright install --only-shell chromium
    if errorlevel 1 echo [WARN] Chromium download failed; browser tools stay disabled. Retry later with --with-browser.
    call :tick "5c Playwright Chromium"
)

REM qai_appbuilder (inference binding): the GitHub release wheel for both architectures (x64 = version .1).
call :install_qai_appbuilder
call :tick "5d qai_appbuilder wheel"

if "%WITH_APPS%"=="1" (
    echo [INFO] installing App Builder pack deps ^(non-fatal^)...
    "%VPY%" -m scripts.setup.install_app_builder_deps
    if errorlevel 1 echo [WARN] some App Builder pack deps failed; re-run with --with-apps later.
    REM TTS runtime data (NLTK corpora / jieba / g2p_en caches) so the first melotts run works offline.
    "%VPY%" -W ignore::SyntaxWarning "scripts\setup\predeploy_tts_runtime.py"
    if errorlevel 1 echo [WARN] TTS runtime pre-deploy reported issues ^(non-fatal; first TTS run may be slow^).
    call :tick "5e App Builder pack deps"
)

REM ===========================================================================
REM  Step 6: initialise data\ tree
REM ===========================================================================
echo.
echo -- Step 6/7: initialise data\ -----------------------------------------------
"%VPY%" -m scripts.init.install --apply --factory-root "%ROOT_DIR%factory" --data-root "%ROOT_DIR%data" --sql-migrations "%ROOT_DIR%src\qai\platform\persistence\migrations_sql" --secret-backend auto --skip compile_factory
if errorlevel 1 (
    echo [WARN] data initialisation reported errors ^(non-fatal^).
) else (
    echo [OK]   data\ initialised.
)
REM qairt_env.json survives an upgrade install; if it still names another QAIRT version than
REM scripts\qairt_release.json, point its SDK fields at the release version (non-fatal, idempotent).
if exist "data\config\qairt_env.json" "%VPY%" "scripts\setup\sync_qairt_env_version.py" "data\config\qairt_env.json" "scripts\qairt_release.json"
if exist "data\config\qairt_env.json" "%VPY%" "scripts\setup\patch_qairt_env_arch.py" "data\config\qairt_env.json" "%HOST_ARCH%" >nul 2>&1
call :tick "6  data init (install pipeline)"

REM ===========================================================================
REM  Step 7: verify
REM ===========================================================================
echo.
echo -- Step 7/7: verify ---------------------------------------------------------
set "_BAD=0"
"%VPY%" -c "import sys; print('[OK]   python', sys.version.split()[0], sys.maxsize.bit_length()+1, 'bit')" || set "_BAD=1"
"%VPY%" -c "import qai; print('[OK]   qai from', qai.__file__)" || set "_BAD=1"
"%VPY%" -c "import fastapi, uvicorn, structlog, sqlalchemy; print('[OK]   server deps import')" || set "_BAD=1"
"%VPY%" -c "import apps.cli.serve; print('[OK]   apps.cli.serve import')" || set "_BAD=1"
call :check_qab
call :tick "7  verify (imports)"
if "%_BAD%"=="1" goto :fail_verify

if not exist "data\config" mkdir "data\config"
<nul set /p "=%HOST_ARCH%" >"data\config\host_arch"
echo.>>"data\config\host_arch"

REM Pre-compile into PYTHONPYCACHEPREFIX (set above; every launcher uses the same data\caches\pycache). With a
REM prefix set Python ignores the __pycache__ folders next to the sources - the interpreter's stdlib included - so
REM without this the first start compiled the app, site-packages and stdlib itself and could miss the desktop
REM shell's start-up limit. precompile_pyc.py prints "[PYC] n/total files (NN%)" lines, which the installer window
REM turns into progress. Not fatal: files that cannot be compiled are only counted.
echo [INFO] optimizing the first start: pre-compiling Python files ^(about 20-60 s^)...
"%VPY%" scripts\setup\precompile_pyc.py
if errorlevel 1 echo [WARN] pre-compiling did not finish; the first start compiles the rest ^(slower, not an error^).
call :tick "7b pre-compile (.pyc)"

if not "%WITH_BUILDER%"=="1" goto :builder_done
call :builder
if errorlevel 1 goto :fail_builder
:builder_done

REM Everything succeeded: record which environment this is. An in-place update (installer /UPDATE=1) compares
REM envs_fingerprint.txt of the new package with this file and skips this whole script when they are equal.
if exist "envs_fingerprint.txt" copy /y "envs_fingerprint.txt" "data\config\env_fingerprint.txt" >nul

call :timing_summary "OK"
REM QAI_DIST_WARN_OFF=1 suppresses the "dist is missing" hint (for callers that build it afterwards).
if "%QAI_DIST_WARN_OFF%"=="1" goto :dist_warn_done
if not exist "frontend\dist\index.html" (
    echo.
    echo [WARN] frontend\dist is missing ^(it is git-ignored, so a fresh clone has no WebUI^).
    echo [WARN] Start.bat will serve the API only and GET / returns 404. Build it once with:
    echo [WARN]     Setup.bat --frontend  ^(portable Node.js + pnpm^), then  Build.bat
)
:dist_warn_done
REM A failed qai_appbuilder install is easy to miss in a long log: repeat it where the user is looking.
if defined QAB_MISSING (
    echo.
    echo  ################################################################
    echo   [ATTENTION] qai_appbuilder is NOT installed - NPU inference will not work.
    echo   Everything else is set up and the Model Builder UI starts normally.
    echo   Cause : its download/install failed ^(see the [WARN] lines above; for x64 the wheel
    echo           comes from github.com^).
    echo   Fix   : check the proxy / GitHub access, then re-run the installer ^(or the Start-menu Repair shortcut^) - it only
    echo           fetches what is missing.
    echo  ################################################################
)
echo.
echo  ================================================================
echo      setup_env finished ^(arch=%HOST_ARCH%, profile=%QAI_NET_PROFILE%^)
echo  ================================================================
echo   Run the server :  Start.bat
echo   CLI            :  qai.bat --help
echo   Python shell   :  Console.bat
echo   Remove it all  :  clean_env.bat   ^(--help for options^)
echo.
if "%NO_PAUSE%"=="0" pause
endlocal & exit /b 0

REM ===========================================================================
REM  Failure exits
REM ===========================================================================
:fail_uv
echo [ERROR] Could not obtain uv. If github.com is blocked try:  _setup_env.bat --mirror cn   or   --proxy http://host:port
goto :fail
:fail_python
echo [ERROR] uv could not install %PY_SPEC% ^(see the uv message above^).
call :hint_access
echo [ERROR] If it is a download error: check the network, then try --mirror cn / --mirror official, or --proxy http://host:port
goto :fail
:fail_venv
echo [ERROR] Could not create the Python virtual environment ^(see the uv message above^).
call :hint_access
echo [ERROR] If it is a download error ^(HTTP 403 / 404 / timeout^): check the network, then try --mirror cn / --mirror official, or --proxy http://host:port
echo [ERROR] Re-running _setup_env.bat is safe: it only fetches what is missing.
goto :fail
:fail_install
call :hint_access
if defined UR_BUILD_FAILED (
    echo [ERROR] dependency install failed: a package has no prebuilt wheel for this platform. Report it with the log.
    goto :fail
)
echo [ERROR] dependency install failed. Re-run is safe ^(resumes^). Try --mirror cn or --proxy http://host:port
goto :fail
:fail_verify
echo [ERROR] verification failed - see the lines above.
goto :fail
:fail_builder
echo [ERROR] model-builder environment ^(--builder^) failed - see the lines above. Re-run is safe ^(downloads resume^).
goto :fail
:hint_access
REM Printed when the uv error text of the last :uv_retry looked like a permission / lock problem (not a network one).
if not "%UR_ACCESS_DENIED%"=="1" exit /b 0
echo [ERROR] uv reported "Access denied" / "os error 5" / "Could not acquire lock": a folder uv needs is not writable.
echo [ERROR]   This is a permission problem, not a network one - another mirror or proxy will not help. Check:
echo [ERROR]   1. %%LOCALAPPDATA%%\uv\cache and %%APPDATA%%\uv\python: owned by this user? Created by an admin / another
echo [ERROR]      account? Delete or rename the folder, or take ownership ^(icacls "folder" /grant %%USERNAME%%:F /T^).
echo [ERROR]   2. Security software / Controlled Folder Access blocking writes: allow cmd.exe, powershell.exe and uv.exe.
echo [ERROR]   3. Or point uv to a writable place and re-run:  set UV_CACHE_DIR=D:\uv\cache ^& set UV_PYTHON_INSTALL_DIR=D:\uv\python
echo [ERROR]   Setup normally switches to data\uv\ by itself ^(step 2c^) when the default folders are not writable. Re-running is safe.
exit /b 0
:fail
call :tick "(failed step, time until error)"
call :timing_summary "FAILED"
if "%NO_PAUSE%"=="0" pause
endlocal & exit /b 1

:help
echo Usage: _setup_env.bat [options]
echo.
echo   --arch arm64^|x64       force architecture ^(default: host_arch file, else detect^)
echo   --proxy URL            HTTP proxy for every download, e.g. http://127.0.0.1:7890
echo                          ^(default: HTTPS_PROXY env, then the Windows system proxy^)
echo   --mirror auto^|official^|cn
echo                          auto ^(default^): cn mirrors when pypi.org is unreachable or clearly slower ^(measured^)
echo   --no-probe             skip the connectivity probe
echo   --with-browser         Playwright + Chromium ^(~150MB; browser search / browser tool^)
echo   --with-astgrep         ast-grep CLI ^(ast_grep / ast_edit tools^)
echo   --with-apps            App Builder pack deps ^(whisper / melotts / ocr^)
echo   --with-vendor          ARM64 only: also download the vendor-deps.7z bundle ^(~210MB, aidevhome.com^).
echo                          Off by default: every dependency is taken from PyPI instead.
echo   --builder              model-conversion environment ^(ONNX -^> NPU .bin^): QAIRT SDK ~2GB,
echo                          x86_64 Python 3.10 converter venv, qairt_env.json ^(no Visual Studio needed^)
echo   --no-pause             do not pause at the end
echo.
echo Environment variables:
echo   QAI_NO_PYPI_EXE=1      do not take uv / ast-grep from their PyPI wheels; use the GitHub releases
echo   QAI_UNPACK=7zr         with --with-vendor: unpack vendor-deps.7z with 7zr.exe instead of the built-in tar.exe
echo   QAI_GITHUB_MIRROR=URL  prefix for github.com downloads ^(set automatically for --mirror cn, and for auto when github.com is unreachable^)
echo.
echo uv and ast-grep come from PyPI wheels ^(pypi.org, or the tuna mirror first for cn^), so a blocked
echo github.com does not stop the core install. GitHub is still needed for the x64 qai_appbuilder wheel and
echo guard.zip ^(optional FileGuard^); without it on x64 only NPU inference is unavailable.
echo.
echo Installs to the same places as Setup.bat, so Start.bat / qai.bat / Console.bat just work.
exit /b 0

REM ===========================================================================
REM  Subroutines
REM ===========================================================================

REM ---------------------------------------------------------------------------
REM Timing helpers. Centisecond clock from %TIME% (locale-safe: ':' '.' ',' delimiters,
REM leading blank -> 0, 1xx-100 trick avoids octal parsing of 08/09). Midnight wrap handled.
REM ---------------------------------------------------------------------------
:clock
set "_CT=%TIME: =0%"
for /f "tokens=1-4 delims=:.," %%a in ("%_CT%") do set /a "_NOW=((1%%a-100)*3600+(1%%b-100)*60+(1%%c-100))*100+(1%%d-100)"
exit /b 0

:tick_init
call :clock
set "_LAST=%_NOW%"
set "_FIRST=%_NOW%"
exit /b 0

REM :tick <label>  - time since previous checkpoint, attributed to <label>
:tick
call :clock
set /a "_D=_NOW-_LAST"
if %_D% LSS 0 set /a "_D+=8640000"
set "_LAST=%_NOW%"
set /a "_TOTAL_CS+=_D"
if %_D% GTR %_MAXD% ( set "_MAXD=%_D%" & set "_MAXL=%~1" )
call :fmt %_D%
>>"%TIMING_FILE%" echo %_FMT%  %~1
echo [TIME] %_FMT%  %~1
exit /b 0

REM :fmt <centiseconds> -> _FMT like "  1m 23.4s", "    12.3s" or "2h 13m 32.5s"
REM   Left-padded to 9 columns; a longer value (an hour or more) is kept whole - the old
REM   fixed 9-char cut turned "133m 32.5s" into "33m 32.5s".
:fmt
set /a "_FS=%~1/100, _FT=(%~1%%100)/10, _FM=_FS/60, _FSS=_FS%%60, _FH=_FM/60, _FMM=_FM%%60"
if %_FH% GTR 0 ( set "_FMT=%_FH%h %_FMM%m %_FSS%.%_FT%s" ) else if %_FM% GTR 0 ( set "_FMT=%_FM%m %_FSS%.%_FT%s" ) else ( set "_FMT=%_FSS%.%_FT%s" )
if "%_FMT:~8,1%"=="" ( set "_FMT=        %_FMT%" & call set "_FMT=%%_FMT:~-9%%" )
exit /b 0

REM :timing_summary <OK|FAILED> - ranked table + append to data\logs\setup_env_timing.log
:timing_summary
if not exist "%TIMING_FILE%" exit /b 0
call :fmt %_TOTAL_CS%
echo.
echo  -------------------- time per step (%~1) --------------------
type "%TIMING_FILE%"
echo  ------------------------------------------------------------
echo  %_FMT%  TOTAL
if not defined _MAXL goto :ts_nomax
call :fmt %_MAXD%
echo  slowest: %_FMT%  %_MAXL%
:ts_nomax
if not exist "data\logs" mkdir "data\logs"
REM %DATE% is localized (Chinese Windows: non-ASCII text that the OEM code page turns into ????): use an ISO stamp.
set "_STAMP=%DATE% %TIME%"
for /f "usebackq delims=" %%T in (`powershell.exe -NoProfile -ExecutionPolicy Bypass -Command "Get-Date -Format 'yyyy-MM-dd HH:mm:ss'" 2^>nul`) do set "_STAMP=%%T"
>>"data\logs\setup_env_timing.log" echo === %_STAMP%  arch=%HOST_ARCH%  profile=%QAI_NET_PROFILE%  result=%~1  total_cs=%_TOTAL_CS%
>>"data\logs\setup_env_timing.log" type "%TIMING_FILE%"
exit /b 0

REM :dl <url> <outfile> <minsize> <attempt-timeout-sec>
REM   Honors QAI_GITHUB_MIRROR, HTTPS_PROXY, DL_ZIPTEST=1, and uses aria2c if present.
REM   github.com downloads (the preflight only proves github.com ANSWERS, not that large files come through):
REM     1. a direct try with 2 attempts (5 would burn ~5 min on a link that connects but never delivers bytes);
REM     2. on failure, ONCE per run, :pick_gh_proxy chooses a GitHub proxy (QAI_GITHUB_MIRROR) and the download
REM        is repeated through it with the full 5 attempts;
REM     3. GH_DEAD: a github.com download that failed completely marks github.com dead for the rest of the run,
REM        so later github.com downloads get ONE attempt instead of five. A success clears it again.
:dl
set "_U=%~1"
set "_ISGH=0"
if "%_U:~0,19%"=="https://github.com/" set "_ISGH=1"
set "_DLTRY=0"
:dl_go
set "_UU=%_U%"
if defined QAI_GITHUB_MIRROR if "%_ISGH%"=="1" set "_UU=%QAI_GITHUB_MIRROR%%_U%"
set "_RETRY=5"
if "%_ISGH%"=="1" if not defined QAI_GITHUB_MIRROR if not defined GH_PROXY_TRIED set "_RETRY=2"
if "%_ISGH%"=="1" if defined GH_DEAD (
    set "_RETRY=1"
    echo [INFO] github.com already failed earlier in this run: single attempt for this download.
)
set "_DLX="
if defined HTTPS_PROXY set "_DLX=-ProxyUrl "%HTTPS_PROXY%""
if "%DL_ZIPTEST%"=="1" set "_DLX=%_DLX% -ZipTest"
REM A direct github.com try that will be repeated through a proxy on failure: its failure is not final ([WARN]).
if "%_ISGH%"=="1" if not defined QAI_GITHUB_MIRROR if not defined GH_PROXY_TRIED if "%_DLTRY%"=="0" set "_DLX=%_DLX% -CallerRetries"
set "_ARIA="
if exist "data\bin\aria2c\aria2c.exe" set "_ARIA=-Aria2cExe "data\bin\aria2c\aria2c.exe""
echo [INFO] GET %_UU%
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "scripts\setup\download_with_aria2c.ps1" -Url "%_UU%" -OutFile "%~2" %_ARIA% -MinSize %~3 -MaxRetries %_RETRY% -StallTimeoutSec 60 -AttemptTimeoutSec %~4 %_DLX%
set "_DLRC=%errorlevel%"
REM Decided by the return code only: a failed download may leave an aria2c partial (+ .aria2) for resuming.
if "%_ISGH%"=="1" if not "%_DLRC%"=="0" if not defined QAI_GITHUB_MIRROR if not defined GH_PROXY_TRIED if "%_DLTRY%"=="0" (
    REM Direct github.com failed and no proxy is configured yet: pick one (once per run) and retry through it.
    set "_DLTRY=1"
    call :pick_gh_proxy
    if defined QAI_GITHUB_MIRROR (
        echo [INFO] github.com direct download failed - retrying through the GitHub proxy.
        set "GH_DEAD="
        goto :dl_go
    )
)
set "DL_ZIPTEST="
if "%_ISGH%"=="1" (
    if "%_DLRC%"=="0" ( set "GH_DEAD=" ) else ( set "GH_DEAD=1" )
)
exit /b %_DLRC%

REM :pick_gh_proxy - choose a GitHub download proxy with net_config.ps1 -PickGitHubProxy and export it as
REM   QAI_GITHUB_MIRROR. Runs at most once per setup run (GH_PROXY_TRIED); never fatal.
:pick_gh_proxy
set "GH_PROXY_TRIED=1"
if "%NO_PROBE%"=="1" exit /b 0
if /i "%OPT_MIRROR%"=="official" exit /b 0
if exist "%DL_DIR%\_gh_proxy.bat" del /f /q "%DL_DIR%\_gh_proxy.bat"
set "_PGA=-PickGitHubProxy -Emit "%DL_DIR%\_gh_proxy.bat""
if defined OPT_PROXY set "_PGA=%_PGA% -Proxy "%OPT_PROXY%""
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "scripts\setup\net_config.ps1" %_PGA%
if exist "%DL_DIR%\_gh_proxy.bat" call "%DL_DIR%\_gh_proxy.bat"
exit /b 0

REM :uv_retry <label> - run the uv command held in UR_CMD (the caller sets it, quoting exactly as written on a
REM   command line); on a NETWORK failure retry, then switch source. Returns the command's last exit code.
REM   1) exit 0 -> done.
REM   2) the error is not a network one (resolver conflict, disk full, bad arguments ...) -> fail at once: another
REM      attempt cannot help and would only hide the real message.
REM   3) network error (HTTP 403 / 404 / 5xx, timeout, connection refused ...) -> retry the SAME source once. A single
REM      403 from a CDN edge or a rate limit is usually gone a few seconds later (seen once with the tuna mirror).
REM   4) still failing -> switch to the OTHER source (cn <-> official) and try once more. The source that worked is
REM      kept for the later steps, so one bad mirror does not slow every step.
REM   A source forced with --mirror cn / --mirror official is never switched: the user asked for it.
REM   uv writes its error text to stderr; it is captured to a file, then shown, so nothing is hidden from the user.
:uv_retry
set "_UR_LABEL=%~1"
set "_UR_ERR=%DL_DIR%\_uv_retry_%~1.err"
set "_UR_TRY=0"
:uv_retry_run
set /a "_UR_TRY+=1"
call %UR_CMD% 2> "%_UR_ERR%"
set "_UR_RC=%errorlevel%"
if exist "%_UR_ERR%" type "%_UR_ERR%" 1>&2
if "%_UR_RC%"=="0" goto :uv_retry_ok
REM A package that had to be compiled from source is a packaging bug, not a network one, even when the build's own
REM downloads (cargo -> crates.io) print certificate / connect errors. Retrying or switching mirror cannot help.
findstr /i /c:"Failed to build" /c:"build backend returned an error" "%_UR_ERR%" >nul 2>&1
if not errorlevel 1 (
    echo [ERROR] %_UR_LABEL%: a package had to be compiled from source ^(no prebuilt wheel for this platform^).
    echo [ERROR]   This is a packaging problem, not a network one: retrying or another mirror will not help.
    set "UR_BUILD_FAILED=1"
    goto :uv_retry_nonnet
)
findstr /i /c:"os error 5" /c:"Access is denied" /c:"Could not acquire lock" /c:"Permission denied" /c:"os error 13" "%_UR_ERR%" >nul 2>&1
if not errorlevel 1 (
    echo [ERROR] %_UR_LABEL%: access denied / lock problem on a uv folder - a permission error, not a network one: not retrying.
    set "UR_ACCESS_DENIED=1"
    goto :uv_retry_nonnet
)
findstr /i /c:"403 Forbidden" /c:"404 Not Found" /c:"status client error" /c:"status server error" /c:"timed out" /c:"tcp connect error" /c:"error sending request" /c:"dns error" /c:"connection reset" /c:"connection closed" /c:"Failed to fetch" /c:"Failed to download" /c:"certificate" "%_UR_ERR%" >nul 2>&1
if errorlevel 1 goto :uv_retry_nonnet
if "%_UR_TRY%"=="1" goto :uv_retry_same
if "%_UR_TRY%"=="2" goto :uv_retry_switch
echo [ERROR] %_UR_LABEL%: failed on both sources.
exit /b %_UR_RC%
:uv_retry_ok
del /f /q "%_UR_ERR%" 2>nul
exit /b 0
:uv_retry_nonnet
echo [INFO] %_UR_LABEL%: not a network error - not retrying.
exit /b %_UR_RC%
:uv_retry_same
echo [WARN] %_UR_LABEL%: network error ^(%QAI_NET_PROFILE%^) - retrying the same source once in 3 s ...
ping -n 4 127.0.0.1 >nul
goto :uv_retry_run
:uv_retry_switch
if /i "%OPT_MIRROR%"=="cn" goto :uv_retry_forced
if /i "%OPT_MIRROR%"=="official" goto :uv_retry_forced
if "%QAI_NO_SOURCE_SWITCH%"=="1" goto :uv_retry_forced
echo [WARN] %_UR_LABEL%: still failing on the %QAI_NET_PROFILE% source - switching to the other one.
if /i "%QAI_NET_PROFILE%"=="cn" goto :uv_to_official
set "QAI_NET_PROFILE=cn"
set "UV_DEFAULT_INDEX=https://pypi.tuna.tsinghua.edu.cn/simple"
set "PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple"
set "UV_PYTHON_INSTALL_MIRROR=https://registry.npmmirror.com/-/binary/python-build-standalone/"
set "PLAYWRIGHT_DOWNLOAD_HOST=https://cdn.npmmirror.com/binaries/playwright"
goto :uv_retry_run
:uv_to_official
set "QAI_NET_PROFILE=official"
set "UV_DEFAULT_INDEX="
set "PIP_INDEX_URL="
set "UV_PYTHON_INSTALL_MIRROR="
set "PLAYWRIGHT_DOWNLOAD_HOST="
goto :uv_retry_run
:uv_retry_forced
echo [WARN] %_UR_LABEL%: not switching source ^(forced with --mirror, or QAI_NO_SOURCE_SWITCH=1^).
exit /b %_UR_RC%

REM :ensure_aria2c - optional multi-connection downloader (~2MB); non-fatal. Reuses a PATH copy of the right arch.
REM The binary must match HOST_ARCH: aria2 upstream only publishes x64, so arm64 uses the minnyres build (the same
REM URL as src\qai\service_release\infrastructure\aria2c_daemon.py). An existing copy of the wrong arch (e.g. an x64
REM aria2c left by an older setup on an arm64 machine) is deleted and replaced, never reused.
:ensure_aria2c
set "_ARIA_EXE=data\bin\aria2c\aria2c.exe"
if /i "%HOST_ARCH%"=="arm64" (
    set "_ARIA_URL=https://github.com/minnyres/aria2-windows-arm64/releases/download/v1.37.0/aria2_1.37.0_arm64.zip"
) else (
    set "_ARIA_URL=https://github.com/aria2/aria2/releases/download/release-1.37.0/aria2-1.37.0-win-64bit-build1.zip"
)
if exist "%_ARIA_EXE%" (
    powershell.exe -NoProfile -ExecutionPolicy Bypass -File "scripts\setup\check_pe_arch.ps1" -Path "%_ARIA_EXE%" -Arch %HOST_ARCH%
    if not errorlevel 1 ( echo [SKIP] aria2c already present. & exit /b 0 )
    echo [INFO] replacing aria2c with the %HOST_ARCH% build.
    del /f /q "%_ARIA_EXE%" 2>nul
)
if not exist "data\bin\aria2c" mkdir "data\bin\aria2c"
set "_ARIA_PATH="
for /f "delims=" %%A in ('where aria2c.exe 2^>nul') do if not defined _ARIA_PATH set "_ARIA_PATH=%%A"
if defined _ARIA_PATH (
    powershell.exe -NoProfile -ExecutionPolicy Bypass -File "scripts\setup\check_pe_arch.ps1" -Path "%_ARIA_PATH%" -Arch %HOST_ARCH% -Quiet
    if not errorlevel 1 (
        copy /y "%_ARIA_PATH%" "%_ARIA_EXE%" >nul
        if exist "%_ARIA_EXE%" ( echo [SKIP] using aria2c from PATH. & exit /b 0 )
    )
)
echo [INFO] downloading aria2c %HOST_ARCH% ^(multi-connection downloader, ~2MB^)...
set "DL_ZIPTEST=1"
call :dl "%_ARIA_URL%" "%DL_DIR%\_aria2c_tmp.zip" 1000000 180
if errorlevel 1 ( echo [WARN] aria2c unavailable; using single-thread download. & exit /b 0 )
powershell.exe -NoProfile -ExecutionPolicy Bypass -Command "$ProgressPreference='SilentlyContinue'; Expand-Archive -Path '%DL_DIR%\_aria2c_tmp.zip' -DestinationPath '%DL_DIR%\_aria2c_tmp' -Force; Get-ChildItem '%DL_DIR%\_aria2c_tmp' -Recurse -Filter aria2c.exe | Select-Object -First 1 | Copy-Item -Destination 'data\bin\aria2c\aria2c.exe' -Force; Remove-Item '%DL_DIR%\_aria2c_tmp' -Recurse -Force"
del /f /q "%DL_DIR%\_aria2c_tmp.zip" 2>nul
if not exist "%_ARIA_EXE%" ( echo [WARN] aria2c unpack failed; using single-thread download. & exit /b 0 )
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "scripts\setup\check_pe_arch.ps1" -Path "%_ARIA_EXE%" -Arch %HOST_ARCH%
if errorlevel 1 ( del /f /q "%_ARIA_EXE%" 2>nul & echo [WARN] downloaded aria2c has the wrong arch; using single-thread download. & exit /b 0 )
echo [OK] aria2c ready.
exit /b 0

REM :fetch_vendor - ARM64 only. Downloads vendor-deps.7z (~210MB, ~420MB unpacked) and keeps only what
REM   ARM64 needs: whl, bin\arm64, tiktoken, nltk_data, g2p_data (drops openblas + bin\x64 dups
REM   are kept small).
:fetch_vendor
echo [INFO] ARM64 vendor wheels missing; fetching vendor-deps.7z ^(~210MB download, ~420MB unpacked^)...
REM A ".aria2" control file next to it = unfinished download: resume it through :dl.
set "_VDL=0"
if not exist "%DL_DIR%\vendor-deps.7z" set "_VDL=1"
if exist "%DL_DIR%\vendor-deps.7z.aria2" set "_VDL=1"
if "%_VDL%"=="1" (
    call :dl "%VDEPS_URL%" "%DL_DIR%\vendor-deps.7z" 20000000 1800
)
if exist "%DL_DIR%\vendor-deps.7z.aria2" (
    echo [WARN] vendor-deps.7z download did not finish ^(it resumes on the next run^).
    exit /b 1
)
if not exist "%DL_DIR%\vendor-deps.7z" (
    echo [WARN] vendor-deps.7z download failed.
    exit /b 1
)
REM Unpack: the Windows built-in tar.exe ^(bsdtar^) reads .7z, so no extra download. The archive uses an
REM ARM64 BCJ filter that older bsdtar builds may not know, so the result is verified and 7zr.exe
REM ^(downloaded only then^) is the fallback. Full path on purpose: a GNU tar earlier on PATH cannot read 7z.
REM QAI_UNPACK=7zr forces 7zr.exe.
set "_VD=%DL_DIR%\_vd_tmp"
set "_UNPACKED="
if exist "%_VD%" rmdir /s /q "%_VD%"
if /i not "%QAI_UNPACK%"=="7zr" if exist "%SystemRoot%\System32\tar.exe" (
    echo [INFO] unpacking with built-in tar.exe ...
    mkdir "%_VD%"
    "%SystemRoot%\System32\tar.exe" -xf "%DL_DIR%\vendor-deps.7z" -C "%_VD%"
    if not errorlevel 1 if exist "%_VD%\whl" set "_UNPACKED=tar"
    if not errorlevel 1 if exist "%_VD%\vendor\whl" set "_UNPACKED=tar"
    if not defined _UNPACKED (
        echo [WARN] tar.exe could not unpack the bundle; trying 7zr.exe instead.
        rmdir /s /q "%_VD%" 2>nul
    )
)
if not defined _UNPACKED call :unpack_7zr
if not defined _UNPACKED (
    echo [WARN] vendor-deps.7z could not be unpacked ^(damaged download?^). The file was deleted so the next run fetches a fresh copy.
    del /f /q "%DL_DIR%\vendor-deps.7z" 2>nul
    rmdir /s /q "%_VD%" 2>nul
    exit /b 1
)
if not exist "vendor" mkdir "vendor"
powershell.exe -NoProfile -ExecutionPolicy Bypass -Command "$t='%_VD%'; $s= if (Test-Path (Join-Path $t 'vendor')) { Join-Path $t 'vendor' } else { $t }; foreach ($n in 'whl','tiktoken','nltk_data','g2p_data') { $p=Join-Path $s $n; if (Test-Path $p) { Copy-Item -LiteralPath $p -Destination 'vendor' -Recurse -Force } }; New-Item -ItemType Directory -Force 'vendor\bin\arm64' | Out-Null; $b=Join-Path $s 'bin\arm64'; if (Test-Path $b) { Copy-Item -Path (Join-Path $b '*') -Destination 'vendor\bin\arm64' -Recurse -Force -Exclude 'guard64.dll','guard-injector.exe' }"
rmdir /s /q "%_VD%" 2>nul
if not exist "vendor\whl\%VENDOR_MARKER_WHL%" (
    echo [WARN] the unpacked bundle has no vendor\whl\%VENDOR_MARKER_WHL% ^(wrong or incomplete archive^).
    del /f /q "%DL_DIR%\vendor-deps.7z" 2>nul
    exit /b 1
)
del /f /q "%DL_DIR%\vendor-deps.7z" 2>nul
echo [OK]   vendor bundle merged.
exit /b 0

REM :unpack_7zr - fallback unpacker: fetch 7zr.exe ^(~0.6MB^) if needed, unpack into %_VD%. Sets _UNPACKED=7zr on success.
:unpack_7zr
if not exist "data\bin\7zr" mkdir "data\bin\7zr"
REM ~0.6 MB: an unfinished copy is simply fetched again.
if exist "data\bin\7zr\7zr.exe.aria2" del /f /q "data\bin\7zr\7zr.exe" "data\bin\7zr\7zr.exe.aria2" 2>nul
if not exist "data\bin\7zr\7zr.exe" (
    call :dl "https://www.7-zip.org/a/7zr.exe" "data\bin\7zr\7zr.exe" 100000 60
)
if exist "data\bin\7zr\7zr.exe.aria2" ( echo [WARN] 7zr.exe download did not finish. & exit /b 0 )
if not exist "data\bin\7zr\7zr.exe" ( echo [WARN] no 7zr.exe available. & exit /b 0 )
echo [INFO] unpacking with 7zr.exe ...
if exist "%_VD%" rmdir /s /q "%_VD%"
"data\bin\7zr\7zr.exe" x -y "-o%_VD%" "%DL_DIR%\vendor-deps.7z" -bso0 -bsp0
if errorlevel 1 exit /b 0
if exist "%_VD%\whl" set "_UNPACKED=7zr"
if exist "%_VD%\vendor\whl" set "_UNPACKED=7zr"
exit /b 0

REM :fetch_guard - guard64.dll (+ ARM64 injector); small, non-fatal.
REM guard.zip from the GitHub release is the ONLY accepted source: the vendor-deps bundle carries an older
REM build of the same files and :fetch_vendor drops them. Existence of the file proves nothing about its
REM origin, so vendor\bin\guard.source records the URL it was extracted from; skip only when that equals
REM the current URL (Setup.bat uses the same marker, so the two scripts never re-download each other's result).
:fetch_guard
set "_GURL=%GUARD_RELEASE_BASE%/guard.zip"
set "_GMARK=vendor\bin\guard.source"
set "_GSRC="
if exist "%_GMARK%" set /p _GSRC=<"%_GMARK%"
if /i "%_GSRC%"=="%_GURL%" if exist "vendor\bin\%HOST_ARCH%\guard64.dll" (
    echo [SKIP] guard64.dll already installed from guard.zip.
    exit /b 0
)
if exist "vendor\bin\%HOST_ARCH%\guard64.dll" echo [INFO] guard64.dll present but not from the GitHub guard.zip ^(bundle copy / unknown^); replacing it.
if not exist "vendor\bin\arm64" mkdir "vendor\bin\arm64"
if not exist "vendor\bin\x64"   mkdir "vendor\bin\x64"
set "DL_ZIPTEST=1"
call :dl "%_GURL%" "%DL_DIR%\guard.zip" 300000 300
if errorlevel 1 ( echo [WARN] guard.zip unavailable; native FileGuard inactive. & exit /b 0 )
powershell.exe -NoProfile -ExecutionPolicy Bypass -Command "$ProgressPreference='SilentlyContinue'; Expand-Archive -Path '%DL_DIR%\guard.zip' -DestinationPath '%DL_DIR%\_guard_tmp' -Force; foreach ($f in 'arm64\guard64.dll','x64\guard64.dll','arm64\guard-injector.exe') { $s=Join-Path '%DL_DIR%\_guard_tmp' $f; $d=Join-Path 'vendor\bin' $f; if (Test-Path $s) { Copy-Item $s $d -Force } elseif (Test-Path $d) { Remove-Item $d -Force } }; Remove-Item '%DL_DIR%\_guard_tmp' -Recurse -Force"
del /f /q "%DL_DIR%\guard.zip" 2>nul
if exist "vendor\bin\%HOST_ARCH%\guard64.dll" >"%_GMARK%" echo %_GURL%
exit /b 0

REM ===========================================================================
REM  :builder (--builder) - model-conversion environment, self-contained (never calls Setup.bat):
REM    8a x86_64 Python 3.10 venv (.venv_x64_310)   8b QAIRT SDK (version pinned in scripts\qairt_release.json)
REM    8c converter deps into .venv_x64_310         8d inference deps into the runtime venv
REM    8e data\config\qairt_env.json + verify
REM  Only the DLC flow (ONNX -> DLC -> .bin, run_pipeline.py) is supported; it needs no compiler, so Visual Studio
REM  is not installed. The legacy DLL flow (run_pipeline_legacy.py) is not supported.
REM  The Python-side work is done by scripts\setup\setup_qairt_env.py.
REM ===========================================================================
:builder
REM converter / inference wheels (torch, tensorflow) are hundreds of MB: the original generous read timeout.
if "%_UV_TIMEOUT_DEFAULTED%"=="1" set "UV_HTTP_TIMEOUT=300"
set "QB_HELPER=scripts\setup\setup_qairt_env.py"
set "VENV_310_DIR=%ENVS_DIR%\.venv_x64_310"
set "PY310_SPEC=cpython-3.10-windows-x86_64"
set "QAIRT_VERSION="
if not exist "scripts\qairt_release.json" ( echo [ERROR] scripts\qairt_release.json not found ^(it pins the QAIRT SDK version^). & exit /b 1 )
for /f "usebackq delims=" %%V in (`powershell.exe -NoProfile -ExecutionPolicy Bypass -Command "try { (Get-Content -Raw -LiteralPath 'scripts\qairt_release.json' | ConvertFrom-Json).qairt_version } catch { exit 1 }" 2^>nul`) do set "QAIRT_VERSION=%%V"
if not defined QAIRT_VERSION ( echo [ERROR] could not read qairt_version from scripts\qairt_release.json. & exit /b 1 )
set "QAIRT_SDK_ROOT=C:\Qualcomm\AIStack\QAIRT\%QAIRT_VERSION%"
set "QAIRT_MARK=%QAIRT_SDK_ROOT%\bin\aarch64-windows-msvc\qnn-context-binary-generator.exe"
REM setup_qairt_env.py only looks for uv at data\bin\uv\uv.exe on Windows.
call :ensure_local_uv
if not exist "%UV_BIN_DIR%\uv.exe" ( echo [ERROR] data\bin\uv\uv.exe is required by the builder steps. & exit /b 1 )

echo.
echo -- Step 8a: x86_64 Python 3.10 venv ^(model conversion^) ------------------------
call :b_venv310
if errorlevel 1 exit /b 1
call :tick "8a x64 Python 3.10 venv"

echo.
echo -- Step 8b: QAIRT SDK %QAIRT_VERSION% ------------------------------------------
call :b_qairt
if errorlevel 1 exit /b 1
call :tick "8b QAIRT SDK"

echo.
echo -- Step 8c: converter deps ^(.venv_x64_310^) --------------------------------------
REM _BREADY: the final line says "ready" only when every builder step really succeeded.
set "_BREADY=1"
"%VENV_310_DIR%\Scripts\python.exe" "%QB_HELPER%" --install-python-deps
if errorlevel 1 ( echo [WARN] some x64 converter deps failed ^(non-fatal^). & set "_BREADY=0" )
call :tick "8c converter deps (x64 venv)"

echo.
echo -- Step 8d: inference deps ^(%VENV_DIR_NAME%^) -------------------------------------
REM App Builder Pack deps (whisper / melotts / ...) belong to --with-apps (Step 5e), not to the builder.
set "QAI_SKIP_PACK_DEPS=1"
"%VPY%" "%QB_HELPER%" --install-inference-deps --host-arch %HOST_ARCH%
if errorlevel 1 ( echo [WARN] some inference deps failed ^(non-fatal^). & set "_BREADY=0" )
set "QAI_SKIP_PACK_DEPS="
call :tick "8d inference deps (runtime venv)"

echo.
echo -- Step 8e: data\config\qairt_env.json + verify --------------------------------
"%VPY%" "%QB_HELPER%" --gen-config --sdk-root "%QAIRT_SDK_ROOT%" --host-arch %HOST_ARCH%
if errorlevel 1 ( echo [ERROR] data\config\qairt_env.json could not be generated. & exit /b 1 )
if not exist "data\config\qairt_env.json" ( echo [ERROR] data\config\qairt_env.json could not be generated. & exit /b 1 )
echo [OK]   data\config\qairt_env.json generated.
"%VPY%" "%QB_HELPER%" --verify --sdk-root "%QAIRT_SDK_ROOT%" --host-arch %HOST_ARCH%
if errorlevel 1 ( echo [WARN] the verifier reported missing pieces ^(see above^). & set "_BREADY=0" )
call :tick "8e qairt_env.json + verify"
if "%_BREADY%"=="1" (
    echo [OK]   model-builder environment ready: "%QAIRT_SDK_ROOT%"
) else (
    echo [WARN] model-builder environment is INCOMPLETE - see the warnings above; run the setup again with --builder.
)
exit /b 0

REM :b_venv310 - x86_64 Python 3.10 venv for the QNN converters (complete = python + activate.bat + pip).
:b_venv310
set "_P310=%VENV_310_DIR%\Scripts\python.exe"
if not exist "%_P310%" goto :b_venv310_make
if not exist "%VENV_310_DIR%\Scripts\activate.bat" goto :b_venv310_make
"%_P310%" -m pip --version >nul 2>&1
if errorlevel 1 goto :b_venv310_make
echo [SKIP] .venv_x64_310 already complete: %VENV_310_DIR%
exit /b 0
:b_venv310_make
REM always install (idempotent) - see Step 3: a find pre-check would not repair a missing minor-version link
echo [INFO] installing / checking %PY310_SPEC% ...
"%UV_EXE%" python install --no-bin --no-registry %PY310_SPEC%
if errorlevel 1 ( echo [ERROR] uv could not install %PY310_SPEC%. Try --mirror cn or --proxy. & exit /b 1 )
echo [INFO] creating .venv_x64_310 ...
REM --no-project: the repo's pyproject.toml requires Python 3.13; this venv is deliberately 3.10.
"%UV_EXE%" venv "%VENV_310_DIR%" --python %PY310_SPEC% --seed --allow-existing --no-project
if errorlevel 1 ( echo [ERROR] could not create .venv_x64_310. & exit /b 1 )
if not exist "%VENV_310_DIR%\Scripts\activate.bat" ( echo [ERROR] .venv_x64_310 is incomplete after creation. & exit /b 1 )
"%_P310%" "scripts\setup\install_pycache_pth.py" --venv "%VENV_310_DIR%" --repo-root "%ROOT_DIR%." >nul 2>&1
echo [OK]   .venv_x64_310 created: %VENV_310_DIR%
exit /b 0

REM :b_qairt - QAIRT SDK into C:\Qualcomm\AIStack\QAIRT\<version>. Zip source, in order:
REM   vendor\qairt\v<ver>.zip (pre-placed) > data\sdk\qairt\v<ver>.zip (kept from an earlier run) > download.
REM   Our own download is kept as data\sdk\qairt\v<ver>.zip so single SDK files can be repaired later.
:b_qairt
if exist "%QAIRT_MARK%" ( echo [SKIP] QAIRT SDK already installed: %QAIRT_SDK_ROOT% & goto :b_qairt_backup )
set "_QKEPT=data\sdk\qairt\v%QAIRT_VERSION%.zip"
set "_QTMP=%DL_DIR%\_qairt_tmp.zip"
set "_QOWN=0"
set "_QZIP=vendor\qairt\v%QAIRT_VERSION%.zip"
if exist "%_QZIP%" goto :b_qairt_have
set "_QOWN=2"
set "_QZIP=%_QKEPT%"
if exist "%_QZIP%" goto :b_qairt_have
set "_QOWN=1"
set "_QZIP=%_QTMP%"
echo [INFO] downloading QAIRT SDK %QAIRT_VERSION% ^(~2GB; resumable - re-running continues where it stopped^)...
set "DL_ZIPTEST=1"
call :dl "https://softwarecenter.qualcomm.com/api/download/software/sdks/Qualcomm_AI_Runtime_Community/All/%QAIRT_VERSION%/v%QAIRT_VERSION%.zip" "%_QTMP%" 1500000000 3600
if errorlevel 1 goto :b_qairt_dlfail
if not exist "%_QTMP%" goto :b_qairt_dlfail
:b_qairt_have
echo [INFO] SDK zip: %_QZIP%
call :ensure_7za
set "_QX=C:\Qualcomm\AIStack\QAIRT\_extract_tmp"
if not exist "C:\Qualcomm\AIStack\QAIRT" mkdir "C:\Qualcomm\AIStack\QAIRT"
if exist "%_QX%" rmdir /s /q "%_QX%"
if not exist "data\bin\7zr\7za.exe" goto :b_qairt_psx
echo [INFO] extracting with 7za.exe ...
"data\bin\7zr\7za.exe" x -y "-o%_QX%" "%_QZIP%" -bso0 -bsp1 -bse2
if not errorlevel 1 goto :b_qairt_move
echo [WARN] 7za.exe extraction failed; trying Expand-Archive ^(slow, 15-40 min^)...
if exist "%_QX%" rmdir /s /q "%_QX%"
:b_qairt_psx
echo [INFO] extracting with Expand-Archive ^(slow, 15-40 min^)...
powershell.exe -NoProfile -ExecutionPolicy Bypass -Command "$ProgressPreference='SilentlyContinue'; Expand-Archive -LiteralPath '%_QZIP%' -DestinationPath '%_QX%' -Force"
if errorlevel 1 goto :b_qairt_xfail
:b_qairt_move
powershell.exe -NoProfile -ExecutionPolicy Bypass -Command "$s = Get-ChildItem -LiteralPath '%_QX%' -Recurse -Directory | Where-Object { $_.Name -eq '%QAIRT_VERSION%' } | Select-Object -First 1; if (-not $s) { exit 1 }; if (Test-Path -LiteralPath '%QAIRT_SDK_ROOT%') { Remove-Item -LiteralPath '%QAIRT_SDK_ROOT%' -Recurse -Force }; Move-Item -LiteralPath $s.FullName -Destination '%QAIRT_SDK_ROOT%' -Force"
set "_MV=%errorlevel%"
if exist "%_QX%" rmdir /s /q "%_QX%"
if not "%_MV%"=="0" goto :b_qairt_xfail
if not exist "%QAIRT_MARK%" goto :b_qairt_xfail
echo [OK]   QAIRT SDK installed: %QAIRT_SDK_ROOT%
if not "%_QOWN%"=="1" goto :b_qairt_backup
if not exist "data\sdk\qairt" mkdir "data\sdk\qairt"
if exist "%_QKEPT%" ( del /f /q "%_QTMP%" ) else ( move /y "%_QTMP%" "%_QKEPT%" >nul )
if exist "%_QKEPT%" echo [OK]   kept SDK zip for repairs: %_QKEPT%
goto :b_qairt_backup
:b_qairt_dlfail
echo [ERROR] QAIRT SDK download failed. Re-run to resume, or download it manually and save it as
echo [ERROR]     "%ROOT_DIR%vendor\qairt\v%QAIRT_VERSION%.zip"
exit /b 1
:b_qairt_xfail
echo [ERROR] QAIRT SDK extraction failed ^(expected %QAIRT_MARK%^).
if "%_QOWN%"=="0" ( echo [ERROR] check or replace the pre-placed %_QZIP%. & exit /b 1 )
echo [ERROR] deleting %_QZIP% so the next run fetches a clean copy.
del /f /q "%_QZIP%" 2>nul
exit /b 1
:b_qairt_backup
REM Back up the SDK launcher scripts (extension-less Python entry points) and qnn-context-binary-generator.exe:
REM they are the files most often damaged (edited / truncated by a misdirected redirect). Best-effort.
set "_QBK=%ROOT_DIR%data\sdk\qairt-scripts"
powershell.exe -NoProfile -ExecutionPolicy Bypass -Command "$ErrorActionPreference='SilentlyContinue'; $n=0; foreach ($a in 'aarch64-windows-msvc','x86_64-windows-msvc') { $b = Join-Path '%QAIRT_SDK_ROOT%\bin' $a; if (-not (Test-Path -LiteralPath $b)) { continue }; $o = Join-Path '%_QBK%' $a; New-Item -ItemType Directory -Force -Path $o | Out-Null; Get-ChildItem -LiteralPath $b -File | Where-Object { ($_.Extension -eq '' -or $_.Name -eq 'qnn-context-binary-generator.exe') -and $_.Length -gt 0 } | ForEach-Object { $t = Join-Path $o $_.Name; if (-not (Test-Path -LiteralPath $t)) { Copy-Item -LiteralPath $_.FullName -Destination $t; $n++ } } }; Write-Host ('[OK]   SDK launcher scripts backed up (' + $n + ' new) at %_QBK%')"
exit /b 0

REM :ensure_7za - full 7-Zip console (7za.exe, from 7-Zip Extra) for the QAIRT .zip; 7zr.exe reads .7z only.
REM   Non-fatal: without it the SDK is extracted with Expand-Archive (slower).
:ensure_7za
if exist "data\bin\7zr\7za.exe" exit /b 0
if not exist "data\bin\7zr" mkdir "data\bin\7zr"
if not exist "data\bin\7zr\7zr.exe" call :dl "https://www.7-zip.org/a/7zr.exe" "data\bin\7zr\7zr.exe" 100000 60
if not exist "data\bin\7zr\7zr.exe" ( echo [WARN] no 7zr.exe; QAIRT extraction falls back to Expand-Archive. & exit /b 0 )
call :dl "https://www.7-zip.org/a/7z2301-extra.7z" "%DL_DIR%\_7za_extra.7z" 300000 120
if errorlevel 1 ( echo [WARN] 7-Zip Extra unavailable; QAIRT extraction falls back to Expand-Archive. & exit /b 0 )
set "_X7=%DL_DIR%\_7za_extra_tmp"
if exist "%_X7%" rmdir /s /q "%_X7%"
"data\bin\7zr\7zr.exe" x -y "-o%_X7%" "%DL_DIR%\_7za_extra.7z" -bso0 -bsp0 >nul
if exist "%_X7%\7za.exe" copy /y "%_X7%\7za.exe" "data\bin\7zr\7za.exe" >nul
rmdir /s /q "%_X7%" 2>nul
del /f /q "%DL_DIR%\_7za_extra.7z" 2>nul
if exist "data\bin\7zr\7za.exe" ( echo [OK]   7za.exe ready. ) else ( echo [WARN] 7za.exe bootstrap failed; QAIRT extraction falls back to Expand-Archive. )
exit /b 0

REM :ensure_local_uv - make sure data\bin\uv\uv.exe exists (step 2 may have reused a uv from PATH):
REM   copy the PATH one, else take it from the PyPI wheel.
:ensure_local_uv
if exist "%UV_BIN_DIR%\uv.exe" exit /b 0
if not exist "%UV_BIN_DIR%" mkdir "%UV_BIN_DIR%"
set "_UVSRC="
for /f "delims=" %%U in ('where uv.exe 2^>nul') do if not defined _UVSRC set "_UVSRC=%%U"
if defined _UVSRC copy /y "%_UVSRC%" "%UV_BIN_DIR%\uv.exe" >nul 2>&1
if exist "%UV_BIN_DIR%\uv.exe" exit /b 0
call :pypi_exe uv %WHL_PLAT% "uv.exe,uvx.exe" "%UV_BIN_DIR%" ""
exit /b 0

REM :pypi_exe <package> <platform> <exe,exe> <outdir> <version|""> - take native exes out of a PyPI wheel
REM   (scripts\setup\fetch_pypi_exe.ps1). Never fatal: the caller checks the exe and falls back to GitHub.
REM   Index order follows QAI_NET_PROFILE (cn = tuna first). QAI_NO_PYPI_EXE=1 skips this path.
:pypi_exe
if "%QAI_NO_PYPI_EXE%"=="1" ( echo [SKIP] QAI_NO_PYPI_EXE=1: not using PyPI wheels for %~1. & exit /b 0 )
set "_PF=-Profile official"
if /i "%QAI_NET_PROFILE%"=="cn" set "_PF=-Profile cn"
set "_PA="
if exist "data\bin\aria2c\aria2c.exe" set "_PA=-Aria2cExe "data\bin\aria2c\aria2c.exe""
set "_PP="
if defined HTTPS_PROXY set "_PP=-ProxyUrl "%HTTPS_PROXY%""
set "_PV="
if not "%~5"=="" set "_PV=-Version %~5"
echo [INFO] %~1 from PyPI wheel ^(%~2^)...
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "scripts\setup\fetch_pypi_exe.ps1" -Package "%~1" -Platform "%~2" -Exe "%~3" -OutDir "%~4" -WorkDir "%DL_DIR%" %_PV% %_PF% %_PA% %_PP%
if errorlevel 1 echo [WARN] PyPI wheel path failed for %~1; falling back to the GitHub release.
exit /b 0

REM :fetch_astgrep - opt-in (--with-astgrep).
:fetch_astgrep
if exist "vendor\bin\%HOST_ARCH%\ast-grep.exe" (
    echo [SKIP] ast-grep present.
    exit /b 0
)
if not exist "vendor\bin\%HOST_ARCH%" mkdir "vendor\bin\%HOST_ARCH%"
REM Pinned 0.45.1 (same as the GitHub fallback); PyPI wheel first, no GitHub needed.
call :pypi_exe ast-grep-cli %WHL_PLAT% "ast-grep.exe,sg.exe" "vendor\bin\%HOST_ARCH%" 0.45.1
if exist "vendor\bin\%HOST_ARCH%\ast-grep.exe" exit /b 0
echo [INFO] ast-grep: PyPI wheel unavailable, trying the GitHub release...
set "DL_ZIPTEST=1"
call :dl "https://github.com/ast-grep/ast-grep/releases/download/0.45.1/%ASTGREP_ASSET%" "%DL_DIR%\ast-grep.zip" 5000000 300
if errorlevel 1 ( echo [WARN] ast-grep unavailable; ast_grep / ast_edit tools disabled. & exit /b 0 )
powershell.exe -NoProfile -ExecutionPolicy Bypass -Command "$ProgressPreference='SilentlyContinue'; Expand-Archive -Path '%DL_DIR%\ast-grep.zip' -DestinationPath '%DL_DIR%\_ag_tmp' -Force; foreach ($n in 'ast-grep.exe','sg.exe') { $s=Join-Path '%DL_DIR%\_ag_tmp' $n; if (Test-Path $s) { Copy-Item $s 'vendor\bin\%HOST_ARCH%' -Force } }; Remove-Item '%DL_DIR%\_ag_tmp' -Recurse -Force"
del /f /q "%DL_DIR%\ast-grep.zip" 2>nul
exit /b 0

REM :check_qab - import qai_appbuilder and, when that fails, SHOW the real error (it used to be hidden by 2^>nul).
REM   Not fatal: the Model Builder UI starts without it, only NPU inference is unavailable.
REM   Sets QAB_MISSING=1 when qai_appbuilder is not installed at all (the final summary then says so).
:check_qab
set "_QF=%DL_DIR%\_qab_check.txt"
"%VPY%" -c "import qai_appbuilder as q; print('[OK]   qai_appbuilder', getattr(q,'__version__','?'))" >"%_QF%" 2>&1
if not errorlevel 1 ( type "%_QF%" & del /f /q "%_QF%" 2>nul & exit /b 0 )
REM Which module is missing? qai_appbuilder itself (never installed) is a different problem from one of its
REM dependencies (pyyaml, numpy ...) - the old text blamed the dependencies in both cases.
set "_QMOD="
for /f "tokens=2 delims='" %%M in ('findstr /i /c:"No module named" "%_QF%"') do if not defined _QMOD set "_QMOD=%%M"
if /i "%_QMOD%"=="qai_appbuilder" (
    set "QAB_MISSING=1"
    echo [WARN] qai_appbuilder is NOT INSTALLED in "%VENV_DIR%" ^(NPU inference unavailable; Model Builder UI still starts^).
    echo [WARN] Its install step failed earlier - see the lines above.
    if /i "%HOST_ARCH%"=="arm64" (
        echo [WARN] On ARM64 it comes from PyPI. Fix the network ^(proxy / PyPI access^) and run _setup_env.bat again, or run:
        echo [WARN]     "%UV_EXE%" pip install --python "%VPY%" "qai-appbuilder>=%QAI_AB_RELEASE_TAG%,<3"
    ) else (
        echo [WARN] On x64 the wheel comes from the GitHub release. Fix the network ^(proxy / GitHub access^) and run _setup_env.bat again.
        echo [WARN] Or install the wheel by hand: download %RELEASE_BASE%/%QAI_AB_WHL_FILE%
        echo [WARN]     then  "%UV_EXE%" pip install --python "%VPY%" --no-deps ^<that file^>
    )
    del /f /q "%_QF%" 2>nul
    exit /b 0
)
echo [WARN] qai_appbuilder not importable ^(NPU inference unavailable; Model Builder UI still starts^). Python said:
type "%_QF%"
findstr /i /c:"DLL load failed" "%_QF%" >nul 2>&1 && (
    echo [WARN] A native DLL of qai_appbuilder did not load. Usual causes:
    echo [WARN]   * an Application Control / AppLocker / antivirus policy blocked the unsigned .pyd/.dll under
    echo [WARN]     "%VENV_DIR%\Lib\site-packages\qai_appbuilder" ^(Event Viewer: Microsoft-Windows-CodeIntegrity^)
    echo [WARN]   * wrong architecture: this venv is %HOST_ARCH%; the wheel must match ^(win_%HOST_ARCH:x64=amd64%^)
    echo [WARN]   * "initialization routine failed" ^(WinError 1114^): the DLL was found but its start-up code failed - a
    echo [WARN]     runtime-version clash or a CPU/OS feature it needs; the diagnostic report below shows which
)
if defined _QMOD (
    echo [WARN] A Python dependency of qai_appbuilder is missing: the module '%_QMOD%'. Install it with
    echo [WARN]     "%UV_EXE%" pip install --python "%VPY%" pyyaml "numpy<=2.4.4"
)
echo [WARN] Full output saved in %_QF% ^(also re-check with: Console.bat  then  import qai_appbuilder^)
REM Collect the facts needed to explain it (exact Windows error per DLL, runtime DLLs really loaded,
REM signatures, Code Integrity / AppLocker / Defender events). Read-only, a few seconds.
echo [INFO] collecting a diagnostic report ^(scripts\setup\diag_qab.ps1^) ...
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "scripts\setup\diag_qab.ps1" -Python "%VPY%" -OutFile "data\logs\qab_diag.txt" >nul 2>&1
if exist "data\logs\qab_diag.txt" echo [WARN] Diagnostic report: "%ROOT_DIR%data\logs\qab_diag.txt"  ^(send this file when asking for help^)
exit /b 0

REM :install_vendor_whls - ARM64 only; the vendor-deps.7z wheels except qai_appbuilder (that one comes from the
REM   GitHub release, see :install_qai_appbuilder: the bundle only carries the version it was built with).
:install_vendor_whls
set "W=vendor\whl"
"%UV_EXE%" pip install --no-deps "%W%\ripgrep-15.0.0-py3-none-win_arm64.whl" "%W%\kaldi_native_fbank-1.22.3-cp313-cp313-win_arm64.whl" "%W%\pyclipper-1.4.0-cp313-cp313-win_arm64.whl" "%W%\tiktoken-0.12.0-cp313-cp313-win_arm64.whl" "%W%\opencv_python_headless-4.10.0.84-cp313-cp313-win_arm64.whl" "%W%\httptools-0.7.1-cp313-cp313-win_arm64.whl" "%W%\numpy-2.3.1-cp313-cp313-win_arm64.whl" "%W%\aiohttp-3.13.5-cp313-cp313-win_arm64.whl" "%W%\cryptography-45.0.5-cp313-abi3-win_arm64.whl" "%W%\MarkupSafe-2.1.5-cp313-cp313-win_arm64.whl" "%W%\soundfile-0.13.1-cp313-cp313-win_arm64.whl" "%W%\grimp-3.14-cp313-cp313-win_arm64.whl"
if errorlevel 1 exit /b 1
(
    echo aiohttp==3.13.5
    echo cryptography==45.0.5
    echo httptools==0.7.1
    echo MarkupSafe==2.1.5
    echo numpy==2.3.1
    echo opencv-python-headless==4.10.0.84
    echo soundfile==0.13.1
    echo tiktoken==0.12.0
    echo grimp==3.14
    echo ripgrep==15.0.0
    echo kaldi-native-fbank==1.22.3
    echo pyclipper==1.4.0
) > "data\downloads\_constraints.txt"
exit /b 0

REM :install_qai_appbuilder
:install_qai_appbuilder
if /i "%HOST_ARCH%"=="arm64" goto :qab_arm64_pypi
REM ---- x64: GitHub release wheel %QAI_AB_WHL_VERSION% (never PyPI on x64, see the note at the top) ----
REM Skip only when exactly this version is installed. A bare prefix test on the tag would also accept
REM the PyPI ARM64EC wheel (x64 only) and leave a broken package in place. Read the version from the
REM package metadata, not from import, so a wheel that cannot be imported is still recognised.
"%VPY%" -c "import importlib.metadata as m, sys; sys.exit(0 if m.version('qai_appbuilder')=='%QAI_AB_WHL_VERSION%' else 1)" >nul 2>&1
if not errorlevel 1 (
    echo [SKIP] qai_appbuilder %QAI_AB_WHL_VERSION% already installed.
    exit /b 0
)
REM A wheel already sitting in vendor\whl (hand-copied, offline machine) wins over a download.
if exist "vendor\whl\%QAI_AB_WHL_FILE%" (
    "%UV_EXE%" pip install --reinstall --no-deps "vendor\whl\%QAI_AB_WHL_FILE%"
    if not errorlevel 1 exit /b 0
)
set "_WN=%QAI_AB_WHL_FILE%"
REM A cached file below MinSize is a partial download from an earlier run: drop it and fetch again.
if exist "%DL_DIR%\%_WN%" for %%F in ("%DL_DIR%\%_WN%") do if %%~zF LSS 500000 del /f /q "%DL_DIR%\%_WN%"
REM A ".aria2" control file next to it means an interrupted download (it can be near full size already):
REM go through :dl, which resumes it, instead of installing the partial file.
set "_QDL=0"
if not exist "%DL_DIR%\%_WN%" set "_QDL=1"
if exist "%DL_DIR%\%_WN%.aria2" set "_QDL=1"
if "%_QDL%"=="1" (
    echo [INFO] downloading qai_appbuilder %QAI_AB_WHL_VERSION% ^(%HOST_ARCH%^) from the GitHub release...
    call :dl "%RELEASE_BASE%/%_WN%" "%DL_DIR%\%_WN%" 500000 300
)
if not exist "%DL_DIR%\%_WN%" goto :qab_fail
REM Failed download that left a resumable partial: never install it - the next run resumes it.
if exist "%DL_DIR%\%_WN%.aria2" goto :qab_fail
"%UV_EXE%" pip install --reinstall --no-deps "%DL_DIR%\%_WN%"
if errorlevel 1 (
    REM A cached wheel that does not install is broken: drop it, or every Repair reuses it and fails again.
    del /f /q "%DL_DIR%\%_WN%" "%DL_DIR%\%_WN%.aria2" 2>nul
    goto :qab_fail
)
echo [OK]   qai_appbuilder %QAI_AB_WHL_VERSION% installed ^(%HOST_ARCH%, GitHub release^).
exit /b 0

REM ---- ARM64: qai-appbuilder comes from PyPI (pyproject.toml, step 5b). Verify the installed version is at least the
REM minimum for the pinned QAIRT SDK; if it is missing or older (e.g. step 5b was skipped because the rest of the
REM closure was already importable) install it from PyPI now. A newer version is accepted and never downgraded.
:qab_arm64_pypi
"%VPY%" -c "import importlib.metadata as m, sys; v=tuple(int(x) for x in m.version('qai_appbuilder').split('.')[:3]); need=tuple(int(x) for x in '%QAI_AB_RELEASE_TAG%'.split('.')); sys.exit(0 if v>=need else 1)" >nul 2>&1
if not errorlevel 1 (
    echo [SKIP] qai_appbuilder already installed ^(at least %QAI_AB_RELEASE_TAG%^).
    exit /b 0
)
echo [INFO] installing qai-appbuilder ^(>=%QAI_AB_RELEASE_TAG%, PyPI^)...
set UR_CMD="%UV_EXE%" pip install "qai-appbuilder>=%QAI_AB_RELEASE_TAG%,<3"
call :uv_retry qab
if errorlevel 1 goto :qab_fail
echo [OK]   qai_appbuilder installed ^(arm64, PyPI^).
exit /b 0

:qab_fail
set "QAB_MISSING=1"
echo [WARN] qai_appbuilder not installed; NPU inference unavailable until it is.
exit /b 0
