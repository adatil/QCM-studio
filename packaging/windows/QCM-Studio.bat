@echo off
REM SPDX-License-Identifier: AGPL-3.0-or-later
REM Lanceur portable Windows pour QCM Studio (sans droits administrateur).
setlocal EnableExtensions

title QCM Studio
chcp 65001 >nul

set "ROOT=%~dp0"
if "%ROOT:~-1%"=="\" set "ROOT=%ROOT:~0,-1%"
set "APP_DIR=%ROOT%\app"
set "PY_EXE=%ROOT%\python\python.exe"
if not exist "%PY_EXE%" set "PY_EXE=%ROOT%\python\Scripts\python.exe"

if not exist "%PY_EXE%" (
    echo [ERREUR] Python embarque introuvable dans "%ROOT%\python".
    echo Verifiez que l'archive ZIP a bien ete decompressee en entier.
    pause
    exit /b 1
)

if not exist "%APP_DIR%\web\__main__.py" (
    echo [ERREUR] Dossier applicatif introuvable dans "%APP_DIR%".
    pause
    exit /b 1
)

REM Avertissement si lance depuis un lecteur reseau (ex. P:\ au lycee) ou un dossier OneDrive : tres lent pour Python/TinyTeX
set "DRIVE=%~d0"
if /I not "%DRIVE%"=="C:" (
    net use "%DRIVE%" >nul 2>&1
    if not errorlevel 1 (
        echo [CONSEIL] QCM Studio est sur un lecteur reseau ^(%DRIVE%^).
        echo Pour un demarrage 10x plus rapide, decompressez-le plutot dans :
        echo   %LOCALAPPDATA%\QCM-Studio
        echo.
    )
)
echo "%ROOT%" | findstr /I "OneDrive" >nul 2>&1
if not errorlevel 1 (
    echo [CONSEIL] QCM Studio est dans un dossier OneDrive ^(%ROOT%^).
    echo La synchronisation cloud de milliers de fichiers ralentit fortement TinyTeX et la base de donnees.
    echo Pour des performances optimales, deplacez le dossier dans :
    echo   %LOCALAPPDATA%\QCM-Studio
    echo.
)

REM Isolation totale vis-a-vis des installations Python/LaTeX existantes sur le PC
set "PYTHONNOUSERSITE=1"
set "PYTHONUTF8=1"
set "PYTHONPATH=%APP_DIR%"

echo ========================================================
echo   QCM Studio - Interface Web locale (127.0.0.1)
echo   Ne fermez pas cette fenetre tant que vous travaillez.
echo   (Fermer cette fenetre arrete QCM Studio proprement.)
echo ========================================================
echo.

cd /d "%APP_DIR%"
"%PY_EXE%" -u -m web %*
set "RC=%ERRORLEVEL%"

if not "%RC%"=="0" (
    echo.
    echo [ERREUR] QCM Studio s'est arrete avec le code %RC%.
    pause
)
exit /b %RC%
