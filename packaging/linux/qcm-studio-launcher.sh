#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# Lanceur de QCM Studio (utilisé par le menu du bureau et par ~/.local/bin/qcm-studio).
#
#   qcm-studio                 interface web locale (127.0.0.1 uniquement) ouverte dans le navigateur
#   qcm-studio --port 8765     idem sur un port fixe (défaut : port libre, ou $QCM_STUDIO_PORT)
#   qcm-studio --no-browser    démarre le serveur sans ouvrir le navigateur
#   qcm-studio --import <ancien_dossier> [--dry-run] [--merge]
#                              copie (sans rien supprimer) un ancien dépôt vers l'espace de travail
#
# Un verrou (${XDG_CACHE_HOME:-~/.cache}/qcm-studio/.qcm_studio.lock) empêche deux lancements
# simultanés, qui risqueraient d'écrire en même temps dans l'espace de travail.

set -euo pipefail

APP_NAME="qcm-studio"
APP_TITLE="QCM Studio"

# Racine de l'application : $QCM_STUDIO_APP, sinon <app>/packaging/linux/../..
# (readlink -f : le lanceur est appelé via le lien ~/.local/bin/qcm-studio)
SELF="$(readlink -f -- "${BASH_SOURCE[0]}")"
APP_DIR="${QCM_STUDIO_APP:-$(cd -- "$(dirname -- "$SELF")/../.." && pwd -P)}"
PYTHON="$APP_DIR/.venv/bin/python"
CACHE_DIR="${XDG_CACHE_HOME:-$HOME/.cache}/$APP_NAME"
LOCK_FILE="$CACHE_DIR/.qcm_studio.lock"
URL_FILE="$CACHE_DIR/session.url"

MODE="web"
PORT="${QCM_STUDIO_PORT:-0}"
OPEN_BROWSER=1

IMPORT_SRC=""
IMPORT_ARGS=()

usage() {
    sed -n '4,11p' "$SELF" | sed 's/^# \{0,1\}//'
}

while (($#)); do
    case "$1" in
        --import)
            [[ -n "${2:-}" ]] || { echo "--import attend un dossier" >&2; exit 2; }
            MODE="import"
            IMPORT_SRC="$2"
            shift
            ;;
        --import=*) MODE="import"; IMPORT_SRC="${1#--import=}" ;;
        --dry-run | --merge) IMPORT_ARGS+=("$1") ;;
        --tk)
            echo "L'interface Tkinter a été retirée : lancez simplement « qcm-studio » (interface web)." >&2
            exit 2
            ;;
        --web) MODE="web" ;;
        --port)
            [[ $# -ge 2 ]] || { echo "--port attend une valeur" >&2; exit 2; }
            PORT="$2"
            shift
            ;;
        --port=*) PORT="${1#--port=}" ;;
        --no-browser) OPEN_BROWSER=0 ;;
        -h | --help) usage; exit 0 ;;
        *) echo "Option inconnue : $1" >&2; usage >&2; exit 2 ;;
    esac
    shift
done

[[ "$PORT" =~ ^[0-9]+$ ]] && ((PORT <= 65535)) || { echo "Port invalide : $PORT" >&2; exit 2; }

notify() {
    # Message visible même lancé depuis le menu (sans terminal)
    echo "$APP_TITLE : $*" >&2
    if [[ ! -t 2 && -z "${QCM_STUDIO_NO_NOTIFY:-}" ]] && command -v notify-send >/dev/null 2>&1; then
        notify-send --app-name="$APP_TITLE" "$APP_TITLE" "$*" 2>/dev/null || true
    fi
}

if [[ ! -x "$PYTHON" ]]; then
    notify "environnement Python introuvable ($PYTHON). Relancez packaging/linux/install.sh."
    exit 1
fi

# --------------------------------------------------------------------------- migration

