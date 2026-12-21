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
- [x] **6b.5 — Recette réelle Windows & Release `v1.0.0`** :
  - Test réel sur PC Windows validé (`v1.0.0-rc3`, `QCM-Studio-v1.0.0-rc3-Windows-complet-autoextract.exe`), passage en **`v1.0.0`**.
  - *(Optionnel pour plus tard : support `dnf`/`pacman`/`zypper` dans `install.sh` et pack macOS.)*

## 🔍 Audit du 7 décembre 2026 (code traité ✅ — données à faire)
État constaté : 674 tests verts, `make lint` OK (44 fichiers, 1808 questions), socle sécurité Web solide (127.0.0.1, jeton + cookie `HttpOnly; SameSite=Strict`, anti DNS-rebinding, CSP stricte, validation des identifiants anti path-traversal, `subprocess` sans shell avec timeout).

**Bugs**
- [x] `core/grader.py` : `export_pronote_csv` renvoie de nouveau `output_csv_path` (régression de `cf9cee8`).
- [x] `core/latex_engine.py` : variable `res2` inexistante dans le catalogue réponses courtes (`NameError` si la 2ᵉ passe échouait sans `.log`).
- [x] `web/services/correction_service.py` (`_unique_scan_pdf_path`) : import `uuid` manquant.

**Sécurité**
- [x] `-no-shell-escape` imposé à **toutes** les compilations `pdflatex` dans `core/compiler.run_latex_compilation` (tout `-shell-escape` explicite est retiré).
- [x] `correction_session.pkl` hérités : `pickle.load` remplacé par un désérialiseur restreint (types natifs + tableaux numpy uniquement) ; les anciennes sessions restent lisibles, un `.pkl` piégé est refusé.
- [x] `core/ai_cli.py` : prompt Claude CLI toujours passé par stdin (jamais visible dans `ps`). *Limite connue : `agy` n'accepte pas de prompt sur stdin, il reste en argument — n'y jamais mettre de données d'élèves.*
- [x] `.github/workflows/build-windows-portable.yml` : version passée par `env:` et validée (`^[A-Za-z0-9._-]{1,40}$`).

**Qualité / CI**
- [x] Workflow `.github/workflows/tests.yml` (Ubuntu, Python 3.14) : `ruff check`, linter de la banque et `pytest` à chaque push / PR.
- [x] `requirements-dev.txt` (`pytest`, `ruff` épinglés) + cible `make ruff` ; 215 avertissements ruff corrigés (`ruff check .` propre).

**Données (hors dépôt, Stockage_2) — à faire par l'enseignant**
- [ ] Le pack partagé (`git archive`, `install.sh`, build Windows) ne contient que `demo/` (la banque réelle vit dans `<workspace>/banque`, dépôt Git privé — Piste A) : partager via ces canaux, **jamais** en zippant le dossier de travail.
- [ ] Archiver / supprimer les anciennes données réelles restées dans le dépôt de travail (`data/`, `evaluations/`, `projets/`, `scratch/`, PDF racine, 2ᵉ copie du profil Chrome Éléa + cookies) : l'espace de travail actif est `QCM-Studio/`.
- [ ] Ancien dossier `AMC-QCM/` : `.env` (clé Gemini) en `664` → révoquer la clé si inutilisée ; passer `mapping_SECRET_*.csv` et exports Éléa en `600`.

