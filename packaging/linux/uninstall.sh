#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# Désinstallation de QCM Studio pour l'utilisateur courant.
#
# Supprime :
#   ${XDG_DATA_HOME:-~/.local/share}/qcm-studio/            (code, .venv, Python et uv privés)
#   ${XDG_DATA_HOME:-~/.local/share}/applications/qcm-studio.desktop
#   ${XDG_DATA_HOME:-~/.local/share}/icons/hicolor/scalable/apps/qcm-studio.svg
#   ~/.local/bin/qcm-studio                                   (s'il s'agit du lien posé par install.sh)
#   ${XDG_CACHE_HOME:-~/.cache}/qcm-studio/
#
# Ne supprime JAMAIS l'espace de travail (${QCM_STUDIO_HOME:-~/QCM-Studio}) : banque de questions,
# listes d'élèves, évaluations, scans. Une installation --dev ne retire que le lien vers le dépôt.

set -euo pipefail

APP_NAME="qcm-studio"
APP_TITLE="QCM Studio"
ASSUME_YES=0

while (($#)); do
    case "$1" in
        -y | --yes) ASSUME_YES=1 ;;
        -h | --help)
            sed -n '4,15p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'
            echo "Option : -y / --yes (pas de confirmation)"
            exit 0
            ;;
        *) echo "Option inconnue : $1" >&2; exit 2 ;;
    esac
    shift
done

if [[ "${EUID:-$(id -u)}" -eq 0 ]]; then
    echo "N'exécutez pas ce script en root : $APP_TITLE est installé dans votre dossier personnel." >&2
    exit 1
fi
[[ -n "${HOME:-}" && -d "$HOME" ]] || { echo "Variable HOME invalide." >&2; exit 1; }

DATA_HOME="${XDG_DATA_HOME:-$HOME/.local/share}"
CACHE_HOME="${XDG_CACHE_HOME:-$HOME/.cache}"
INSTALL_ROOT="$DATA_HOME/$APP_NAME"
CACHE_DIR="$CACHE_HOME/$APP_NAME"
DESKTOP_FILE="$DATA_HOME/applications/$APP_NAME.desktop"
ICON_FILE="$DATA_HOME/icons/hicolor/scalable/apps/$APP_NAME.svg"
USER_LINK="$HOME/.local/bin/$APP_NAME"
WORKSPACE="${QCM_STUDIO_HOME:-$HOME/QCM-Studio}"
CONFIG_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/$APP_NAME"

canon() {
    # Chemin absolu normalisé (sans exiger l'existence du chemin)
    realpath -m -- "$1"
}

WS_CANON="$(canon "$WORKSPACE")"
DEFAULT_WS_CANON="$(canon "$HOME/QCM-Studio")"
HOME_CANON="$(canon "$HOME")"

is_protected() {
    # Vrai si supprimer $1 toucherait l'espace de travail, le HOME ou la racine.
    local target ws
    target="$(canon "$1")"
    [[ "$target" == "/" || "$target" == "$HOME_CANON" ]] && return 0
    for ws in "$WS_CANON" "$DEFAULT_WS_CANON"; do
        [[ "$target" == "$ws" || "$ws" == "$target"/* || "$target" == "$ws"/* ]] && return 0
    done
    return 1
}

remove_path() {
    local path="$1"
    if [[ ! -e "$path" && ! -L "$path" ]]; then
        return 0
    fi
    if is_protected "$path"; then
        echo "  ⚠ $path ignoré : il contient (ou se trouve dans) l'espace de travail." >&2
        return 0
    fi
    # rm -rf ne suit pas les liens symboliques : une installation --dev (app → dépôt) ne
    # supprime que le lien, jamais le dépôt.
    rm -rf -- "$path"
    echo "  ✔ supprimé : $path"
}

echo "$APP_TITLE — désinstallation"
echo "  Seront supprimés : $INSTALL_ROOT, $CACHE_DIR, le lanceur .desktop et l'icône."
echo "  Conservé : votre espace de travail $WORKSPACE"
if ((ASSUME_YES == 0)) && [[ -t 0 ]]; then
    read -r -p "  Continuer ? [o/N] " answer || answer=""
    [[ "$answer" =~ ^([oOyY]|oui|OUI|yes)$ ]] || { echo "Désinstallation annulée."; exit 0; }
fi

remove_path "$INSTALL_ROOT"
remove_path "$CACHE_DIR"
remove_path "$DESKTOP_FILE"
remove_path "$ICON_FILE"

# Lien ~/.local/bin/qcm-studio : uniquement s'il pointe vers un lanceur QCM Studio
if [[ -L "$USER_LINK" ]]; then
    case "$(readlink -- "$USER_LINK")" in
        */qcm-studio-launcher.sh) rm -f -- "$USER_LINK"; echo "  ✔ supprimé : $USER_LINK" ;;
        *) echo "  ⚠ $USER_LINK conservé (ne pointe pas vers le lanceur QCM Studio)." >&2 ;;
    esac
fi

if command -v update-desktop-database >/dev/null 2>&1 && [[ -d "$DATA_HOME/applications" ]]; then
    update-desktop-database "$DATA_HOME/applications" >/dev/null 2>&1 || true
fi

cat <<EOF

$APP_TITLE a été désinstallé.

  ➜ Vos données sont CONSERVÉES dans : $WORKSPACE
    (banque de questions, listes d'élèves, évaluations, scans, exports).
    Supprimez ce dossier vous-même uniquement si vous n'en avez plus besoin
    (pensez au RGPD : il contient des données d'élèves).
  ➜ Préférences conservées : $CONFIG_DIR
    (les clés d'API éventuelles restent dans le trousseau système ou secrets.env).
EOF
