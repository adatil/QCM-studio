# QCM Studio *(compatible syntaxe AMC)*

**QCM Studio** est une application **locale** pour concevoir, imprimer, scanner, corriger et suivre des évaluations **QCM** et **à réponses courtes**, puis exporter les notes vers **Pronote** et **Éléa (Moodle)**.

- Interface web **FastAPI** servie uniquement sur `127.0.0.1` (jamais exposée au réseau), ouverte dans votre navigateur.
- Sujets compilés avec **LaTeX** (`pdflatex`) grâce au moteur `core/qcm_engine.sty`, compatible avec la syntaxe des questions d'Auto Multiple Choice (`question`, `questionmult`, `choices`, `\element`…).
- Lecture optique (**OMR**) des copies scannées **100 % locale** : mires, QR codes, cases cochées, zones de réponses courtes.
- IA **facultative** et **désactivée par défaut** : tout fonctionne sans elle.

---

## Le workflow en 5 étapes

```text
 1. Conception      →  2. Impression / Scan OMR  →  3. Mosaïque réponses courtes
 (/conception)          (/correction)                 (/correction › Réponses courtes)
                                                                   ↓
                     5. Exports Pronote / Éléa   ←  4. Noms & copies
                        (/correction › Exporter)      (/correction › Associer noms, Orphelines, Doutes)
```

