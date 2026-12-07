# 🗺️ Roadmap QCM Studio *(compatible syntaxe AMC)*

Ce document récapitule l'avancement et les évolutions prévues pour le pipeline de génération, de correction et de suivi d'évaluations.

## 🟢 Phases 1 à 4 : Socle LaTeX, Banques & Intelligence (Terminées ✅)
- [x] **Linter & Hygiène des banques** : `scripts/linter.py` (syntaxe LaTeX, `\element`, IDs en doublon), validation des niveaux et bibliothèques TikZ/maths partagées (`src/preamble.tex`).
- [x] **Moteur autonome & Pré-contrôle** : `core/qcm_engine.sty` (`LPPL-1.3c`, QR codes + mires de recalage, sans dépendance `auto-multiple-choice`) et `core/preflight.py`.
- [x] **Questions dynamiques (RNG)** : 6 générateurs paramétriques dans `core/generators/` (calcul numérique, évolutions/variations, fonctions, probabilités, proportions, statistiques) + tirage aléatoire par thèmes.
- [x] **Générateur IA de questions** : création de questions à partir des supports de cours de l'enseignant avec validation sandbox `pdflatex`.
- [x] **Suivi & Analyse post-examen** : tableau `/suivi` (heatmaps notes & compétences, fiche élève, alertes douces, mode projection, fiches de remédiation PDF).
- [x] **Mode Multi-Utilisateur** : séparation code / espace de travail (`core/paths.py`, `QCM_STUDIO_HOME` / `~/QCM-Studio/`, mode `PORTABLE`).

