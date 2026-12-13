#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# Installateur Linux de QCM Studio (Ubuntu >= 22.04, Debian >= 12), sans droits root.
#
#   ./packaging/linux/install.sh            installation complète (copie du code)
#   ./packaging/linux/install.sh --dev      pointe le lanceur vers ce dépôt (poste de développement)
#
# Ce qui est installé (tout dans $HOME, jamais en root) :
#   ${XDG_DATA_HOME:-~/.local/share}/qcm-studio/app/        code applicatif + .venv (uv, Python 3.14)
#   ${XDG_DATA_HOME:-~/.local/share}/applications/qcm-studio.desktop
#   ${XDG_DATA_HOME:-~/.local/share}/icons/hicolor/scalable/apps/qcm-studio.svg
#   ~/.local/bin/qcm-studio                                  lien vers le lanceur
#   ${QCM_STUDIO_HOME:-~/QCM-Studio}/{banque,evaluations,data,exports,scans,logs}
#   ${XDG_CONFIG_HOME:-~/.config}/qcm-studio/config.json   {"workspace": …} (0600, si absent)
#
# Les données personnelles du dépôt (data/, evaluations/, .env, config.json, scans/, logs/…)
# ne sont JAMAIS copiées.

set -euo pipefail

# --------------------------------------------------------------------------- constantes

APP_NAME="qcm-studio"
APP_TITLE="QCM Studio"
PYTHON_VERSION="3.14"

# uv épinglé : version + empreintes SHA-256 des archives officielles
# (https://github.com/astral-sh/uv/releases/download/<version>/<archive>.sha256).
# Surchargeables par QCM_UV_VERSION / QCM_UV_SHA256. Sans empreinte connue, l'installation
# automatique de uv est REFUSÉE (jamais d'exécution directe d'un script distant).
UV_VERSION="${QCM_UV_VERSION:-0.9.5}"
UV_SHA256_X86_64="${QCM_UV_SHA256_X86_64:-2cf10babba653310606f8b49876cfb679928669e7ddaa1fb41fb00ce73e64f66}"
UV_SHA256_AARCH64="${QCM_UV_SHA256_AARCH64:-9db0c2f6683099f86bfeea47f4134e915f382512278de95b2a0e625957594ff3}"

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
SRC_DIR="$(cd -- "$SCRIPT_DIR/../.." && pwd -P)"

DATA_HOME="${XDG_DATA_HOME:-$HOME/.local/share}"
CACHE_HOME="${XDG_CACHE_HOME:-$HOME/.cache}"
CONFIG_HOME="${XDG_CONFIG_HOME:-$HOME/.config}"
CONFIG_DIR="$CONFIG_HOME/$APP_NAME"
CONFIG_FILE="$CONFIG_DIR/config.json"
INSTALL_ROOT="$DATA_HOME/$APP_NAME"
APP_DIR="$INSTALL_ROOT/app"
PRIVATE_BIN="$INSTALL_ROOT/bin"
CACHE_DIR="$CACHE_HOME/$APP_NAME"
DESKTOP_DIR="$DATA_HOME/applications"
DESKTOP_FILE="$DESKTOP_DIR/$APP_NAME.desktop"
ICON_DIR="$DATA_HOME/icons/hicolor/scalable/apps"
ICON_FILE="$ICON_DIR/$APP_NAME.svg"
USER_BIN="$HOME/.local/bin"
WORKSPACE="${QCM_STUDIO_HOME:-$HOME/QCM-Studio}"
OS_RELEASE_FILE="${QCM_STUDIO_OS_RELEASE:-/etc/os-release}"

# Commande → paquet apt
declare -A APT_FOR_CMD=(
    [make]=make
    [xdg-open]=xdg-utils
    [python3]=python3
    [pdflatex]="texlive-latex-base"
    [pdftoppm]=poppler-utils
    [tesseract]="tesseract-ocr tesseract-ocr-fra"
    [kpsewhich]="texlive-base"
)
REQUIRED_CMDS=(make xdg-open python3 pdflatex pdftoppm tesseract kpsewhich)

