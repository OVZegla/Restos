#!/bin/bash
# Assistant vocal Symp's - lancement en double-clic (macOS ; marche aussi sous Linux : ./lancer.command)
# 1. vérifie Python 3.11+  2. prépare .venv et les dépendances  3. crée .env pour la clé  4. lance le serveur.
# La clé reste dans .env : ce script ne l'affiche jamais.
cd "$(dirname "$0")" || exit 1
VPY=".venv/bin/python"
pause() { echo; read -r -p "Appuyez sur Entrée pour fermer…" _; }

if [ ! -x "$VPY" ]; then
  PY=""
  for c in python3.13 python3.12 python3.11 python3; do
    if command -v "$c" >/dev/null 2>&1 && "$c" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)' 2>/dev/null; then
      PY="$c"; break
    fi
  done
  if [ -z "$PY" ]; then
    echo "Python 3.11 ou plus récent est introuvable : installez-le depuis https://www.python.org/downloads/"
    command -v open >/dev/null && open "https://www.python.org/downloads/"
    pause; exit 1
  fi
  echo "[1/2] Création de l'environnement Python (.venv)…"
  "$PY" -m venv .venv || { echo "Impossible de créer .venv."; pause; exit 1; }
fi

if ! "$VPY" -c "import aiohttp, openpyxl" 2>/dev/null; then
  echo "[2/2] Installation des dépendances (une seule fois, environ 1 minute)…"
  "$VPY" -m pip install --disable-pip-version-check -q -r requirements.txt \
    || { echo "L'installation a échoué (connexion Internet ?). Relancez ; sinon supprimez .venv."; pause; exit 1; }
fi

cle_ok() { grep -Eq '^ *OPENAI_API_KEY *= *[^ ]' .env 2>/dev/null; }
if [ ! -f .env ]; then cp config.exemple .env; fi
if ! cle_ok; then
  echo
  echo "Collez votre clé OpenAI après OPENAI_API_KEY= dans le fichier .env qui s'ouvre, puis enregistrez."
  if command -v open >/dev/null; then open -e .env; else echo "(fichier : $(pwd)/.env)"; fi
  read -r -p "Appuyez sur Entrée une fois le fichier enregistré…" _
  cle_ok || echo "Toujours pas de clé : la page s'ouvrira, mais « Tester au micro » affichera « clé absente »."
fi

echo
echo "Démarrage du serveur ; la page s'ouvre dans le navigateur. Fermez cette fenêtre (ou Ctrl+C) pour arrêter."
"$VPY" serveur.py --ouvrir
pause
