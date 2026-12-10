@echo off
rem ==========================================================================
rem  English Phoneme Dictation (IPA) - one-click installer and launcher
rem
rem  Double-click this file.
rem   - First run : installs uv, Python, libraries and the phoneme model
rem                 into the "runtime" folder next to this file (~3 GB).
rem   - Next runs : starts the program right away (works offline).
rem  Nothing is installed outside this folder; delete the folder to remove.
rem
rem  NOTE: keep this header ASCII-only. Korean text starts after "chcp 65001".
rem ==========================================================================
setlocal EnableExtensions DisableDelayedExpansion
chcp 65001 >nul 2>&1
cd /d "%~dp0"
title 영어 음소 받아쓰기

set "APP_VERSION=1.0.0"
set "UV_VERSION=0.11.32"
set "UV_WHEEL_URL=https://files.pythonhosted.org/packages/57/60/a645cca710448004268b7731c4dc6fc7d084a7c620fc73ecc2127cb61661/uv-0.11.32-py3-none-win_amd64.whl"
set "UV_WHEEL_SHA256=855632ee1d2a8491986efa54c562b806cd32477761889a1e13624b519d98a45e"
set "PY_REQUEST=cpython-3.12-windows-x86_64-none"

set "ROOT=%~dp0"
set "ROOT=%ROOT:~0,-1%"
set "APPDIR=%ROOT%\app"
set "RT=%ROOT%\runtime"
set "UV_EXE=%RT%\uv\uv.exe"
set "VENV=%RT%\venv"
set "PY=%VENV%\Scripts\python.exe"
set "PYW=%VENV%\Scripts\pythonw.exe"
set "MARKER=%RT%\installed.txt"
set "MODEL_MARKER=%RT%\model\wav2vec2-lv-60-espeak-cv-ft\model_ready.json"

rem --- keep every file inside this folder -------------------------------
set "UV_CACHE_DIR=%RT%\cache"
set "UV_PYTHON_INSTALL_DIR=%RT%\python"
set "UV_PYTHON_INSTALL_BIN=0"
set "UV_PYTHON_INSTALL_REGISTRY=0"
set "UV_MANAGED_PYTHON=1"
set "UV_PROJECT_ENVIRONMENT=%VENV%"
set "HF_HOME=%RT%\hf-cache"
set "HF_HUB_DISABLE_TELEMETRY=1"
set "PYTHONUTF8=1"
set "PHONEME_RUNTIME_DIR=%RT%"

if not exist "%APPDIR%\phoneme_app.py" goto err_not_extracted

rem --- already installed? then just start -------------------------------
if /i "%~1"=="/repair" goto install
if not exist "%MARKER%" goto install
set "INSTALLED="
set /p INSTALLED=<"%MARKER%"
if not "%INSTALLED%"=="%APP_VERSION%" goto install
if not exist "%PYW%" goto install
if not exist "%MODEL_MARKER%" goto install
"%PY%" -c "import tkinter, numpy" >nul 2>&1
if errorlevel 1 goto install
goto launch

rem ======================================================================
:install
title 영어 음소 받아쓰기 - 설치 중
echo.
echo  ================================================================
echo    영어 음소 받아쓰기 (IPA)  -  처음 한 번 설치합니다
echo  ================================================================
echo    설치 위치 : 이 폴더 안의 runtime 폴더 (다른 곳은 건드리지 않음)
echo    필요 용량 : 약 3GB      걸리는 시간 : 인터넷 속도에 따라 5~30분
echo    다 되면 프로그램이 저절로 열립니다. 이 창을 닫지 말고 기다려 주세요.
echo  ================================================================
echo.

set "ARCH=%PROCESSOR_ARCHITECTURE%"
if defined PROCESSOR_ARCHITEW6432 set "ARCH=%PROCESSOR_ARCHITEW6432%"
if /i "%ARCH%"=="x86" goto err_32bit

set "NEED_CONFIRM="
if not "x%ROOT:OneDrive=%"=="x%ROOT%" call :warn_onedrive
if not "%ROOT:~80,1%"=="" call :warn_long_path
if defined NEED_CONFIRM call :confirm

if not exist "%RT%" mkdir "%RT%"
if not exist "%RT%" goto err_write
call :detect_proxy

echo [1/3] 설치 도구(uv) 준비
call :ensure_uv
if errorlevel 1 goto err_uv