# Fichier TeX → paquet apt (Debian / Ubuntu)
declare -A APT_FOR_TEX=(
    [tikz.sty]=texlive-pictures
    [tkz-tab.sty]=texlive-pictures
    [csvsimple.sty]=texlive-latex-extra
    [multicol.sty]=texlive-latex-base
    [listings.sty]=texlive-latex-recommended
    [french.ldf]=texlive-lang-french
    [amsmath.sty]=texlive-latex-base
    [amssymb.sty]=texlive-base
    [geometry.sty]=texlive-latex-recommended
    [enumitem.sty]=texlive-latex-extra
    [xcolor.sty]=texlive-latex-recommended
    [xstring.sty]=texlive-latex-extra
    [setspace.sty]=texlive-latex-recommended
    [etoolbox.sty]=texlive-latex-recommended
)
REQUIRED_TEX=(tikz.sty tkz-tab.sty csvsimple.sty multicol.sty listings.sty french.ldf
    amsmath.sty amssymb.sty geometry.sty enumitem.sty xcolor.sty xstring.sty setspace.sty
    etoolbox.sty)

# Exclusions de la copie du code (chemins relatifs à la racine du dépôt)
COPY_EXCLUDES_ROOT=(
    ./data ./evaluations ./scans ./logs ./projets ./scratch ./exports ./.venv ./.git
    ./.env ./config.json ./.claude ./.pytest_cache ./.ruff_cache ./.mypy_cache ./demo
    './students*.csv' ./current_students.csv ./src/current_students.csv ./layout.csv
    ./questions_imports.tex ./catalogue_insertions.tex ./manual_questions_filter.tex
    ./main.tex ./main.aux ./main.log ./main.out ./main.pdf ./main.amc
    ./catalogue.amc ./catalogue.aux ./catalogue.log ./catalogue.out ./catalogue.pdf './wget-log*'
)
COPY_EXCLUDES_ANY=(
    __pycache__ '*.pyc' '*.pdf' '*.pkl' '*.aux' '*.log' '*.out' '*.amc' '*.synctex.gz'
    '*.swp' '*.bak' '*~' .DS_Store .env 'students*.csv'
)

# --------------------------------------------------------------------------- options

MODE="copy"
SKIP_APT=0
SKIP_UV=0
ASSUME_YES=0
BANK_SOURCE=""     # --bank DIR : banque personnelle à copier (sinon banque de démonstration)
FULL_BANK_DEPRECATED=0

usage() {
    cat <<EOF
Installation de $APP_TITLE pour l'utilisateur courant (sans root).

Usage : $(basename "$0") [options]

  --dev        Ne copie pas le code : le lanceur pointe vers ce dépôt ($SRC_DIR)
  --bank DIR   Copie la banque personnelle DIR (ex. clone du dépôt Git privé de la banque)
               dans l'espace de travail si celui-ci n'a pas encore de banque
  --demo-only  Installe uniquement la banque de démonstration (29 questions, défaut)
  --full-bank  Obsolète : la banque complète n'est plus livrée avec le code (voir --bank)
  --skip-apt   Ne propose pas l'installation des paquets système (tests / CI)
  --skip-uv    Ne crée pas l'environnement Python (réutilise .venv s'il existe)
  -y, --yes    Répond « oui » aux confirmations (installation apt comprise)
  -h, --help   Affiche cette aide

Variables : QCM_STUDIO_HOME (espace de travail, défaut ~/QCM-Studio), XDG_DATA_HOME,
            XDG_CACHE_HOME, QCM_UV_VERSION / QCM_UV_SHA256_X86_64 / QCM_UV_SHA256_AARCH64.
EOF
}

