@echo off
rem ======================================================================
rem  Assistant vocal Symp's - lancement en double-clic (Windows)
rem  1. verifie Python 3.11+   2. prepare .venv et les dependances (1re fois)
rem  3. cree .env et ouvre le Bloc-notes pour coller la cle OpenAI
rem  4. lance le serveur et ouvre http://localhost:8080
rem  La cle reste dans .env : ce script ne l'affiche jamais.
rem ======================================================================
setlocal EnableExtensions
cd /d "%~dp0"
title Assistant vocal Symp's
set "VPY=.venv\Scripts\python.exe"

if exist "%VPY%" goto venv_ok

echo.
echo [1/3] Recherche de Python 3.11 ou plus recent...
set "PY="
py -3 -c "import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)" >nul 2>&1 && set "PY=py -3"
if not defined PY python -c "import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)" >nul 2>&1 && set "PY=python"
if not defined PY (
  echo.
  echo  Python 3.11 ou plus recent est introuvable.
  echo  Installez-le depuis https://www.python.org/downloads/
  echo  en cochant "Add python.exe to PATH", puis relancez Lancer.bat.
  start "" "https://www.python.org/downloads/"
  goto fin_erreur
)

echo [2/3] Creation de l'environnement Python (.venv)...
%PY% -m venv .venv
if errorlevel 1 goto erreur_venv

:venv_ok
"%VPY%" -c "import aiohttp, openpyxl" >nul 2>&1
if not errorlevel 1 goto deps_ok
echo [3/3] Installation des dependances (une seule fois, environ 1 minute)...
"%VPY%" -m pip install --disable-pip-version-check -q -r requirements.txt
if errorlevel 1 goto erreur_pip

:deps_ok
if exist ".env" goto env_existe
copy /y "config.exemple" ".env" >nul
echo.
echo  Le fichier .env vient d'etre cree et s'ouvre dans le Bloc-notes.
echo  Collez votre cle apres OPENAI_API_KEY=  puis Fichier ^> Enregistrer et fermez le Bloc-notes.
start "" /wait notepad ".env"

:env_existe
findstr /r /c:"^ *OPENAI_API_KEY *= *[a-zA-Z0-9]" ".env" >nul
if not errorlevel 1 goto cle_ok
echo.
echo  La cle OpenAI est vide dans .env. Le Bloc-notes s'ouvre :
echo  collez la cle apres OPENAI_API_KEY=  puis enregistrez et fermez.
start "" /wait notepad ".env"
findstr /r /c:"^ *OPENAI_API_KEY *= *[a-zA-Z0-9]" ".env" >nul
if not errorlevel 1 goto cle_ok
echo.
echo  Toujours pas de cle : la page s'ouvrira quand meme, mais le bouton
echo  "Tester au micro" affichera "cle absente".

:cle_ok
echo.
echo  Demarrage du serveur. La page s'ouvre dans le navigateur.
echo  Laissez cette fenetre ouverte pendant les essais ; fermez-la pour tout arreter.
echo.
"%VPY%" serveur.py --ouvrir
echo.
echo  Le serveur s'est arrete.
goto fin_erreur

:erreur_venv
echo.
echo  Impossible de creer .venv. Verifiez l'installation de Python, puis relancez.
goto fin_erreur

:erreur_pip
echo.
echo  L'installation des dependances a echoue (connexion Internet ?).
echo  Relancez Lancer.bat ; si cela persiste, supprimez le dossier .venv et relancez.
goto fin_erreur

:fin_erreur
echo.
pause
endlocal