## 🌐 Phase 7 : Banque sans LaTeX (multi-disciplines — En cours 🚧)
Ouvrir QCM Studio aux collègues non familiers avec LaTeX (HG, SVT, SES, langues, lettres…) tout en conservant `.tex` comme unique format de stockage.
- [x] **7.1 — MVP Éditeur visuel (`Question ↔ LaTeX`)** : modèle `core/question_model.py` (`to_latex()` avec échappement complet hors `$…$`, mini-balisage `**gras**`/`*italique*`/`` `code` ``, `from_latex()` strict et sans perte avec repli « LaTeX brut » pour TikZ/`\qcmoucourt`/`\codeSNT`…, `% origine: editeur`) ; page dédiée **`/banque`** (rail de navigation) : explorateur multi-critères branché sur `studio.db` (niveau, discipline, thème, compétence, difficulté, format, texte libre, filtre « sans compétence »), éditeur de métadonnées (`% niveaux:`, `% diff: 1..5`, `% skill:` avec autocomplétion), formulaire visuel (énoncé, choix, réponse courte + variantes) ou bloc LaTeX brut, création dans un fichier existant ou un nouveau thème, validation `utils/linter.py` sur copie temporaire avant écriture atomique, rafraîchissement immédiat de `studio.db` et aperçu PDF loupe (`web/routers/bank.py`, `web/services/bank_service.py`, `web/static/js/bank.js`, CSP stricte) + gestion personnalisée des matières (`core/bank_subjects.py`, `<banque>/subjects.json`, `/api/banque/matieres`).
- [x] **7.1b — Séparation des rôles `/banque` ↔ `/conception`** : la génération IA de questions (moteur avec garde RGPD / verrou local, niveau, discipline, thème, sujet, nombre, format, progression SSE, validation sandbox `pdflatex`) vit dans `/banque` (`web/services/question_ai_service.py`, `POST /api/banque/ia/generer` et `/api/banque/ia/enregistrer` via `bank_service.save_question` : linter + `studio.db` + ouverture dans l'éditeur) ; `/conception` est recentré sur l'assemblage (banque → panier → tirage → A/B → PDF & corrigé détaillé) avec un simple lien vers `/banque`. Garde moteur/RGPD factorisée (`conception_service.check_ai_engine`), options de moteur partagées (`partials/ai_engine_options.html`).
- [x] **7.2 — Import / Export** : import tableur CSV/XLSX (gabarit + prévisualisation) et texte Aiken/GIFT simplifié, export CSV protégé contre l'injection de formules (`core/question_import_export.py`, `/api/banque/export/csv`, `/api/banque/import/*`).
- [x] **7.3 — IA sans LaTeX** : génération en JSON structuré vers le sérialiseur `to_latex()` (`build_structured_json_prompt`, `parse_ai_response_into_cards` avec repli LaTeX automatique pour TikZ/`tkz-tab` dans `/banque` et `Express QCM`), consignes pédagogiques par discipline (Physique-Chimie, SVT, SES, Français, Philosophie, EMC, Langues, HG, NSI, SNT, Maths/Automatismes).
- [x] **7.4 — Images, Vrai/Faux et Document partagé dans `/banque`** : upload d'images (PNG/JPG/PDF 1 page, magic bytes, sans EXIF, avertissement N&B pour le scan via `/api/banque/image`), gabarit **Vrai / Faux** dédié dans l'éditeur visuel et création par lots **QCM sur document partagé** (`save_shared_document`, `/api/banque/document-partage`).

## 💡 Idées & évolutions futures (optionnelles)
- [x] **Gestion des difficultés** : tags `% diff:1-5` dans les `.tex` et filtre par difficulté dans `/conception` (`/api/conception/questions?diff=` et tirage aléatoire).
- [x] **Partage de banques entre collègues** : bouton *Exporter / Importer un thème (`.zip`)* avec détection de doublons d'IDs (`/api/banque/theme/export` et `/api/banque/theme/import`).
- [ ] **Export dossier partagé / Cloud** : publication directe des PDF générés vers un dossier synchronisé (Nuage/Nextcloud, etc.) configuré par l'enseignant.
- [ ] **Stockage et partage de la banque dans le Nuage / Cloud** *(plan progressif)* :
  - [x] *Palier 1* : clé optionnelle `"banque_dir"` dans `config.json` (et `/parametres`) pour pointer `banque/` vers un dossier synchronisé (Nuage/Nextcloud, Syncthing) tout en gardant `studio.db`, `data/` et `evaluations/` locaux.
  - [x] *Palier 2* : connecteur WebDAV intégré (`core/webdav_sync.py`, `httpx` + `keyring`) dans `/banque` et `/parametres` pour synchroniser de façon incrémentale (`ETag`/`SHA-256`) avec Nuage / Nextcloud sur PC de lycée verrouillés (copie locale rapide + reconstruction incrémentale de `studio.db`, gestion `.conflit.*`, mode lecture seule `403`, filtrage sélectif par matières/niveaux `webdav_subjects` / `webdav_levels`, zéro donnée élève exposée).
  - [ ] *Palier 3 (optionnel)* : banque partagée équipe (lecture seule) + perso, et bouton Pull/Push Git si `banque/` est un dépôt Git.
- [x] **Mode rapide de création de QCM sur un cours** : parcours express en une étape dans `/conception` (`core/course_extractor.py`, `web/services/express_qcm_service.py`, `/api/conception/express*`) : dépôt ou sélection d'un support de cours (PDF, TeX, TXT/MD, HTML, DOCX, ODT, PPTX ou extrait collé) → génération IA → validation linter/`pdflatex` + enrichissement automatique de la banque (`studio.db` + création/complément du thème `.tex`) + assemblage direct du sujet PDF prêt à imprimer.
- [x] **Banque multi-niveaux (automatismes)** : tag optionnel `% niveaux: 2nde, 1ere, Terminale` (en-tête de fichier ou question) pour partager les questions d'automatismes entre plusieurs niveaux sans duplication, tout en conservant le repérage « Déjà posée » par `qid` dans `/conception` (`core/bank_levels.py`, validation dans le linter).
- [x] **Import MathALÉA (LaTeX AMC / générateur CoopMaths → QCM Studio)** : navigateur et importateur intégré dans `/banque` (bouton **🧮 MathALÉA** — `core/mathalea_client.py`, `core/mathalea_import.py`, `web/services/mathalea_service.py`), catalogue indexé en cache local, récupération à la demande (`Playwright`) ou collage `.tex` hors-ligne, filtrage `utils/linter.py` + bac à sable `pdflatex`, attribution `CC-BY-SA-4.0` CoopMaths.

---
*Dernière mise à jour : 18 décembre 2026*
