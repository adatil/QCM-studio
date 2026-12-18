# Architecture technique de QCM Studio

Document destiné aux contributeurs. Pour l'utilisation, voir [`MANUEL.md`](../MANUEL.md) ; pour les règles de contribution, [`CONTRIBUTING.md`](../CONTRIBUTING.md) ; pour l'index SQLite `studio.db`, [`STUDIO_DB.md`](STUDIO_DB.md).

---

## 1. Vue d'ensemble

```text
 Navigateur (127.0.0.1)
  ├─ HTML Jinja2 (web/templates/)          ← pages rendues côté serveur
  ├─ Alpine.js build CSP (web/static/js/)  ← état et interactions
  ├─ htmx (fragments HTML)                 ← listes de la Conception
  └─ EventSource (SSE)                     ← progression des tâches longues
         │  HTTP + cookie de session
         ▼
 web/  FastAPI + Uvicorn ── SecurityMiddleware (Host local, jeton, CSP)
  ├─ routers/   couche HTTP (validation Pydantic, codes d'erreur)
  ├─ services/  adaptation métier pour le Web (validation stricte des chemins)
  └─ jobs.py    JobManager : ThreadPoolExecutor + journal d'événements SSE
         │
         ▼
 core/  logique métier sans dépendance web
  ├─ génération LaTeX  → pdflatex (sous-processus, dossier temporaire)
  ├─ OMR / notation    → OpenCV, pyzbar, PyMuPDF
  ├─ noms manuscrits   → Tesseract / RapidOCR / Ollama (local)
  ├─ IA facultative    → httpx (API OpenAI-compatibles), CLI claude / agy
  └─ stockage          → session.json, scores.json, pages/ (écritures atomiques)
         │
         ▼
 Espace de travail (données) : banque/, data/, evaluations/, scans/, exports/, logs/
                               + studio.db (index SQLite dérivé, reconstructible)
```

Principes :

- **Local d'abord** : le serveur n'écoute que sur `127.0.0.1` ; l'OMR et la reconnaissance des noms ne quittent jamais la machine.
- **Séparation code / données** : le code est en lecture seule une fois installé ; toutes les écritures vont dans l'espace de travail (`core/paths.py`).
- **`core/` sans interface** : réutilisable en ligne de commande et testable sans serveur.
- **Aucune dépendance externe côté navigateur** : bibliothèques JS et polices vendorisées dans `web/static/`, aucun CDN.

---

## 2. Arborescence du dépôt

| Chemin | Rôle |
|---|---|
| `web/` | Application FastAPI (interface web locale) |
| `core/` | Logique métier : génération, OMR, notation, IA, stockage, chemins |
| `core/generators/` | Générateurs de questions dynamiques 🎲 (maths, domaine automatismes) |
| `core/qcm_engine.sty` | Moteur LaTeX (environnements `question`, `choices`, `\element`, QR codes, mires, `layout.csv`) — `LPPL-1.3c` |
| `src/preamble.tex` | Préambule commun (macros maths, `\codeSNT`, `\snippetpath`) |
| `demo/banque/` | Banque de démonstration (CC-BY-SA) ; la banque réelle vit dans `<workspace>/banque` (source unique, hors dépôt) |
| `main.template.tex`, `catalogue_template.tex` | Gabarits du sujet et du catalogue (cibles `make`) |
| `utils/` | Utilitaires partagés : lecture/normalisation CSV (`csv_helper.py`), linter de banque (`linter.py`) |
| `scripts/` | Points d'entrée CLI : `linter.py`, `run_tests.py` (`make test`), `clean_csv.py` |
| `tools/` | Outils de maintenance : `add_spdx_headers.py`, `renumber.py`, `build_elea_html_modules.py` |
| `exports/elea_modules/` | Modules HTML autonomes d'automatismes pour Éléa |
| `demo/` | Banque et classe fictives (`CC-BY-SA-4.0`) |
| `packaging/linux/` | `install.sh`, `uninstall.sh`, lanceur `qcm-studio-launcher.sh`, entrée de menu |
| `packaging/windows/` | Lanceur portable `QCM-Studio.bat`, test fumée, paquets TinyTeX |
| `tests/` | Suite pytest |
| `.github/workflows/` | CI : `tests.yml` (ruff, linter, pytest) et `build-windows-portable.yml` |
| `run_web.sh`, `run.sh` | Lancement en développement (`.venv/bin/python -m web`) |
| `Makefile` | `lint`, `lint-target`, `test`, `ruff`, `clean` + cibles historiques `prepare` / `catalogue` |

