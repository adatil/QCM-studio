# Dépendances système

QCM Studio s'appuie sur plusieurs outils externes appelés via `subprocess`.
Commandes données pour Debian / Ubuntu.

| Outil | Paquet (apt) | Utilisé par | Obligatoire |
|---|---|---|---|
| `pdflatex` + extensions (amsmath, listings, csvsimple, multicol, tikz…) | `texlive-latex-extra texlive-lang-french texlive-pictures texlive-science` | `Makefile` (`make prepare`, `make catalogue`), corrigé, aperçus, rattrapage | Oui |
| `make` | `make` | Outillage de développement (`make lint`, `make test`, `make clean`) et cibles historiques en ligne de commande | Oui (dev) |
| `libzbar` (lecture des QR codes) | `libzbar0` | `pyzbar` dans `core/omr_engine.py` | Oui (correction) |
| `pdftoppm` | `poppler-utils` | Aperçus PNG des questions (`core/ai_service.py`) | Oui |
| `tesseract` + langue française | `tesseract-ocr tesseract-ocr-fra` | Reconnaissance des noms (`core/name_recognizer.py`) | Recommandé |
| `auto-multiple-choice` | `auto-multiple-choice` | Projets AMC (`core/amc_project.py`) | Optionnel |
| `xdg-open` | `xdg-utils` | Ouverture des PDF et dossiers | Recommandé |
| `claude` (Claude Code CLI) | via npm | IA (génération, réponses courtes, noms) | Optionnel |
| `agy` (Antigravity CLI) | – | IA de secours | Optionnel |
| `ollama` | https://ollama.com | IA locale (vision / OCR) | Optionnel |

Installation groupée :

```bash
sudo apt install make python3-venv \
  texlive-latex-extra texlive-lang-french texlive-pictures texlive-science \
  libzbar0 poppler-utils tesseract-ocr tesseract-ocr-fra xdg-utils
# Optionnel
sudo apt install auto-multiple-choice
```

Puis l'environnement Python :

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
./run.sh
```

## Délais maximaux des outils externes

Configurables par variable d'environnement (en secondes), par exemple `AMC_MAKE_TIMEOUT=600 ./run.sh` :

| Variable | Défaut | Portée |
|---|---|---|
| `AMC_MAKE_TIMEOUT` | 300 | `make prepare` / `make catalogue` |
| `AMC_PDFLATEX_TIMEOUT` | 180 | une passe pdflatex isolée (corrigé, assemblage de la loupe) |
| `AMC_PREVIEW_TIMEOUT` | 60 | aperçu d'une question / `pdftoppm` |
| `AMC_CLI_TIMEOUT` | 600 | `auto-multiple-choice prepare` |

## Tests

```bash
make test        # pytest s'il est installé, sinon unittest + tests au format pytest
make lint        # linter global de la banque
```

Pour pytest : `uv pip install --python .venv/bin/python pytest` (le venv est géré par uv, sans pip).

> Confidentialité : les moteurs IA en ligne (`claude`, `agy`) reçoivent des extraits
> de copies et la liste nominative de la classe. Le mode « Manuel » ou `ollama`
> reste entièrement local.