while (($#)); do
    case "$1" in
        --dev) MODE="dev" ;;
        --bank)
            [[ $# -ge 2 && -n "$2" ]] || { echo "--bank attend un dossier" >&2; exit 2; }
            BANK_SOURCE="$2"; shift ;;
        --bank=*) BANK_SOURCE="${1#--bank=}" ;;
        --full-bank) FULL_BANK_DEPRECATED=1 ;;
        --demo-only) BANK_SOURCE="" ;;
        --skip-apt) SKIP_APT=1 ;;
        --skip-uv | --offline) SKIP_UV=1 ;;
        -y | --yes) ASSUME_YES=1 ;;
        -h | --help) usage; exit 0 ;;
        *) echo "Option inconnue : $1" >&2; usage >&2; exit 2 ;;
    esac
    shift
done

# --------------------------------------------------------------------------- affichage

if [[ -t 1 ]]; then
    C_OK=$'\e[32m' C_WARN=$'\e[33m' C_ERR=$'\e[31m' C_BOLD=$'\e[1m' C_RST=$'\e[0m'
else
    C_OK="" C_WARN="" C_ERR="" C_BOLD="" C_RST=""
fi
WARNINGS=()

step() { printf '\n%s==> %s%s\n' "$C_BOLD" "$*" "$C_RST"; }
ok() { printf '  %s✔%s %s\n' "$C_OK" "$C_RST" "$*"; }
warn() { printf '  %s⚠ %s%s\n' "$C_WARN" "$*" "$C_RST" >&2; WARNINGS+=("$*"); }
die() { printf '%s✘ %s%s\n' "$C_ERR" "$*" "$C_RST" >&2; exit 1; }

confirm() {
    # confirm "Question ?" → 0 si oui. Non interactif sans --yes : non.
    local answer
    if ((ASSUME_YES)); then return 0; fi
    if [[ ! -t 0 ]]; then return 1; fi
    read -r -p "  $1 [o/N] " answer || return 1
    [[ "$answer" =~ ^([oOyY]|oui|OUI|yes)$ ]]
}

# --------------------------------------------------------------------------- 0. garde-fous

if [[ "${EUID:-$(id -u)}" -eq 0 ]]; then
    die "N'exécutez pas ce script en root (ni avec sudo) : $APP_TITLE s'installe dans votre dossier personnel. Les paquets système vous seront proposés via sudo."
fi
[[ -n "${HOME:-}" && -d "$HOME" ]] || die "Variable HOME invalide."
[[ -f "$SRC_DIR/core/paths.py" ]] || die "Dépôt $APP_TITLE introuvable autour de $SCRIPT_DIR."

printf '%s%s — installation (%s)%s\n' "$C_BOLD" "$APP_TITLE" "$MODE" "$C_RST"

# --------------------------------------------------------------------------- 1. distribution

step "Distribution"
check_os() {
    local id="" version_id="" id_like="" major minor
    if [[ ! -r "$OS_RELEASE_FILE" ]]; then
        warn "$OS_RELEASE_FILE illisible : distribution non vérifiée."
        return 0
    fi
    # shellcheck disable=SC1090
    id="$(. "$OS_RELEASE_FILE" && printf '%s' "${ID:-}")"
    version_id="$(. "$OS_RELEASE_FILE" && printf '%s' "${VERSION_ID:-}")"
    id_like="$(. "$OS_RELEASE_FILE" && printf '%s' "${ID_LIKE:-}")"
    major="${version_id%%.*}"
    minor="${version_id#*.}"
    [[ "$minor" == "$version_id" ]] && minor=0
    [[ "$major" =~ ^[0-9]+$ ]] || major=0
    [[ "$minor" =~ ^[0-9]+$ ]] || minor=0
    case "$id" in
        ubuntu)
            if ((major > 22 || (major == 22 && minor >= 4))); then
                ok "Ubuntu $version_id"
            else
                warn "Ubuntu $version_id non testée (>= 22.04 recommandée) : installation poursuivie."
            fi
            ;;
        debian)
            if ((major >= 12)); then
                ok "Debian $version_id"
            else
                warn "Debian $version_id non testée (>= 12 recommandée) : installation poursuivie."
            fi
            ;;
        *)
            if [[ " $id_like " == *" debian "* || " $id_like " == *" ubuntu "* ]]; then
                warn "Dérivée Debian/Ubuntu ($id $version_id) non testée officiellement : installation poursuivie."
            else
                warn "Distribution ${id:-inconnue} $version_id non prise en charge (Ubuntu >= 22.04 / Debian >= 12) : installation poursuivie."
            fi
            ;;
    esac
}
check_os