| Étape | Écran | Ce que vous faites |
|---|---|---|
| **1. Conception & Banque** | `/conception`, `/banque` | Composez un sujet (filtres niveau, discipline, domaine, difficulté, source, tirage au sort, questions dynamiques 🎲) ou utilisez le mode rapide **Express QCM** depuis un support de cours. L'écran `/banque` permet de créer/éditer sans LaTeX, importer/exporter (CSV/XLSX/Aiken/GIFT, `.zip`), générer par IA et synchroniser via Nuage/Nextcloud (WebDAV). |
| **2. Impression / Scan OMR** | `/correction` | Imprimez, faites composer, scannez le paquet de copies en PDF puis lancez le scan : les QCM sont notés immédiatement (barème `mz1`, proportionnel ou standard). Les paquets suivants (retardataires, rattrapages) s'**ajoutent** sans écraser vos corrections. |
| **3. Mosaïque réponses courtes** | `/correction` › *Réponses courtes* | Corrigez toutes les réponses manuscrites d'une même question d'un coup d'œil (✓ 1 / ½ 0,5 / ✗ 0), avec pré-correction et groupement IA facultatifs. |
| **4. Noms & copies** | `/correction` › *Associer noms*, *Orphelines*, *Doutes QCM* | Associez les copies anonymes aux élèves (OCR local, Ollama vision local ou manuel), rattachez les pages dont le QR code est illisible, tranchez les cases douteuses, ajustez l'échelle de notation (points bruts, /20, /10, /5, autre…). |
| **5. Exports** | `/correction` › *Exporter* | **Pronote** : notes à coller + `notes_pronote.csv` + PDF fusionné des copies annotées. **Éléa / Moodle** : CSV de notes pour un *Devoir* (feuille d'évaluation hors-ligne) + ZIP de copies annotées en feedback, ou synchronisation automatique. |

Le détail de chaque écran est dans le **[manuel d'utilisation](MANUEL.md)**. L'écran `/suivi` (historique des notes, compétences, fiches de remédiation) et `/classes` (listes d'élèves) complètent ce flux.

---

## Démarrage rapide

### Linux (Ubuntu 22.04+ / Debian 12+)

**Installation « utilisateur »** (menu d'applications + commande `qcm-studio`, données dans `~/QCM-Studio/`) :

```bash
./packaging/linux/install.sh      # sans sudo : le script propose lui-même la commande apt
qcm-studio                        # ouvre l'interface dans le navigateur
```

**Poste de développement** (depuis le clone Git) :

```bash
sudo apt install make python3 poppler-utils libzbar0 tesseract-ocr tesseract-ocr-fra \
  texlive-latex-base texlive-latex-recommended texlive-latex-extra \
  texlive-pictures texlive-lang-french texlive-science
uv venv --python 3.14 .venv
uv pip install --python .venv/bin/python -r requirements-dev.txt   # requirements.txt + pytest + ruff
./run_web.sh                      # ou ./run.sh — options : --port 8765, --no-browser
```

Guide complet : [`INSTALL_LINUX.md`](INSTALL_LINUX.md) · dépendances système : [`REQUIREMENTS_SYSTEM.md`](REQUIREMENTS_SYSTEM.md).

### Windows 10 / 11 (pack portable)

1. Téléchargez `QCM-Studio-vX.Y.Z-Windows-complet-autoextract.exe` (~240 Mo, extraction rapide, Python + TinyTeX inclus) depuis l'onglet *Releases* du dépôt.
2. Décompressez-le sur le disque local (ex. `%LOCALAPPDATA%\QCM-Studio`), **pas** sur un lecteur réseau ni dans un dossier OneDrive.
3. Double-cliquez sur `QCM-Studio.bat` : le navigateur s'ouvre sur `http://127.0.0.1:…`.

Aucun droit administrateur n'est nécessaire. Guide complet : [`INSTALL_WINDOWS.md`](INSTALL_WINDOWS.md).

> **Premier essai sans données réelles** : la classe fictive [`demo/data/classe-demo.csv`](demo/data/classe-demo.csv) et la banque [`demo/banque/`](demo/banque/) permettent de tester tout le flux (voir [`demo/README.md`](demo/README.md)).

---

## Confidentialité (RGPD) en bref

- **Scan OMR, lecture des QR codes, notation QCM : 100 % locaux.**
- **Noms d'élèves** : reconnaissance strictement locale (banque d'écritures, OCR Tesseract/RapidOCR, Ollama ou LM Studio) ou manuelle — jamais envoyés en ligne.
- **IA distante** (Albert, Mistral, OpenAI, serveur personnalisé, CLI Claude/agy) : uniquement si vous l'activez dans `/parametres`, et seulement pour des contenus pédagogiques (conception, corrigés) ou des **réponses courtes isolées et anonymisées** (planche-contact `C01`, `C02`…, sans nom ni classe).
- Bouton **« Couper toute IA distante »** (verrou local valable jusqu'au redémarrage du serveur) et indicateur RGPD permanent dans la barre supérieure.
- Clés d'API dans le trousseau système (repli `~/.config/qcm-studio/secrets.env` en `0600`), jamais réaffichées.

---

## Commandes de développement (`Makefile`)

Le `Makefile` sert au développement : l'interface génère sujets et catalogues via `core/` (appel direct à `pdflatex`), sans passer par `make`.

```bash
make lint            # linter de toute la banque de questions (IDs, \element, syntaxe)
make lint-target LEVEL=2nde SUBJECT=snt   # linter limité à un niveau / une matière
make test            # suite de tests (pytest si installé, sinon unittest)
make ruff            # qualité du code Python (ruff)
make clean           # supprime les fichiers temporaires de compilation à la racine
# Cibles historiques en ligne de commande :
make prepare CLASS=<classe> LEVEL=<niveau> SUBJECT=<matiere> THEMES=<t1/n1,t2/n2>
make catalogue LEVEL=<niveau> SUBJECT=<matiere> THEMES=<t1/1>
```

---

## Documentation

| Document | Contenu |
|---|---|
| [`MANUEL.md`](MANUEL.md) | Guide utilisateur complet de l'interface web (conception, correction, noms, mosaïque, exports, RGPD). |
| [`INSTALL_LINUX.md`](INSTALL_LINUX.md) | Installation, lancement, mise à jour et désinstallation sous Linux. |
| [`INSTALL_WINDOWS.md`](INSTALL_WINDOWS.md) | Pack portable Windows (complet / léger) et installation depuis les sources. |
| [`REQUIREMENTS_SYSTEM.md`](REQUIREMENTS_SYSTEM.md) | Dépendances système et délais (`AMC_*_TIMEOUT`). |
| [`BANQUE_QUESTIONS.md`](BANQUE_QUESTIONS.md) | Écrire des questions LaTeX : QCM, réponses courtes, snippets de code, conventions. |
| [`NOTICE.md`](NOTICE.md) | Licences des composants et notice détaillée. |
| [`CONTRIBUTING.md`](CONTRIBUTING.md) | Règles de contribution (tests, style, **aucune donnée d'élève**). |
| [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) | Architecture technique pour les contributeurs. |
| [`ROADMAP.md`](ROADMAP.md) | Évolutions prévues. |
| [`CREDITS.md`](CREDITS.md) | Crédits et composants tiers. |

---

## Licence

QCM Studio — © 2026 Anthony Datil et contributeurs — **[`AGPL-3.0-or-later`](LICENSE)**.

- Moteur LaTeX `core/qcm_engine.sty` : `LPPL-1.3c` · banque `demo/` : `CC-BY-SA-4.0` · polices Inter et JetBrains Mono : `OFL-1.1` · htmx : `0BSD` · Alpine.js : `MIT` (textes dans [`LICENSES/`](LICENSES/)).
- L'avis de licence et l'offre de code source (AGPL, article 13) sont affichés par l'application sur `/licence`.
- QCM Studio est distinct d'Auto Multiple Choice (GPL-2.0-or-later) et n'en contient aucun code.
- Les sujets, corrigés et exports que vous produisez vous appartiennent. Détails : [`NOTICE.md`](NOTICE.md) et [`CREDITS.md`](CREDITS.md).