echo.
echo [2/3] Python 과 음성 인식 라이브러리 설치 (약 200MB 내려받기)
set "ATTEMPT=0"
:deps_try
set /a ATTEMPT+=1
"%UV_EXE%" python install %PY_REQUEST%
if errorlevel 1 goto deps_retry
"%UV_EXE%" sync --frozen --project "%APPDIR%" --python %PY_REQUEST%
if errorlevel 1 goto deps_retry
goto deps_ok
:deps_retry
if %ATTEMPT% GEQ 3 goto err_deps
echo.
echo   문제가 생겨 설정을 바꿔 다시 시도합니다... (%ATTEMPT%/2)
if %ATTEMPT%==1 set "UV_SYSTEM_CERTS=1"
if %ATTEMPT%==2 set "UV_PYTHON_INSTALL_MIRROR=https://github.com/astral-sh/python-build-standalone/releases/download"
call :sleep 5
goto deps_try
:deps_ok
if not exist "%PYW%" goto err_deps

echo.
echo [3/3] 음소 인식 모델 내려받기 (약 1.3GB, 처음 한 번만)
"%PY%" "%APPDIR%\download_model.py"
if errorlevel 1 goto err_model

>"%MARKER%" echo %APP_VERSION%
echo.
echo  ================================================================
echo    설치가 끝났습니다! 프로그램을 엽니다.
echo    (처음 열 때는 모델을 불러오느라 1분쯤 걸릴 수 있습니다)
echo    다음부터는 START.bat 을 더블클릭하면 바로 열립니다.
echo  ================================================================
call :sleep 4

rem ======================================================================
:launch
if defined PHONEME_NO_LAUNCH goto done
start "" "%PYW%" "%APPDIR%\phoneme_app.py"
:done
endlocal
exit /b 0

rem ======================================================================
:err_not_extracted
echo.
echo  [안내] 압축 파일(ZIP) 안에서 바로 실행하신 것 같습니다.
echo         ZIP 파일을 마우스 오른쪽 버튼으로 눌러 [압축 풀기] 한 다음,
echo         압축을 푼 폴더 안의 START.bat 을 실행해 주세요.
goto fail

:err_32bit
echo  [오류] 32비트 Windows 에서는 사용할 수 없습니다. 64비트 Windows 10/11 이 필요합니다.
goto fail

:err_write
echo  [오류] 이 폴더에 runtime 폴더를 만들 수 없습니다. 쓰기 권한이 있는 곳으로 옮겨 주세요.
goto fail

:err_uv
echo.
echo  [오류] 설치 도구(uv)를 내려받지 못했습니다.
echo         - 인터넷 연결을 확인하세요. (pypi.org, files.pythonhosted.org 접속 필요)
echo         - 회사망이라면 보안 프로그램이나 프록시가 막고 있을 수 있습니다.
goto fail

:err_deps
echo.
echo  [오류] Python 또는 라이브러리 설치에 실패했습니다. 위쪽의 오류 메시지를 확인하세요.
echo         - 인터넷 연결을 확인한 뒤 START.bat 을 다시 실행하면 이어서 설치합니다.
echo         - 회사망이라면 보안 프로그램이나 프록시가 막고 있을 수 있습니다.
echo         - 디스크 여유 공간(약 3GB)이 충분한지 확인하세요.
goto fail

:err_model
echo.
echo  [오류] 모델을 내려받지 못했습니다. START.bat 을 다시 실행하면 받던 곳부터 이어 받습니다.
goto fail

:fail
echo.
echo  이 창의 내용을 캡처해 두시면 문제를 해결하는 데 도움이 됩니다.
if not defined PHONEME_NO_PAUSE pause
endlocal
exit /b 1