---

## 3. Couche web (`web/`)

### 3.1 Démarrage et sécurité

- `web/__main__.py` : `python -m web [--port 0] [--no-browser] [--base-dir …]`. Choisit un port libre, génère un **jeton de session**, écrit l'URL dans le cache (`session.url`, `0600`) pour qu'un second lancement rouvre simplement l'onglet, initialise `workspace/` en mode portable, puis lance Uvicorn sur `127.0.0.1`.
- `web/app.py` : `create_app()` monte les routeurs, `/static`, Jinja2, le `JobManager`, l'état RGPD (`PrivacyState`) et un dossier temporaire d'aperçus supprimé à l'arrêt. `/` redirige vers `/conception`, `/licence` sert l'avis AGPL (article 13). La documentation OpenAPI est désactivée.
- `web/security.py` : middleware **ASGI pur** (pour ne pas mettre en tampon les flux SSE) qui
  - refuse tout en-tête `Host` non local (anti DNS-rebinding) ;
  - authentifie par cookie `amc_session` (posé par `/auth?token=…`) ou en-tête `X-AMC-Token` ;
  - ajoute les en-têtes `Content-Security-Policy` (`default-src 'self'`, pas d'inline), `X-Content-Type-Options`, `Referrer-Policy`.

### 3.2 Routeurs et services

Chaque écran suit le schéma **router → service → core** :

| Écran | Router | Service | Principaux appels `core/` |
|---|---|---|---|
| `/conception` | `routers/conception.py` | `services/conception_service.py` | `latex_engine`, `generation`, `compiler`, `generators`, `detailed_solution`, `llm_openai_compat`, `ai_service` |
| `/correction` | `routers/correction.py` | `services/correction_service.py` | `correction_pipeline`, `omr_engine`, `grader`, `session_store`, `name_recognizer`, `short_answer_grader`, `elea_client`, `math_render` |
| `/suivi` | `routers/tracking.py` | `services/tracking_service.py` | `student_tracker`, `skills`, `remediation_generator` |
| `/classes` | `routers/classes.py` | `services/classes_service.py` | `classes`, `roster` |
| `/parametres` | `routers/settings.py` | `services/settings_service.py` | `config`, `secrets`, `llm_openai_compat`, `albert_client` |
| RGPD | `routers/privacy.py` (`/api/confidentialite`) | — | `config` |
| Tâches | `routers/jobs.py` (`/api/jobs`) | `web/jobs.py` | — |

- Les **routers** gèrent le HTTP : modèles Pydantic `extra="forbid"`, conversion des exceptions de service en codes 400/403/404/409, en-têtes `Cache-Control`.
- Les **services** valident strictement chaque identifiant (niveau, matière, thème, évaluation, copie : aucun séparateur ni `..`) et vérifient que le chemin résolu reste dans la racine attendue.
- Les API sont préfixées `/api/<écran>/…` (ex. `/api/correction/evaluations/{eval_id}/mosaique/{qid}/noter`).

### 3.3 Tâches longues et SSE

`web/jobs.py` exécute compilations, scans, pré-corrections IA, synchronisations Éléa… dans un `ThreadPoolExecutor` (2 workers). Chaque tâche reçoit un `WebProgressReporter` en premier argument (`update(pct, msg)`, `log(msg)`, `cancelled()`). Les événements (`status`, `progress`, `log`, `done`, `error`, `cancelled`) sont numérotés et conservés : le client `EventSource` sur `/api/jobs/{id}/events` se reconnecte avec `Last-Event-ID` sans perte. Les routes de lancement répondent `202 {"job_id": …}`.

`core/progress.py` définit l'interface de progression (`ProgressReporter`, `NullProgressReporter`) utilisée par `core/` sans dépendre du Web.

### 3.4 Front-end

- **Templates** : `web/templates/base.html` (rail de navigation, badge et tiroir RGPD, palette `Ctrl+K`), `pages/*.html` par écran, `partials/*.html` pour les fragments htmx (liste de matières, thèmes, questions).
- **Alpine.js, build CSP** (`static/vendor/alpine-csp.min.js`) : pas d'`eval`, donc les attributs `x-*` ne contiennent que des noms de propriétés ou méthodes ; toute la logique est déclarée via `Alpine.data("conception" | "correction" | "tracking" | "classesManager" | "settings" | …)` dans `static/js/app.js`, `correction.js`, `tracking.js`, `classes.js`, `settings.js`.
- **htmx** (`static/vendor/htmx.min.js`) : chargement des fragments de la banque dans `/conception` (`hx-get` sur `/api/conception/matieres|themes|questions`). L'extension `htmx-sse.js` est chargée ; la progression des tâches passe par `EventSource` dans le JS applicatif.
- **CSS** : `tokens.css` (variables de thème clair/sombre, densité), `base.css`, `components.css`, `parity.css` (écran Correction). Polices Inter et JetBrains Mono embarquées.
- **Contraintes CSP** : aucun `<script>`/`<style>` inline, aucun attribut `style=` ni `on…=` dans les templates ; les images dynamiques sont servies en WebP par l'API ou en `data:`/`blob:`.

---

## 4. Cœur métier (`core/`)

### 4.1 Chemins, configuration, secrets

| Module | Rôle |
|---|---|
| `paths.py` | Résolution de l'espace de travail : `QCM_STUDIO_HOME` → clé `workspace` de la config → mode portable (`PORTABLE`) → mode historique (`<app>/data/` existe) → `~/QCM-Studio`. Dossiers config/cache (XDG, `%LOCALAPPDATA%`, portable). |
| `config.py` | Configuration centralisée (`config.json` utilisateur, variables `AMC_*` prioritaires, liste blanche des clés modifiables depuis l'interface). |
| `secrets.py` | Clés d'API : trousseau système (`keyring`), repli `secrets.env` en `0600`. |
| `logging_config.py` | Journalisation sans données personnelles. |
| `migrate.py` | `qcm-studio --import` : copie d'un ancien dossier vers l'espace de travail (sans suppression). |
| `project_lock.py` | Verrou coopératif `.amc_studio.lock` (création atomique `O_EXCL`) sur un dossier d'évaluation. |
| `preflight.py` | Contrôles qualité avant impression. |

### 4.2 Banque et génération

| Module | Rôle |
|---|---|
| `bank_levels.py` | Banque multi-niveaux (tag `% niveaux:`) et double organisation *par niveau* / *par matière-domaine* (`classify_bank_file`, `theme_entries`). |
| `studio_db.py` | Index SQLite `studio.db` (banque + activité/suivi), synchronisé de façon incrémentale depuis les `.tex` et `evaluations/`, repli fichiers automatique, désactivable par `QCM_STUDIO_DB=0` — voir [`STUDIO_DB.md`](STUDIO_DB.md). |
| `webdav_sync.py` | Synchronisation WebDAV incrémentale de `banque/` avec Nuage / Nextcloud (`httpx`, `ETag` + `SHA-256`, copies `.conflit.*`, gestion des partages en lecture seule `403`). |
| `latex_engine.py` | Extraction des blocs `\element`, compatibilité QCM / réponses courtes (`is_question_compatible`, `resolve_qcmoucourt`), métadonnées, assemblage du document monolithique (`build_monolithic_latex`), réécriture absolue de `\snippetpath`, échappement LaTeX. |
| `generators/` | Registre `REGISTRY` de `QuestionTemplate` (`base.py`) ; un module par thème d'automatismes (`subject="maths"`, `domain="automatismes"`) ; `math_utils.py` pour le formatage à la française. |
| `compiler.py` | Exécution de `pdflatex` (`-no-shell-escape`, timeout), recherche de TinyTeX/`pdflatex` système (`prefer_system_latex`), extraction des erreurs. |
| `generation.py` | `generate_evaluation()` : source monolithique → 2 passes `pdflatex` dans un dossier temporaire → imposition A5 éventuelle → corrigé → `answer_key.json`, `layout.csv` → archivage dans `evaluations/`. |
| `evaluation_manager.py` | Rangement et découverte des évaluations, chemins standard (`session.json`, `scores.json`, `exports/notes_pronote.csv`, `copies_corrigees/`…). |
| `detailed_solution.py` | Corrigé détaillé Pronote par IA (LaTeX éditable puis recompilé). |
| `ai_service.py`, `ai_cli.py` | Génération de questions par IA (JSON structuré → `Question.to_latex()` avec consignes par discipline, ou LaTeX pour TikZ/`tkz-tab`, API ou CLI `claude` / `agy` sans `--dangerously-skip-permissions`). |
| `course_extractor.py` | Extraction de texte depuis supports de cours (PDF, TeX, TXT/MD, HTML, DOCX, ODT, PPTX) pour le mode **Express QCM**. |
| `question_model.py`, `question_import_export.py` | Modèle visuel `Question ↔ LaTeX` et import/export CSV, XLSX, Aiken, GIFT. |

### 4.3 Correction

| Module | Rôle |
|---|---|
| `omr_engine.py` | Rendu des pages, détection des mires, redressement, lecture des QR codes (`pyzbar`), mesure du noircissement des cases, extraction des zones de réponses courtes et d'en-tête de nom, gestion de l'orientation. |
| `correction_pipeline.py` | Orchestration : `run_full_correction` et `run_incremental_scan` (ajout sans écraser les validations), notation, annotation, banque d'écritures, alias, export `notes_pronote.csv`. |
| `grader.py` | `Grader` : barèmes `mz1` / `proportional` / `standard`, échelle (`grade_scale`), statistiques, copies annotées, exports Pronote et Éléa (`export_elea_bundle`). |
| `session_store.py` | `session.json` (schéma versionné, sans binaires) + `pages/` (images adressées par empreinte) + `scores.json`. Écritures atomiques ; lecture de repli de l'ancien `correction_session.pkl`. |
| `name_recognizer.py` | Prétraitement OpenCV, OCR local (Tesseract, RapidOCR), vision Ollama optionnelle, appariement flou sur la liste fermée de la classe. |
| `short_answer_grader.py` | Pré-correction des réponses courtes : planche-contact anonymisée (`C01`…), appels vision, équivalence mathématique SymPy isolée et bornée (`_to_sympy_expr`). |
| `short_mosaic_helpers.py` | Fonctions pures de la mosaïque (groupes, compteurs). |
| `math_render.py` | Rendu `matplotlib.mathtext` des attendus LaTeX sur les copies annotées. |
| `elea_client.py` | Synchronisation Éléa/Moodle via Playwright + Chrome (création de Devoir, feuille d'évaluation, ZIP de feedback). Import de `playwright` paresseux : dépendance facultative. |
| `llm_openai_compat.py`, `albert_client.py` | Connecteur unique `/chat/completions` (profils Ollama, LM Studio, Albert, Mistral, OpenAI, personnalisé) et client Albert. |

### 4.4 Suivi et classes

`classes.py` et `roster.py` (lecture unifiée des CSV : `,`/`;`, UTF-8/CP1252/Latin-1, colonne `id` facultative), `student_tracker.py` (agrégation des `scores.json` via l'index `studio.db`, repli sur les fichiers), `skills.py` (compétences via tags `% skill:`), `remediation_generator.py` (fiches PDF).

---

## 5. Données d'une évaluation

```text
evaluations/<classe>/<évaluation>/
├── sujet*.pdf, corrige.pdf, source.tex     ← générés par core/generation.py
├── layout.csv                              ← positions des cases et zones (écrit par qcm_engine.sty)
├── answer_key.json                         ← bonnes réponses, attendus, versions A/B
├── students.csv                            ← liste de classe figée au moment de la génération
├── scans_web/                              ← PDF envoyés depuis l'interface
├── session.json, scores.json, pages/       ← session de correction (core/session_store.py)
├── short_answers_grades.json, name_associations.json
├── copies_corrigees/                       ← copies annotées individuelles
├── corrige_detaille_<classe>_<matière>.pdf/.tex
└── exports/                                ← notes_pronote.csv, copies_corrigees_fusionnees.pdf, …
```

Ces dossiers contiennent des **données d'élèves** : ils ne doivent jamais être commités ni utilisés par les tests.

### Index `studio.db` (architecture hybride)

Les fichiers ci-dessus et la banque `.tex` restent la **seule source de vérité** ; `<workspace>/studio.db` n'en est qu'un index SQLite dérivé (tables `bank_files`, `questions`, `question_levels` pour la banque ; `evaluations`, `eval_results`, `eval_questions`, `eval_copies`, `student_answers`, `students`, `classes`, `skills_mastery` pour l'activité). Carte complète, flux de synchronisation et mode d'emploi : [`STUDIO_DB.md`](STUDIO_DB.md).

---

## 6. IA et RGPD dans le code

- `PrivacyState` (`web/routers/privacy.py`) : verrou « local uniquement » en mémoire pour la durée du serveur et journal des appels sortants (fournisseur + usage, sans contenu). `record_call()` lève `RemoteCallBlockedError` si le verrou est actif.
- Les services vérifient le moteur **avant** de lancer une tâche : `check_ai_engine_allowed` (réponses courtes), `check_name_engine_allowed` (noms : **moteurs locaux uniquement**, refus 403 sinon), `check_ai_request` / `check_detailed_solution_request` (conception).
- Données envoyées : énoncés et attendus (conception, corrigés) ou extraits de réponses courtes anonymisés ; jamais de nom, de classe ni de liste d'élèves.

Toute modification de ces garde-fous doit être accompagnée de tests (voir `tests/test_p0_hardening.py`, `tests/test_unified_ai.py`, `tests/test_web_settings.py`).

---

## 7. Tests et qualité

- **Lancement** : `make test` (via `scripts/run_tests.py`) ou `.venv/bin/python -m pytest -q`. Configuration pytest dans `pyproject.toml` (`testpaths = ["tests"]`).
- **Isolation** : `tests/conftest.py` redirige `XDG_CONFIG_HOME` vers un dossier temporaire et force `QCM_STUDIO_SECRETS_BACKEND=file` ; chaque test travaille dans `tmp_path`.
- **Tests web** : `create_app(base_dir=tmp, allow_testserver=True, preview_dir=…, config_dir=…)` avec le `TestClient` de FastAPI (`tests/test_web_*.py`).
- **Familles de tests** : web par écran (`test_web_conception.py`, `test_web_correction*.py`, `test_web_classes.py`, `test_web_settings.py`, `test_web_tracking.py`), OMR (`test_omr_*.py`), notation et exports (`test_pronote_split_export.py`, `test_elea_client.py`), banque (`test_demo_bank.py`, `test_handwriting_bank.py`), sécurité (`test_p0_hardening.py`, `test_secrets.py`), licences (`test_licensing.py`), packaging (`test_packaging_linux.py`, `test_windows_portable.py`).
- **Qualité** : `make ruff` (règles `E`, `F`, `W`, `I`, `B`, `UP`, cible Python 3.14, configuration dans `pyproject.toml`) et `make lint` pour la banque.
- **CI** : `.github/workflows/tests.yml` exécute ruff, le linter de banque et pytest sur Ubuntu / Python 3.14.

---

## 8. Ajouter une fonctionnalité : check-list

1. Logique métier dans `core/` (fonction pure ou classe testable, sans FastAPI).
2. Adaptation et validation des entrées dans `web/services/<écran>_service.py`.
3. Route dans `web/routers/<écran>.py` (Pydantic `extra="forbid"`, `202 + job_id` si c'est long).
4. Interface : template dans `web/templates/pages/`, logique dans le composant `Alpine.data` correspondant, sans inline (CSP).
5. Tests dans `tests/` sur des dossiers temporaires ; `make lint`, `make test`, `make ruff`.
6. Documentation : [`MANUEL.md`](../MANUEL.md) (utilisateur) et ce fichier (architecture).
