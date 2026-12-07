# QCM Studio *(compatible syntaxe AMC)*

Application locale (Python / interface web FastAPI sur `127.0.0.1` + LaTeX) pour créer, imprimer, scanner, corriger et suivre des évaluations **QCM** et **réponses courtes**, avec export vers **Pronote** et **Éléa**.

## Fonctionnalités principales

- **Préparation de sujets LaTeX** : tirage aléatoire ou sélection manuelle, questions statiques et générateurs dynamiques, formats **QCM** et **réponses courtes**, mise en page A4 / A5, sujets A/B et copies nominatives ou anonymes.
- **Correction OMR & réponses courtes** : détection automatique des mires et QR codes, levée de doutes QCM, mosaïque de validation pour les réponses courtes, association des noms manuscrits (local par défaut).
- **Suivi longitudinal des élèves** : historique des notes par classe et par matière, tendances, courbes d'évolution, suivi des compétences et fiches de remédiation.
- **Confidentialité / RGPD** : fonctionnement 100 % local par défaut (Tesseract / Ollama) ; indicateur permanent et confirmation explicite avant tout envoi vers un moteur IA en ligne.
- **Exports** : CSV Pronote, CSV + ZIP Éléa, copies annotées PDF, statistiques de classe.

## Prérequis système

Système Linux (Debian / Ubuntu) avec :

- `pdflatex` et paquets LaTeX (`texlive-latex-extra`, `texlive-lang-french`, `texlive-pictures`, `texlive-science`)
- `make` (outillage de développement), `libzbar0`, `poppler-utils` (`pdftoppm`)
- Recommandés : `tesseract-ocr`, `tesseract-ocr-fra`, `xdg-utils`
- Optionnels : `ollama` (OCR/IA locale), `auto-multiple-choice`, CLI `claude` ou `agy`

Voir le détail complet et la commande `apt` dans [`REQUIREMENTS_SYSTEM.md`](REQUIREMENTS_SYSTEM.md).

## Installation

Avec [`uv`](https://docs.astral.sh/uv/) (recommandé) :

```bash
uv venv .venv
uv pip install --python .venv/bin/python -r requirements.txt
# Optionnel (développement : pytest + ruff) :
uv pip install --python .venv/bin/python -r requirements-dev.txt
```

Alternative avec `venv` + `pip` standard :

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
```

> **Attention OpenCV** : conserver uniquement `opencv-python` (ne pas installer `opencv-python-headless` en parallèle).

## Configuration (`config.json`)

Copiez le modèle fourni puis adaptez les chemins et modèles IA locaux/optionnels :

```bash
cp config.example.json config.json
```

`config.json` est ignoré par Git. Toutes les clés sont facultatives ; les variables d'environnement (`AMC_*`, `OLLAMA_HOST`) sont prioritaires sur `config.json`.

## Lancement

```bash
./run.sh
```

`run.sh` lance l'interface web locale (`.venv/bin/python -m web`, écoute sur `127.0.0.1` uniquement) et ouvre le navigateur ; options : `--port 8765`, `--no-browser`.
Après une installation via `packaging/linux/install.sh`, utilisez la commande `qcm-studio` (voir [`INSTALL_LINUX.md`](INSTALL_LINUX.md)).

L'ancienne interface Tkinter (`gui/`, `amc_control_panel.py`) a été retirée : l'interface web est désormais la seule interface.

## Commandes utiles (`Makefile`)

Le `Makefile` est réservé au développement (`lint`, `test`, `clean`) ; l'application génère sujets et catalogues via `core/` (pdflatex direct) sans passer par `make`. Il utilise automatiquement `.venv/bin/python` (avec repli sur `python3`).

```bash
make lint          # Vérifie l'intégralité de la banque de questions (IDs, syntaxe LaTeX)
make lint-target LEVEL=2nde SUBJECT=maths  # Linter ciblé sur un niveau/matière
make test          # Exécute la suite de tests complète
make ruff          # Qualité du code Python (ruff)
# Cibles historiques, en ligne de commande uniquement :
make prepare CLASS=<classe> LEVEL=<niveau> SUBJECT=<matiere> THEMES=<t1/n1,t2/n2>
make catalogue LEVEL=<niveau> SUBJECT=<matiere> THEMES=<t1/1>
make clean         # Nettoie les fichiers temporaires de compilation à la racine
```

## Documentation complémentaire

- [`MANUEL.md`](MANUEL.md) — Guide d'utilisation de l'interface (préparation, correction, suivi, RGPD).
- [`NOTICE.md`](NOTICE.md) — Notice détaillée du flux complet et du dépannage.
- [`REQUIREMENTS_SYSTEM.md`](REQUIREMENTS_SYSTEM.md) — Dépendances système et délais (`AMC_*_TIMEOUT`).
- [`BANQUE_QUESTIONS.md`](BANQUE_QUESTIONS.md) — Conventions d'écriture des questions LaTeX.
- [`CONTRIBUTING.md`](CONTRIBUTING.md) — Règles de contribution (aucune donnée d'élève, jamais).
- [`demo/README.md`](demo/README.md) — Banque et classe de démonstration (CC-BY-SA-4.0).

## Licence

QCM Studio — © 2026 Anthony Datil et contributeurs — [`AGPL-3.0-or-later`](LICENSE).
Moteur LaTeX `core/qcm_engine.sty` : `LPPL-1.3c` · banque `demo/` : `CC-BY-SA-4.0` · polices : `OFL-1.1`.
QCM Studio est distinct d'Auto Multiple Choice (GPL-2.0-or-later) et n'en contient aucun code. Les sujets et corrigés que vous produisez vous appartiennent. Détails : [`NOTICE.md`](NOTICE.md) (§ 0) et [`CREDITS.md`](CREDITS.md).