rem ======================================================================
rem  subroutines
rem ======================================================================
:ensure_uv
if exist "%UV_EXE%" exit /b 0
if not exist "%RT%\uv" mkdir "%RT%\uv"
set "UV_DL=%RT%\uv\uv-download.zip"
set "UV_TMP=%RT%\uv\extract"
set "UV_EXTRACTED=%RT%\uv\extract\uv-%UV_VERSION%.data\scripts\uv.exe"
if exist "%UV_DL%" del /f /q "%UV_DL%" >nul 2>&1
echo   uv %UV_VERSION% 내려받는 중...
curl.exe --fail --location --silent --show-error --retry 3 --retry-delay 2 --connect-timeout 30 --ssl-revoke-best-effort --output "%UV_DL%" "%UV_WHEEL_URL%"
if errorlevel 1 del /f /q "%UV_DL%" >nul 2>&1
if not exist "%UV_DL%" call :download_ps "%UV_WHEEL_URL%" "%UV_DL%"
if not exist "%UV_DL%" exit /b 1
call :check_sha256 "%UV_DL%" "%UV_WHEEL_SHA256%"
if errorlevel 1 goto ensure_uv_badhash
call :unzip_uv
if errorlevel 1 exit /b 1
move /y "%UV_EXTRACTED%" "%UV_EXE%" >nul
rd /s /q "%UV_TMP%" >nul 2>&1
del /f /q "%UV_DL%" >nul 2>&1
if not exist "%UV_EXE%" exit /b 1
"%UV_EXE%" --version
exit /b 0
:ensure_uv_badhash
del /f /q "%UV_DL%" >nul 2>&1
echo   내려받은 파일이 올바르지 않습니다. (SHA256 불일치)
exit /b 1

:unzip_uv
rem tar.exe gets only short ASCII relative paths: it cannot handle every non-ASCII folder name
if exist "%UV_TMP%" rd /s /q "%UV_TMP%"
mkdir "%UV_TMP%"
pushd "%UV_TMP%"
tar.exe -xf "..\uv-download.zip" >nul 2>&1
popd
if exist "%UV_EXTRACTED%" exit /b 0
rd /s /q "%UV_TMP%" >nul 2>&1
powershell -NoProfile -NonInteractive -Command "Add-Type -AssemblyName System.IO.Compression.FileSystem; [System.IO.Compression.ZipFile]::ExtractToDirectory('%UV_DL%', '%UV_TMP%')"
if exist "%UV_EXTRACTED%" exit /b 0
exit /b 1

:download_ps
echo   PowerShell 로 다시 내려받는 중...
powershell -NoProfile -NonInteractive -Command "[Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor 3072; $w = New-Object Net.WebClient; if ($w.Proxy) { $w.Proxy.Credentials = [Net.CredentialCache]::DefaultNetworkCredentials }; $w.DownloadFile('%~1', '%~2')"
exit /b 0

:check_sha256
set "FILE_HASH="
for /f "skip=1 delims=" %%H in ('certutil -hashfile "%~1" SHA256 2^>nul') do if not defined FILE_HASH set "FILE_HASH=%%H"
if not defined FILE_HASH exit /b 0
set "FILE_HASH=%FILE_HASH: =%"
if /i "%FILE_HASH%"=="%~2" exit /b 0
exit /b 1

:detect_proxy
if defined HTTPS_PROXY exit /b 0
set "SYS_PROXY="
for /f "usebackq delims=" %%P in (`powershell -NoProfile -NonInteractive -Command "try { $u = [Uri]'https://pypi.org/'; $p = [System.Net.WebRequest]::GetSystemWebProxy().GetProxy($u); if ($p -and $p.Authority -ne $u.Authority) { $p.AbsoluteUri } } catch { }" 2^>nul`) do set "SYS_PROXY=%%P"
if not defined SYS_PROXY exit /b 0
set "HTTPS_PROXY=%SYS_PROXY%"
set "HTTP_PROXY=%SYS_PROXY%"
echo   Windows 프록시 설정을 사용합니다: "%SYS_PROXY%"
exit /b 0

:warn_onedrive
echo  [주의] 이 폴더는 OneDrive 안에 있습니다:
echo         "%ROOT%"
echo         설치하면 약 3GB 가 OneDrive 에 올라갈 수 있습니다.
echo         C:\PhonemeDictation 처럼 OneDrive 밖의 폴더로 옮겨서 실행하는 것을 권장합니다.
echo.
set "NEED_CONFIRM=1"
exit /b 0

:warn_long_path
echo  [주의] 이 폴더의 경로가 깁니다 (80자 이상):
echo         "%ROOT%"
echo         설치 중 오류가 나면 C:\PhonemeDictation 처럼 짧은 경로로 옮긴 뒤 다시 실행하세요.
echo.
set "NEED_CONFIRM=1"
exit /b 0

:confirm
if defined PHONEME_NO_PAUSE exit /b 0
echo  그대로 설치하려면 아무 키나 누르세요. (취소하려면 이 창을 닫으세요)
pause >nul
echo.
exit /b 0

:sleep
ping -n %~1 127.0.0.1 >nul 2>&1
exit /b 0