# --------------------------------------------------------------------------- 2. paquets système

has_libzbar() {
    if command -v ldconfig >/dev/null 2>&1 && ldconfig -p 2>/dev/null | grep 'libzbar\.so\.0' >/dev/null; then
        return 0
    fi
    compgen -G '/usr/lib/*/libzbar.so.0*' >/dev/null || compgen -G '/usr/lib/libzbar.so.0*' >/dev/null
}

step "Dépendances système"
declare -A MISSING_APT=()
for cmd in "${REQUIRED_CMDS[@]}"; do
    if command -v "$cmd" >/dev/null 2>&1; then
        ok "$cmd"
    else
        warn "commande manquante : $cmd"
        for pkg in ${APT_FOR_CMD[$cmd]}; do MISSING_APT[$pkg]=1; done
    fi
done
if has_libzbar; then
    ok "libzbar0"
else
    warn "bibliothèque manquante : libzbar0 (lecture des QR codes)"
    MISSING_APT[libzbar0]=1
fi
if command -v tesseract >/dev/null 2>&1; then
    if tesseract --list-langs 2>/dev/null | grep -qx 'fra'; then
        ok "tesseract-ocr-fra"
    else
        warn "modèle OCR français manquant : tesseract-ocr-fra"
        MISSING_APT[tesseract-ocr-fra]=1
    fi
fi
if ((SKIP_UV == 0)) && ! command -v uv >/dev/null 2>&1 && [[ ! -x "$PRIVATE_BIN/uv" ]]; then
    if ! command -v curl >/dev/null 2>&1 && ! command -v wget >/dev/null 2>&1; then
        warn "ni curl ni wget : nécessaire pour télécharger uv"
        MISSING_APT[curl]=1
    fi
fi

step "Paquets LaTeX (kpsewhich)"
MISSING_TEX=()
if command -v kpsewhich >/dev/null 2>&1; then
    for tex in "${REQUIRED_TEX[@]}"; do
        if [[ -n "$(kpsewhich "$tex" 2>/dev/null)" ]]; then
            ok "$tex"
        else
            MISSING_TEX+=("$tex")
            MISSING_APT[${APT_FOR_TEX[$tex]}]=1
        fi
    done
else
    MISSING_TEX=("${REQUIRED_TEX[@]}")
    for tex in "${REQUIRED_TEX[@]}"; do MISSING_APT[${APT_FOR_TEX[$tex]}]=1; done