if [[ "$MODE" == "import" ]]; then
    [[ -n "$IMPORT_SRC" ]] || { echo "--import attend un dossier" >&2; exit 2; }
    # Chemin absolu avant le cd : l'argument est relatif au dossier courant de l'utilisateur.
    [[ "$IMPORT_SRC" == /* ]] || IMPORT_SRC="$PWD/$IMPORT_SRC"
    cd -- "$APP_DIR"
    exec "$PYTHON" -m core.migrate "$IMPORT_SRC" "${IMPORT_ARGS[@]}"
fi
if ((${#IMPORT_ARGS[@]})); then
    echo "${IMPORT_ARGS[0]} n'est valable qu'avec --import" >&2
    exit 2
fi

# --------------------------------------------------------------------------- verrou

mkdir -p "$CACHE_DIR"
chmod 0700 "$CACHE_DIR" 2>/dev/null || true

open_url() {
    local url="$1"
    # 9>&- : le navigateur lancé ne doit pas hériter du verrou.
    if command -v xdg-open >/dev/null 2>&1; then
        xdg-open "$url" >/dev/null 2>&1 9>&- &
    else
        echo "Ouvrez cette adresse dans votre navigateur : $url" >&2
    fi
}

reopen_existing() {
    if ((OPEN_BROWSER)) && [[ -r "$URL_FILE" ]]; then
        local existing_url
        existing_url="$(<"$URL_FILE")"
        if [[ "$existing_url" =~ ^http://127\.0\.0\.1:([0-9]+)/ ]]; then
            local p="${BASH_REMATCH[1]}"
            if (exec 3<>"/dev/tcp/127.0.0.1/$p") 2>/dev/null; then
                open_url "$existing_url"
                return 0
            fi
        fi
    fi
    return 1
}

if command -v flock >/dev/null 2>&1; then
    # Le descripteur 9 reste ouvert (donc le verrou tenu) tant que le serveur tourne.
    exec 9>"$LOCK_FILE"
    if ! flock -n 9; then
        if reopen_existing; then
            exit 0
        fi
        notify "déjà en cours d'exécution (verrou $LOCK_FILE)."
        exit 1
    fi
else
    # Repli : fichier PID (moins robuste mais suffisant sans util-linux)
    if [[ -f "$LOCK_FILE" ]]; then
        old_pid="$(<"$LOCK_FILE")"
        if [[ "$old_pid" =~ ^[0-9]+$ ]] && kill -0 "$old_pid" 2>/dev/null; then
            if reopen_existing; then
                exit 0
            fi
            notify "déjà en cours d'exécution (PID $old_pid)."
            exit 1
        fi
    fi
    echo "$$" >"$LOCK_FILE"
fi
trap 'rm -f -- "$URL_FILE"' EXIT

cd -- "$APP_DIR"

# --------------------------------------------------------------------------- interface web

# Le serveur (python -m web) écoute exclusivement sur 127.0.0.1 et affiche l'URL d'accès
# (avec son jeton de session) sur la sortie standard : on la lit pour l'ouvrir avec xdg-open.
"$PYTHON" -u -m web --no-browser --port "$PORT" | while IFS= read -r line; do
    printf '%s\n' "$line"
    if [[ "$line" =~ (http://127\.0\.0\.1:[0-9]+/[^[:space:]]*) ]]; then
        url="${BASH_REMATCH[1]}"
        (umask 077; printf '%s\n' "$url" >"$URL_FILE")
        if ((OPEN_BROWSER)); then
            port="${url#http://127.0.0.1:}"
            port="${port%%/*}"
            # Attend que le serveur accepte les connexions (15 s max) avant d'ouvrir le navigateur
            for _ in $(seq 1 150); do
                if (exec 3<>"/dev/tcp/127.0.0.1/$port") 2>/dev/null; then break; fi
                sleep 0.1
            done
            open_url "$url"
            OPEN_BROWSER=0
        fi
    fi
done