## 🟣 Phase 5 : Interface Web Locale (Terminée ✅ — Tkinter retiré)
- [x] **Socle FastAPI + UI Web moderne** : serveur local (`127.0.0.1`) sécurisé (jeton + cookie `HttpOnly; SameSite=Strict` + CSP stricte), thèmes clair/sombre, polices locales *Inter*/*JetBrains Mono*, badge RGPD permanent, palette `Ctrl+K` et progression temps réel (SSE).
- [x] **Conception & Classes (`/conception`, `/classes`)** : sélection classe/niveau/matière/thèmes, panier réordonnable, aperçu PDF WebP + loupe instantanée, génération complète (A4/A5, A/B, anonymes, corrigé, archivage) et gestionnaire de classes (import CSV Pronote).
- [x] **Correction OMR & Mosaïque Web (`/correction`)** : scan OMR incrémental, tableau des copies, visionneuse annotée et éditable (rotation 180°, zoom, QCM + courtes), mosaïque réponses courtes 2 col. avec pré-correction IA locale (Ollama) ou distante (Albert/Mistral/OpenAI/CLI), doutes QCM, association locale/manuelle des noms, absents & rattrapage PDF, exports Pronote et Éléa (CSV+ZIP & Playwright).
- [x] **Suivi & Paramètres (`/suivi`, `/parametres`)** : suivi élèves, diagnostic environnement, trousseau `keyring` et configuration des profils IA (modèle texte + modèle vision).
- [x] **Corrigé détaillé Pronote (IA) dans `/conception`** : parité avec l'ancien dialogue Tkinter (moteur, niveau de détail, encadrés, distracteurs, consignes, enchaînement automatique après la génération du sujet, édition/recompilation du LaTeX sans relancer l'IA, garde RGPD « local uniquement »).
- [x] **Purge Tkinter** : `gui/`, `amc_control_panel.py` et `python3-tk` retirés ; logique métier des classes centralisée dans `core/classes.py`.

## 🧹 Refactorisation pré-distribution (`R1` ✅ → `R2` ✅ → `R3` ✅)
- [x] **R1** : Purge du code mort et des reliquats AMC ; tests 100 % synthétiques.
- [x] **R2** : Socle `core/paths.py`, `core/roster.py` et `core/generation.py` (compilation isolée en dossier temporaire).
- [x] **R3** : Génération 100 % Python (`core/generation.py` / `core/compiler.py`) ; `Makefile` réservé au développement (`lint`, `test`, `clean`).

## 📦 Phase 6a : Distribution Linux (Terminée ✅)
- [x] **6a.1** : Séparation `APP_DIR` / `~/QCM-Studio/` (`core/paths.py`, `bank_root()`).
- [x] **6a.2** : Connecteur OpenAI-compatible (`httpx`, texte + vision), stockage des clés dans `keyring` (`secrets.env` `0600` en repli), UI `/parametres`.
- [x] **6a.3** : `install.sh` / `uninstall.sh` (`uv` 0.9.5 avec empreintes SHA-256, choix banque complète ou démo, lanceur `.desktop`, `INSTALL_LINUX.md`).
- [x] **6a.4** : Banque démo `CC-BY-SA-4.0` (29 questions), `LICENSE` (`AGPL-3.0-or-later`), `NOTICE.md`, `CREDITS.md`, en-têtes SPDX, route `/licence` et `MANUEL.md`.
- [x] **Recette & Publication 6a** : recette complète sur Ubuntu 24.04 vierge (Docker) et publication propre sur `github.com/adatil/QCM-studio`.

## 🪟 Phase 6b : Pack Windows Portable autonome & multi-OS (En cours 🏗️)
- [x] **6b.1 — Fin de `pdftoppm`** : remplacement de `pdftoppm` (`poppler-utils`) par `pymupdf` (Linux & Windows).
- [x] **6b.2 — Compatibilité Windows (`core/` & `web/`)** : mode `PORTABLE` dans `core/paths.py`, `find_pdflatex()` (TinyTeX embarqué ou LaTeX système), `os.pathsep` pour `TEXINPUTS`, `CREATE_NO_WINDOW`, repli par copie quand `os.symlink` est bloqué sans droits admin (`link_or_copy_dir`), et réouverture d'onglet (`session.url`) dans `web/__main__.py`.
- [x] **6b.3 — Lanceur & TinyTeX** : `packaging/windows/QCM-Studio.bat`, `packaging/windows/tinytex-packages.txt`, `packaging/windows/smoke_test.py` et `INSTALL_WINDOWS.md`.
- [x] **6b.4 — CI GitHub Actions** : `.github/workflows/build-windows-portable.yml` construisant et testant réellement sous `windows-latest` les deux archives (`Windows-complet.zip` avec TinyTeX + `Windows-leger.zip` sans TinyTeX) + `SHA256SUMS.txt`.
- [ ] **6b.5 — Recette réelle Windows & autres OS** :
  - Test réel sur un PC Windows standard sans droits admin (dézippage → double-clic `QCM-Studio.bat` → génération PDF → scan → export Pronote) puis publication d'une Release `v0.1.0`.
  - *(Optionnel)* Support `dnf`/`pacman`/`zypper` dans `install.sh` et pack macOS.

## 🔍 Audit du 7 décembre 2026 (à traiter)
État constaté : 674 tests verts, `make lint` OK (44 fichiers, 1808 questions), socle sécurité Web solide (127.0.0.1, jeton + cookie `HttpOnly; SameSite=Strict`, anti DNS-rebinding, CSP stricte, validation des identifiants anti path-traversal, `subprocess` sans shell avec timeout).

**Bugs**
- [ ] `core/grader.py` : `export_pronote_csv` ne renvoie plus `output_csv_path` (le `return` a été déplacé par erreur après `build_pronote_clipboard_column`, ~l. 540, code mort — régression de `cf9cee8`).
- [ ] `core/latex_engine.py` (~l. 1014) : `res2` non défini dans le catalogue réponses courtes (utiliser `_out2` / `_err2`) → `NameError` si la 2ᵉ passe échoue sans `.log`.
- [ ] `web/services/correction_service.py` (`_unique_scan_pdf_path`) : `uuid` utilisé sans import.

**Sécurité**
- [ ] Imposer `-no-shell-escape` à toutes les compilations `pdflatex` (idéalement dans `core/compiler.run_latex_compilation`) : absent de `core/generation.py`, `core/evaluation_manager.py` (rattrapage), `core/latex_engine.py`, `core/detailed_solution.py`. Important car des questions générées par IA entrent dans la banque.
- [ ] Migrer définitivement les `correction_session.pkl` hérités vers JSON puis supprimer `pickle.load` (`core/session_store.py`).
- [ ] `core/ai_cli.py` : passer le prompt par stdin aussi en mode `read_dirs` (sinon visible dans `ps`).
- [ ] `.github/workflows/build-windows-portable.yml` : ne pas interpoler `${{ inputs.version }}` directement dans le script PowerShell (passer par `env:`).

**Qualité / CI**
- [ ] Ajouter un workflow CI Linux `pytest` + `ruff check` (aucun workflow n'exécute les tests actuellement).
- [ ] Ajouter `ruff` aux dépendances de développement ; 215 avertissements dont 181 corrigeables par `ruff check --fix`.

**Données (hors dépôt, Stockage_2)**
- [ ] Le pack partagé (`git archive`, `install.sh`, build Windows) ne contient que `src/questions/` + `demo/` : partager via ces canaux, **jamais** en zippant le dossier de travail.
- [ ] Archiver / supprimer les anciennes données réelles restées dans le dépôt de travail (`data/`, `evaluations/`, `projets/`, `scratch/`, PDF racine, 2ᵉ copie du profil Chrome Éléa + cookies) : l'espace de travail actif est `QCM-Studio/`.
- [ ] Ancien dossier `AMC-QCM/` : `.env` (clé Gemini) en `664` → révoquer la clé si inutilisée ; passer `mapping_SECRET_*.csv` et exports Éléa en `600`.

## 💡 Idées & évolutions futures (optionnelles)
- [ ] **Gestion des difficultés** : tags `% diff:1-5` dans les `.tex` et filtre par difficulté dans `/conception`.
- [ ] **Partage de banques entre collègues** : bouton *Exporter / Importer un thème (`.zip`)* avec détection de doublons d'IDs, ou support de deux dossiers banques (*perso* + *équipe partagée*).
- [ ] **Export dossier partagé / Cloud** : publication directe des PDF générés vers un dossier synchronisé (Nuage/Nextcloud, etc.) configuré par l'enseignant.

---
*Dernière mise à jour : 7 décembre 2026*