fi
if ((${#MISSING_TEX[@]})); then
    warn "fichiers LaTeX manquants : ${MISSING_TEX[*]}"
fi

if ((${#MISSING_APT[@]})); then
    mapfile -t APT_PKGS < <(printf '%s\n' "${!MISSING_APT[@]}" | sort)
    APT_CMD=(sudo apt install -y "${APT_PKGS[@]}")
    printf '\n  Paquets système manquants. Commande exacte proposée :\n\n      %s\n\n' "${APT_CMD[*]}"
    if ((SKIP_APT)); then
        warn "installation apt ignorée (--skip-apt) : lancez la commande ci-dessus vous-même."
    elif ! command -v apt >/dev/null 2>&1; then
        warn "apt introuvable : installez l'équivalent avec le gestionnaire de paquets de votre distribution."
    elif confirm "Exécuter cette commande maintenant (mot de passe sudo demandé) ?"; then
        sudo apt update || warn "« apt update » a échoué : tentative d'installation quand même."
        if "${APT_CMD[@]}"; then
            WARNINGS=()
            ok "paquets système et LaTeX installés"
        else
            warn "l'installation apt a échoué : relancez la commande ci-dessus."
        fi
    else
        warn "paquets système non installés : lancez la commande ci-dessus puis relancez l'installation."
    fi
else
    ok "toutes les dépendances système sont présentes"
fi

# --------------------------------------------------------------------------- 3. code applicatif

step "Code applicatif"
mkdir -p "$INSTALL_ROOT" "$CACHE_DIR"
chmod 0700 "$CACHE_DIR"

if [[ "$MODE" == "dev" ]]; then
    if [[ -e "$APP_DIR" && ! -L "$APP_DIR" ]]; then
        die "$APP_DIR existe déjà (installation copiée) : lancez uninstall.sh avant de passer en --dev."
    fi
    ln -sfn "$SRC_DIR" "$APP_DIR"
    ok "mode développement : $APP_DIR → $SRC_DIR"
else
    if [[ -L "$APP_DIR" ]]; then
        rm -f "$APP_DIR" # ancienne installation --dev (lien seulement, le dépôt n'est pas touché)
    fi
    mkdir -p "$APP_DIR"
    # Réinstallation : on vide l'ancien code mais on conserve le .venv (réutilisé par uv).
    find "$APP_DIR" -mindepth 1 -maxdepth 1 ! -name .venv -exec rm -rf -- {} +
    tar_args=(--anchored)
    for pattern in "${COPY_EXCLUDES_ROOT[@]}"; do tar_args+=("--exclude=$pattern"); done
    tar_args+=(--no-anchored)
    for pattern in "${COPY_EXCLUDES_ANY[@]}"; do tar_args+=("--exclude=$pattern"); done
    tar -C "$SRC_DIR" "${tar_args[@]}" -cf - . | tar -C "$APP_DIR" -xf -
    ok "code copié dans $APP_DIR (sans données personnelles)"
fi

LAUNCHER="$APP_DIR/packaging/linux/qcm-studio-launcher.sh"
[[ -f "$LAUNCHER" ]] || die "lanceur introuvable : $LAUNCHER"
[[ -x "$LAUNCHER" ]] || chmod +x "$LAUNCHER" 2>/dev/null || true

# --------------------------------------------------------------------------- 4. uv + Python

install_uv() {
    local arch triple expected url archive tmp
    arch="$(uname -m)"
    case "$arch" in
        x86_64 | amd64) triple="x86_64-unknown-linux-gnu"; expected="$UV_SHA256_X86_64" ;;
        aarch64 | arm64) triple="aarch64-unknown-linux-gnu"; expected="$UV_SHA256_AARCH64" ;;
        *) die "architecture $arch non prise en charge pour l'installation automatique de uv." ;;
    esac
    archive="uv-$triple.tar.gz"
    url="https://github.com/astral-sh/uv/releases/download/$UV_VERSION/$archive"
    if [[ ! "$expected" =~ ^[0-9a-f]{64}$ ]]; then
        die "empreinte SHA-256 de uv $UV_VERSION ($triple) non épinglée : installation automatique refusée.
    Installez uv vous-même (https://docs.astral.sh/uv/) ou fournissez l'empreinte officielle :
      QCM_UV_SHA256_${arch^^}=<sha256 de $url> $0"
    fi
    tmp="$(mktemp -d)"
    echo "  Téléchargement de uv $UV_VERSION ($triple)…"
    if command -v curl >/dev/null 2>&1; then
        curl --proto '=https' --tlsv1.2 -fsSL -o "$tmp/$archive" "$url"
    else
        wget --https-only -q -O "$tmp/$archive" "$url"
    fi
    printf '%s  %s\n' "$expected" "$tmp/$archive" | sha256sum -c --status \
        || { rm -rf -- "$tmp"; die "empreinte SHA-256 de $archive invalide : archive rejetée."; }
    ok "empreinte SHA-256 vérifiée"
    tar -C "$tmp" -xzf "$tmp/$archive"
    mkdir -p "$PRIVATE_BIN"
    install -m 0755 "$tmp/uv-$triple/uv" "$PRIVATE_BIN/uv"
    [[ -f "$tmp/uv-$triple/uvx" ]] && install -m 0755 "$tmp/uv-$triple/uvx" "$PRIVATE_BIN/uvx"
    rm -rf -- "$tmp"
    ok "uv $UV_VERSION installé dans $PRIVATE_BIN"
}

VENV_PY="$APP_DIR/.venv/bin/python"
step "Environnement Python ($PYTHON_VERSION via uv)"
if ((SKIP_UV)); then
    if [[ -x "$VENV_PY" ]]; then
        ok "environnement existant réutilisé (--skip-uv)"
    else
        warn "environnement Python non créé (--skip-uv) : relancez sans --skip-uv."
    fi
else
    if command -v uv >/dev/null 2>&1; then
        UV="$(command -v uv)"
    elif [[ -x "$PRIVATE_BIN/uv" ]]; then
        UV="$PRIVATE_BIN/uv"
    else
        install_uv
        UV="$PRIVATE_BIN/uv"
    fi
    ok "uv : $("$UV" --version)"
    # Interpréteurs et cache uv propres à QCM Studio (supprimés par uninstall.sh)
    export UV_PYTHON_INSTALL_DIR="$INSTALL_ROOT/python"
    export UV_CACHE_DIR="$CACHE_DIR/uv"
    if [[ "$MODE" == "dev" && -x "$VENV_PY" ]]; then
        ok "mode développement : .venv du dépôt réutilisé"
    else
        "$UV" python install "$PYTHON_VERSION"
        if [[ ! -x "$VENV_PY" ]]; then
            "$UV" venv --python "$PYTHON_VERSION" "$APP_DIR/.venv"
        fi
    fi
    "$UV" pip install --python "$VENV_PY" -r "$APP_DIR/requirements.txt"
    ok "dépendances Python installées"
fi

# --------------------------------------------------------------------------- 5. espace de travail

json_escape() {
    # Échappement d'une chaîne JSON (barre oblique inverse et guillemet ; contrôles refusés)
    local s="$1"
    s="${s//\\/\\\\}"
    s="${s//\"/\\\"}"
    printf '%s' "$s"
}

write_user_config() {
    # ${XDG_CONFIG_HOME:-~/.config}/qcm-studio/config.json = {"workspace": "<WORKSPACE>"}
    # Créé en 0600 (dossier 0700) UNIQUEMENT s'il n'existe pas : jamais d'écrasement.
    local ws_abs
    if [[ -e "$CONFIG_FILE" || -L "$CONFIG_FILE" ]]; then
        ok "configuration existante conservée : $CONFIG_FILE"
        return 0
    fi
    ws_abs="$(cd -- "$WORKSPACE" && pwd -P)"
    if [[ "$ws_abs" == *[[:cntrl:]]* ]]; then
        warn "chemin de l'espace de travail inhabituel (caractères de contrôle) : $CONFIG_FILE non créé."
        return 0
    fi
    mkdir -p "$CONFIG_DIR"
    chmod 0700 "$CONFIG_DIR"
    # noclobber (set -C) : la création échoue si le fichier est apparu entre-temps.
    if (set -C; umask 077; printf '{\n  "workspace": "%s"\n}\n' "$(json_escape "$ws_abs")" >"$CONFIG_FILE") 2>/dev/null; then
        chmod 0600 "$CONFIG_FILE"
        ok "configuration créée : $CONFIG_FILE (espace de travail $ws_abs)"
    else
        warn "impossible de créer $CONFIG_FILE (déjà présent ?) : fichier laissé intact."
    fi
}

step "Espace de travail ($WORKSPACE)"
if [[ "$MODE" == "dev" && -z "${QCM_STUDIO_HOME:-}" && -d "$SRC_DIR/data" ]]; then
    ok "mode développement historique : l'espace de travail reste le dépôt ($SRC_DIR)"
    warn "mode historique : la banque utilisée sera demo/banque ; configurer un espace de travail (QCM_STUDIO_HOME ou clé « workspace ») pour la banque réelle"
else
    for sub in banque evaluations data exports scans logs; do
        mkdir -p "$WORKSPACE/$sub"
    done
    # Données d'élèves et copies scannées : accès réservé au propriétaire
    chmod 0700 "$WORKSPACE/data" "$WORKSPACE/scans" "$WORKSPACE/evaluations" "$WORKSPACE/logs"
    ok "dossiers créés (data/, scans/, evaluations/, logs/ en 0700)"
    if ((FULL_BANK_DEPRECATED)); then
        warn "--full-bank est obsolète : la banque complète n'est plus livrée avec le code (utiliser --bank DIR)"
    fi
    # Une seule source de vérité : la banque vit dans l'espace de travail ($WORKSPACE/banque),
    # jamais dans le dépôt applicatif (qui ne contient que demo/banque).
    if [[ -n "$(ls -A "$WORKSPACE/banque")" ]]; then
        ok "banque existante conservée"
    elif [[ -n "$BANK_SOURCE" ]]; then
        if [[ ! -d "$BANK_SOURCE" ]]; then
            die "banque introuvable : $BANK_SOURCE"
        fi
        cp -a "$BANK_SOURCE/." "$WORKSPACE/banque/"
        ok "banque personnelle copiée depuis $BANK_SOURCE dans $WORKSPACE/banque"
    elif [[ -d "$SRC_DIR/demo/banque" ]]; then
        cp -a "$SRC_DIR/demo/banque/." "$WORKSPACE/banque/"
        ok "banque de démonstration copiée dans $WORKSPACE/banque"
    else
        ok "pas de banque de questions dans ce dépôt"
    fi
    if [[ -d "$SRC_DIR/demo/data" ]]; then
        if [[ -z "$(ls -A "$WORKSPACE/data")" ]]; then
            cp -a "$SRC_DIR/demo/data/." "$WORKSPACE/data/"
            chmod 0700 "$WORKSPACE/data"
            chmod 0600 "$WORKSPACE/data/"* 2>/dev/null || true
            ok "classe de démonstration copiée dans $WORKSPACE/data"
        else
            ok "données de classes existantes conservées"
        fi
    fi
    write_user_config
fi

# --------------------------------------------------------------------------- 6. intégration bureau

step "Lanceur de bureau"
desktop_quote() {
    # Échappement d'un argument de la clé Exec (spécification Desktop Entry)
    local s="$1"
    s="${s//\\/\\\\}"
    s="${s//\"/\\\"}"
    s="${s//\`/\\\`}"
    s="${s//\$/\\\$}"
    printf '"%s"' "$s"
}
EXEC="$(desktop_quote "$LAUNCHER")"
if [[ -n "${QCM_STUDIO_HOME:-}" ]]; then
    EXEC="env $(desktop_quote "QCM_STUDIO_HOME=$QCM_STUDIO_HOME") $EXEC"
fi
# Échappement supplémentaire du format « string » des fichiers .desktop
EXEC="${EXEC//\\/\\\\}"

mkdir -p "$DESKTOP_DIR" "$ICON_DIR" "$USER_BIN"
template="$(<"$SCRIPT_DIR/qcm-studio.desktop.in")"
template="${template//@EXEC@/"$EXEC"}"
template="${template//@ICON@/"$APP_NAME"}"
printf '%s\n' "$template" >"$DESKTOP_FILE"
chmod 0644 "$DESKTOP_FILE"
install -m 0644 "$SCRIPT_DIR/qcm-studio.svg" "$ICON_FILE"
ok "$DESKTOP_FILE"
ok "$ICON_FILE"

if [[ -e "$USER_BIN/$APP_NAME" && ! -L "$USER_BIN/$APP_NAME" ]]; then
    warn "$USER_BIN/$APP_NAME existe déjà (fichier ordinaire) : lien non créé."
else
    ln -sfn "$LAUNCHER" "$USER_BIN/$APP_NAME"
    ok "commande : $USER_BIN/$APP_NAME"
fi

if command -v update-desktop-database >/dev/null 2>&1; then
    update-desktop-database "$DESKTOP_DIR" >/dev/null 2>&1 || true
fi
if command -v gtk-update-icon-cache >/dev/null 2>&1 && [[ -f "$DATA_HOME/icons/hicolor/index.theme" ]]; then
    gtk-update-icon-cache -q -t "$DATA_HOME/icons/hicolor" >/dev/null 2>&1 || true
fi

# --------------------------------------------------------------------------- 7. vérifications

step "Vérifications"
if [[ -x "$VENV_PY" ]]; then
    if (cd "$APP_DIR" && "$VENV_PY" -B -c "import fastapi, uvicorn, jinja2, httpx, numpy, sympy; import core.paths, web.app") 2>/dev/null; then
        ok "modules Python et application importables"
    else
        warn "import de l'application impossible : voir « cd $APP_DIR && .venv/bin/python -c 'import web.app' »"
    fi
    if (cd "$APP_DIR" && "$VENV_PY" -B -c "import pyzbar.pyzbar") 2>/dev/null; then
        ok "pyzbar / libzbar0"
    else
        warn "pyzbar inutilisable (libzbar0 manquante ?) : la correction des copies ne fonctionnera pas."
    fi
    workspace_seen="$(cd "$APP_DIR" && "$VENV_PY" -B -c "from core.paths import resolve_paths; print(resolve_paths().workspace)" 2>/dev/null || true)"
    [[ -n "$workspace_seen" ]] && ok "espace de travail vu par l'application : $workspace_seen"
else
    warn "pas d'environnement Python : vérifications des imports ignorées."
fi
bash -n "$LAUNCHER" && ok "lanceur syntaxiquement valide"

# --------------------------------------------------------------------------- résumé

printf '\n%s==== Résumé ====%s\n' "$C_BOLD" "$C_RST"
printf '  Application     : %s\n' "$APP_DIR"
printf '  Espace de travail : %s\n' "$WORKSPACE"
printf '  Configuration   : %s (réglages : Paramètres ; migration : qcm-studio --import <ancien_dossier>)\n' "$CONFIG_FILE"
printf '  Lanceur         : %s  (menu « %s »)\n' "$USER_BIN/$APP_NAME" "$APP_TITLE"
printf '  Interface web   : qcm-studio   (sans navigateur : qcm-studio --no-browser)\n'
printf '  Désinstallation : %s/packaging/linux/uninstall.sh (vos données sont conservées)\n' "$APP_DIR"
printf '  IA              : aucune clé configurée par défaut (mode sans IA) ; voir Paramètres (avertissement RGPD).\n'
case ":$PATH:" in
    *":$USER_BIN:"*) ;;
    *) printf '\n  Note : %s n'\''est pas encore dans le PATH (reconnectez-vous ou utilisez le menu).\n' "$USER_BIN" ;;
esac
if ((${#WARNINGS[@]})); then
    printf '\n%s%d avertissement(s) :%s\n' "$C_WARN" "${#WARNINGS[@]}" "$C_RST"
    printf '  - %s\n' "${WARNINGS[@]}"
    printf '\n%sInstallation terminée avec des avertissements.%s\n' "$C_WARN" "$C_RST"
else
    printf '\n%sInstallation terminée.%s\n' "$C_OK" "$C_RST"
fi
