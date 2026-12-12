# NOTICE — QCM Studio *(compatible syntaxe AMC)*

Générer des QCM et des questions à réponse courte personnalisés, les imprimer, scanner les copies, les corriger, puis exporter les notes vers Pronote ou Éléa. Le tout fonctionne en local sur votre ordinateur. L'IA (Claude ou Antigravity) est optionnelle.

> [!NOTE]
> Cette notice décrit l'état réel du code, d'après la lecture du code et les rapports d'audit (`scratch/audit/audit-1..4.md`). `MANUEL.md` est plus ancien : il parle encore du logiciel externe Auto-Multiple-Choice (AMC), qui n'est plus utilisé dans le flux principal (voir §5).

## Sommaire
0. [Licences, droits d'auteur et audit](#0-licences-droits-dauteur-et-audit)
1. [Présentation, installation, lancement](#1-présentation-installation-lancement)
2. [Le cycle complet pas à pas](#2-le-cycle-complet-pas-à-pas)
3. [Dossiers et fichiers produits](#3-dossiers-et-fichiers-produits)
4. [Modes de notation](#4-modes-de-notation)
5. [Architecture technique](#5-architecture-technique-résumée)
6. [Dépannage / FAQ](#6-dépannage--faq)
7. [Limites connues et points de vigilance](#7-limites-connues-et-points-de-vigilance-issus-de-laudit)

---

## 0. Licences, droits d'auteur et audit

**QCM Studio** (`qcm-studio`) — © 2026 Anthony Datil et contributeurs.

### Ce qui est sous quelle licence
| Élément | Licence (SPDX) | Texte |
|---|---|---|
| Code de l'application : Python (`core/`, `web/`, `scripts/`, `tools/`, `utils/`), gabarits HTML/CSS/JS de `web/`, `Makefile`, scripts `packaging/` | `AGPL-3.0-or-later` | [`LICENSE`](LICENSE), [`LICENSES/AGPL-3.0-or-later.txt`](LICENSES/AGPL-3.0-or-later.txt) |
| Moteur LaTeX `core/qcm_engine.sty` | `LPPL-1.3c` | [`LICENSES/LPPL-1.3c.txt`](LICENSES/LPPL-1.3c.txt) |
| Banque et classe de démonstration (`demo/`) | `CC-BY-SA-4.0` | [`demo/LICENSE-CC-BY-SA-4.0.txt`](demo/LICENSE-CC-BY-SA-4.0.txt), [`LICENSES/CC-BY-SA-4.0.txt`](LICENSES/CC-BY-SA-4.0.txt) |
| Polices Inter et JetBrains Mono (`web/static/fonts/`) | `OFL-1.1` | [`LICENSES/OFL-1.1.txt`](LICENSES/OFL-1.1.txt) |
| htmx et son extension SSE (`web/static/vendor/htmx*.js`) | `0BSD` | [`LICENSES/0BSD.txt`](LICENSES/0BSD.txt) |
| Alpine.js, build CSP (`web/static/vendor/alpine-csp.min.js`) | `MIT` | [`LICENSES/MIT.txt`](LICENSES/MIT.txt) |

Les fichiers Python portent l'en-tête `# SPDX-License-Identifier: AGPL-3.0-or-later` (outil : `tools/add_spdx_headers.py`). Détail des composants tiers : [`CREDITS.md`](CREDITS.md).

### QCM Studio n'est pas Auto Multiple Choice
[Auto Multiple Choice](https://www.auto-multiple-choice.net/) (AMC) est un logiciel distinct — © Alexis Bienvenüe et contributeurs, sous licence `GPL-2.0-or-later`. QCM Studio n'est ni affilié à AMC ni approuvé par ses auteurs, et **ne contient aucun code d'AMC**.
- Le flux principal (génération, lecture optique, notation) repose sur des modules maison (`core/qcm_engine.sty`, `core/omr_engine.py`, `core/grader.py`).
- Seuls des chemins hérités et facultatifs (`make catalogue` via `catalogue_template.tex`, aperçu de repli de `web/services/conception_service.py`) **chargent** `automultiplechoice.sty` lorsqu'il est installé séparément sur la machine (paquet `auto-multiple-choice` de la distribution). Il n'est ni copié ni redistribué ici.
- Le nom « AMC » subsiste dans des identifiants historiques (variables `AMC_*`, macros `\AMCtext`, verrou `.amc_studio.lock`…) pour la compatibilité ; il désigne le format de banque, pas le logiciel.

### Audit de `core/qcm_engine.sty` (lot 6a.4, 05/12/2026)
**Question** : le moteur est-il original (→ `LPPL-1.3c`) ou dérivé d'`automultiplechoice.sty` (→ `GPL-2.0-or-later` imposée) ?

**Conclusion : œuvre originale → `LPPL-1.3c`** (en-tête SPDX ajouté au fichier).

Éléments examinés :
1. **Historique** : le fichier apparaît dans le premier commit du dépôt (`145806d`) ; il se présente comme « QCM Engine Autonome - Compatible AMC » et ne comporte ni en-tête, ni copyright, ni mention de licence provenant d'AMC.
2. **Implémentation** : toutes les macros internes utilisent l'espace de noms `qcm@` (aucune occurrence de l'espace interne `\AMC@` d'AMC). Les mécanismes sont propres : mires et QR par page via `eso-pic` + TikZ + `qrcode`, positions des cases via `zref-savepos` écrites dans un `layout.csv` à 8 colonnes, mélange Fisher-Yates via `\pgfmathrandominteger`, cadres de réponse courte TikZ bornés par des marqueurs `short-…`. AMC repose sur une architecture différente (fichiers `.xy`, base SQLite, options `box`/`completemulti`/`ensemble`, barèmes).
3. **Points de contact** : uniquement les **noms de l'interface publique** (`\element`, `\insertgroup`, `\shufflegroup`, `\copygroup`, `\cleargroup`, `\onecopy`, environnements `question`/`questionmult`/`choices`/`choiceshoriz`, `\correctchoice`/`\wrongchoice`) et des **macros neutralisées** (`\AMCcode`, `\AMCtext`, `\namefield`, `\AMCassociation`, `\baremeDefautM/S`, dimensions `\AMCinter…`) déclarées vides ou minimales pour que les banques existantes compilent. Ces noms relèvent de la fonctionnalité / du format d'échange (interopérabilité), pas de l'expression du code d'AMC (cf. CJUE, *SAS Institute*, C-406/10, 2012) : aucune ligne de code n'est reprise.

Limite de l'audit : la comparaison ligne à ligne avec la version installée d'`automultiplechoice.sty` n'a pas pu être automatisée dans cette session ; l'examen s'appuie sur l'historique Git, l'espace de noms et l'architecture. En cas d'apport futur de code provenant d'AMC, ce fichier devrait passer en `GPL-2.0-or-later`.

### Vos sujets et vos corrigés vous appartiennent
Les sujets, corrigés, banques de questions personnelles, listes d'élèves et exports produits **avec** QCM Studio appartiennent à leur auteur (l'enseignant ou son établissement). L'AGPL s'applique au logiciel, pas aux documents qu'il génère : aucune obligation de les publier ni de les placer sous une licence libre. Seule exception : un document qui reprend des questions de la banque `demo/` doit respecter `CC-BY-SA-4.0` pour ces questions (attribution et partage dans les mêmes conditions).

### Conformité AGPL §13 (accès réseau)
Si vous modifiez QCM Studio et le rendez accessible à d'autres personnes via un réseau (interface web hébergée pour plusieurs collègues, par exemple), vous devez leur proposer le code source correspondant à votre version modifiée. L'interface web affiche en pied de page la mention « QCM Studio · AGPL-3.0-or-later » avec un lien vers ces informations. Un usage strictement local (`127.0.0.1`), par une seule personne, n'entraîne aucune obligation de diffusion.

---

## 1. Présentation, installation, lancement

### Ce que fait l'application
- **Génère** un sujet PDF (une copie par élève, ou des copies anonymes) et le **corrigé** du professeur. Chaque page porte 4 mires de calage et un QR code d'en-tête.
- **Lit** les copies scannées : cases cochées, cadres de réponses courtes, nom manuscrit.
- **Corrige** : note sur 20, copies annotées en PDF, statistiques de classe.
- **Exporte** les notes vers Pronote (CSV) et Éléa (CSV + ZIP).

### Prérequis
| Élément | Usage |
|---|---|
| Linux avec Python 3 et un environnement virtuel `.venv/` dans le dossier du projet | `run.sh` lance l'interface web avec `.venv/bin/python -m web` |
| Bibliothèques Python importées par le code : `opencv` (cv2), `numpy`, `pymupdf`, `Pillow`, `matplotlib` ; `pyzbar` est optionnel (repli sur le lecteur QR d'OpenCV) | lecture des scans, interface, statistiques |
| `pdflatex` avec les paquets `qrcode`, `zref-savepos`, `tkz-tab`, `csvsimple`, `pgf`, `eso-pic`, `babel-french` | génération des sujets |
| `tesseract` avec la langue française | reconnaissance locale des noms (peu fiable sur du manuscrit) |
| `make` | lancement de la génération (`make prepare`) |
| `xdg-open` | ouverture des PDF et des dossiers (Linux uniquement) |
| **Optionnel** : CLI `claude` ou `agy` (Antigravity), installés et connectés | aide IA pour les réponses courtes et les noms |

Il n'y a pas de fichier `requirements.txt` dans le projet : vérifiez que l'environnement `.venv` contient les bibliothèques ci-dessus.

### Lancement
```bash
cd /chemin/vers/qcm-studio
./run.sh
```
`run.sh` se place dans le dossier du projet puis lance l'interface web locale (`.venv/bin/python -m web`, écoute sur `127.0.0.1` uniquement) et ouvre le navigateur. Si `.venv` est absent, le script échoue sans message explicite. Après installation via `packaging/linux/install.sh`, utilisez plutôt `qcm-studio` (voir `INSTALL_LINUX.md`).

L'interface web regroupe la conception (`/conception`, `/classes`), la correction (`/correction`), le suivi (`/suivi`) et les paramètres (`/parametres`). L'ancienne interface Tkinter (`gui/`, `amc_control_panel.py`) a été retirée.

---

## 2. Le cycle complet pas à pas

```mermaid
flowchart LR
  A[Classes et élèves] --> B[Choix des questions]
  B --> C[Génération sujet + corrigé]
  C --> D[Impression]
  D --> E[Scan PDF]
  E --> F[Correction]
  F --> G[Association des noms]
  G --> H[Doutes QCM et mosaïque courtes]
  H --> I[Exports Pronote / Éléa]
```

### 2.1 Classes et élèves
- Le gestionnaire de classes permet de créer et supprimer des classes, d'importer des élèves par CSV et de gérer matières, niveaux et thèmes.
- Les listes d'élèves sont dans `data/<classe>.csv`. Le fichier `students.csv` est utilisé pour la génération. Il a les colonnes `id;nom;prenom`, et `email` ou `courriel` est facultatif (utile pour Éléa).
- ⚠ **La suppression d'une classe efface son CSV sans sauvegarde.** Les matières et fichiers de thèmes supprimés sont sauvegardés dans `scratch/backups/`.

### 2.2 Choix des questions (onglet Préparation)
1. Choisissez **Classe**, **Niveau**, **Matière**.
2. Pour chaque thème, indiquez **le nombre de questions** tirées au hasard. Vous pouvez aussi passer en **« Manuel (n) »** et choisir les questions une à une dans le sélecteur (double-clic pour cocher, flèches + Espace au clavier, boutons Tout cocher/décocher, aperçu PDF d'une question).
3. **Format** :
   - **QCM** : cases à cocher. Les questions marquées « réponse courte uniquement » sont exclues.
   - **Réponses courtes** : l'élève écrit sa réponse dans un cadre. Seules les questions compatibles sont proposées : marqueurs `% format:short-only` ou `% short-ok`, ou `\reponsecourte` / `\qcmoucourt`. Les questions à choix multiples (`questionmult`) et celles dont la réponse attendue dépasse 70 caractères sont exclues.
4. Mise en page : **1 ou 2 colonnes**, espacement entre questions, afficher les thèmes, mélange global, **numéros fixes** (même tirage pour tous les élèves, sinon un tirage par élève), **mode anonyme** (nombre de copies libre, par défaut élèves + 2). L'élève écrit alors son nom dans un cadre, associé ensuite à la copie.
5. Avant génération, le **linter** (`make lint`) vérifie les banques : ID en doublon, accolades, `\correctchoice` manquant. Une erreur critique bloque la génération.

Une question à choix multiples est repérée par un trèfle ♣ à côté de son numéro : plusieurs réponses (ou aucune) peuvent être correctes. Pour ajouter des questions, éditez les `.tex` de `<espace de travail>/banque/<niveau>/<matière>/` (IDs avec des tirets `-`, pas de `_`). Le nom de l'`\element{…}` doit être identique au nom du fichier.

### 2.3 Génération du sujet et du corrigé
- **Générer** produit le sujet PDF et crée le dossier de l'évaluation (§3). Deux passes `pdflatex` sont faites : elles sont indispensables pour enregistrer les positions des cases dans `layout.csv`.
- **Corrigé professeur** : même tirage (même graine) que le sujet, avec les bonnes réponses.
- Des **catalogues** PDF de toutes les questions d'un thème ou d'une matière sont aussi disponibles.

### 2.4 Impression (conseils pour éviter un QR illisible)
- Imprimez en **A4, échelle 100 %** (« taille réelle », pas « ajuster à la page »). Les mires sont à 12 mm des bords.
- Évitez d'imprimer sur du papier très sombre ou teinté, et vérifiez que l'imprimante ne rogne pas les coins.
- Imprimez de préférence en noir et blanc net, sans mode « économie d'encre » qui pâlit le QR.
- Ne rognez pas les feuilles et ne les agrafez pas sur un coin (les mires sont dans les 4 coins).
- Demandez aux élèves de **cocher franchement** (stylo ou crayon bien marqué) et de ne pas écrire sur les mires ni sur le QR. Pour les noms en mode anonyme, il faut écrire dans le cadre prévu.

### 2.5 Scan
- Scannez toutes les copies **dans un seul PDF** (l'ordre des pages n'a pas d'importance : chaque page est identifiée par son QR). Placez-le dans `scans/` de l'évaluation, ou choisissez-le dans l'onglet Correction.
- Format **A4 portrait**, **200 dpi minimum** (le rendu se fait à 300 dpi), page entière visible avec les 4 mires (3 suffisent si un coin est abîmé).
- Une page scannée **à l'envers (180°)** est redressée automatiquement. Une page en 90° va dans les **pages orphelines**.
- Le bouton « Sélectionner & Traiter un Scan » (prétraitement `_traite.pdf`) est optionnel : la correction lit directement le PDF brut et n'en a pas besoin. Il produit un PDF en niveaux de gris avec normalisation douce du fond via PyMuPDF.
- Si une même page apparaît deux fois dans le scan, seule la première est retenue (les doublons sont consignés dans `last_duplicate_pages`, sans apparaître dans les pages orphelines).
- Si plusieurs PDF sont présents dans `scans/`, le plus récemment modifié est présélectionné.

### 2.6 Correction (onglet Correction)
1. Choisissez l'**évaluation** (la liste lit `evaluations/`).
2. Vérifiez le PDF de scan, le **barème** (§4) et le **moteur IA des réponses courtes** (« Manuel uniquement » pour rester 100 % local).
3. Cochez éventuellement **« 🤖 IA Vision sur noms manuscrits »**. Rien n'est envoyé à une IA si les options IA ne sont pas activées.
4. Lancez la **Correction**. L'enchaînement est : lecture OMR → association des noms → pré-correction IA des réponses courtes (si activée) → notation → PDF annotés → export Pronote automatique.
5. Le tableau affiche les notes. Les statistiques de classe (moyenne, médiane, min, max, % de réussite par question) s'ouvrent dans un dialogue avec graphiques.

> [!WARNING]
> **Relancer « Correction » écrase la session en cours** (une demande de confirmation s'affiche si une session existe déjà) : levées de doute QCM, noms associés à la main et pages orphelines rattachées sont perdus. Seules les décisions de réponses courtes **validées** sont restaurées. Ne confirmez la relance qu'avant de commencer la levée de doutes.

### 2.7 Association des noms (copies anonymes)
Si le QR identifie déjà l'élève (copie nominative), il n'y a rien à faire (statut `QR`). Sinon, le nom manuscrit est lu par **Tesseract** (local), puis comparé à la liste de la classe. Chaque élève ne peut recevoir **qu'une seule copie**. Chaque copie reçoit un statut :

| Statut | Signification |
|---|---|
| `AUTO` | confiance ≥ 80 **et écart ≥ 8 points** avec le 2e meilleur élève disponible : association automatique |
| `DOUBT` | confiance entre 45 et 80 (ou écart < 8 points avec un autre élève, ex. homonymes) : à vérifier |
| `UNMATCHED` | confiance < 45 ou pas de nom lisible : à saisir |

Le dialogue **Association des noms** permet de corriger. L'IA Vision peut être lancée sur les seules copies `DOUBT` / `UNMATCHED` (bouton « 🤖 Tout lire par IA Vision », ou « réessayer IA » pour un nom). Les bandeaux sont assemblés dans une planche-contact avec **un seul appel** à `claude` ou `agy`. Si l'IA échoue (CLI absente, délai dépassé, réponse non JSON), un **avertissement** s'affiche avec le détail de l'erreur ; pendant la correction, l'association est alors refaite avec Tesseract seul.

> [!IMPORTANT]
> Confidentialité : avec l'IA sur les noms, les **images des noms manuscrits et la liste complète de la classe** (id, nom, prénom) partent vers le service cloud. Sans cette case, tout reste local. La lecture de noms manuscrits par Tesseract est peu fiable : prévoyez de valider vous-même les `DOUBT`.

### 2.8 Levée de doutes QCM
Le moteur mesure le remplissage de chaque case : **cochée** (≥ 0,14), **non cochée** (< 0,07), **ambiguë** entre les deux. L'application ne vous demande de trancher que les **doutes pertinents** : une case ambiguë n'est signalée que si elle peut changer la note de la question. Dans le dialogue de levée de doute, vous voyez la case et décidez si elle est cochée ou non. Tant qu'une case ambiguë n'est pas validée, **elle compte comme non cochée**. La copie et la note sont alors recalculées.

### 2.9 Réponses courtes : la mosaïque
- Les réponses sont regroupées **par question** dans une **mosaïque** de vignettes. Les copies sont anonymisées (C01, C02…), et l'IA traite des lots de 30 vignettes au maximum.
- **Un clic sur une vignette bascule correct ↔ incorrect.** La note est binaire : 0 ou 1 point. Une vignette vide est détectée automatiquement (cadre sans encre).
- **Mode « Manuel uniquement » : 100 % local**, vous décidez vous-même de toutes les réponses.
- **Avec l'IA (Claude ou agy)** : l'IA transcrit et propose un verdict. Un contrôle mathématique local (calcul formel sécurisé) compare la transcription à la réponse attendue. Résultats possibles : `AUTO_CORRECT`, `AUTO_INCORRECT` ou `DOUBT`. Une confiance IA inférieure à 85 % ou un désaccord IA/calcul donnent `DOUBT`. Une fraction non irréductible alors que la forme irréductible est exigée donne `DOUBT` si l'IA avait répondu « CORRECT », et `AUTO_INCORRECT` sinon. La décision finale reste la vôtre.
- Il faut ensuite **confirmer** les pré-choix de la mosaïque. `short_answers_grades.json` enregistre le statut de toutes les réponses courtes (pré-choix IA compris), mais **seules les décisions validées** sont restaurées lors d'une nouvelle correction.
- Ce que l'IA reçoit : les images de réponses anonymisées et la réponse attendue. Elle ne reçoit pas les noms.

### 2.10 Feuilles orphelines
Une page rejetée (mires introuvables, QR illisible ou corrompu, page à 90°) apparaît dans le dialogue **Pages orphelines**. Vous pouvez la rattacher à une copie et une page, avec option de rotation 180°. Si la page est un doublon d'une page déjà lue, seule la première est retenue (les doublons sont consignés dans `last_duplicate_pages`).

### 2.11 Session restaurée à la réouverture
Après la correction, l'état complet (résultats, notes, orphelines, barème, chemin du scan) est sauvegardé dans `correction_session.pkl`. Quand vous rouvrez l'application et sélectionnez l'évaluation, **la session est rechargée** sans rescanner. Condition : `layout.csv` et `correction_session.pkl` doivent exister dans le dossier de l'évaluation.

Ce fichier pèse **88 à 98 Mo** sur les évaluations déjà corrigées. La sauvegarde se fait **en arrière-plan (asynchrone)** et de manière atomique, sans geler l'interface. Si le fichier de session est corrompu ou illisible à la réouverture, un avertissement s'affiche dans la barre d'état.

### 2.12 Exports
- **Pronote** : fichier `notes_pronote.csv` créé automatiquement dans le dossier de l'évaluation, avec « Enregistrer sous » possible. Format **CSV, séparateur `;`, UTF-8 avec BOM, virgule décimale**, colonnes `ID;Nom;Prénom;Note;Barème;Remarque`. Pour les élèves ayant composé, la note sur 20 est numérique (compatible avec l'import de type **« Texte »** de Pronote, séparateur `;`) ; les élèves non scannés reçoivent la valeur `Abs` dans cette même colonne `Note`. Une copie incomplète reçoit sa note partielle (0 aux questions des pages manquantes) avec « Incomplète » dans la colonne `Remarque`. Les doublons d'un même élève sont dédupliqués (priorité aux copies complètes). Les **copies sans élève associé** (`UNMATCHED`, aucun ID) **ne sont pas écrites** dans le CSV, pour éviter une ligne sans ID en doublon avec l'élève marqué `Abs` : leur nombre est signalé à l'export manuel et dans la console. Associez-les puis relancez l'export.
- **Éléa (Devoir hors ligne)** : le bouton Éléa demande d'abord le **CSV de la feuille d'évaluation téléchargé depuis Éléa**, puis un dossier de sortie. Il produit `elea_notes_import.csv` (votre CSV complété, notes bornées à ≥ 0) et `elea_copies_feedback.zip` (une copie corrigée en PDF par élève, nommée `<Nom complet>_<id_participant>_assignsubmission_file_copie_corrigee.pdf`, noms assainis et dédupliqués). Les élèves sont appariés par e-mail, puis par nom et prénom. Le **barème est détecté** dans la colonne « Note maximale » du CSV : règle de trois, ou note /20 directe si le maximum vaut 20. Séparateur décimal repris de ce fichier (virgule par défaut). Si plusieurs copies correspondent au même élève (même e-mail), la copie complète est prioritaire. Une **copie incomplète** est comptée comme trouvée et son PDF est ajouté au ZIP, mais **sa note est laissée vide** dans le CSV (à la différence de Pronote) : le message de fin liste ces élèves pour une saisie manuelle, ainsi que le nombre de copies sans élève associé.
- Les **copies corrigées** `copie_<id>_corrige.pdf` (cadres vert/rouge/bleu, bandeau de note en page 1) sont dans `copies_corrigees/`.

---

## 3. Dossiers et fichiers produits

```text
QCM-studio/
├── run.sh                              lancement (interface web)
├── core/ · web/                        code (§5)
├── main.template.tex · src/preamble.tex · demo/banque/<niveau>/<matière>/*.tex   gabarit et banque de démo
├── data/<classe>.csv · data/classes_meta.json    listes d'élèves
├── scratch/gui_state.json              réglages mémorisés de l'interface
├── scratch/backups/                    suppressions sauvegardées (matières, thèmes)
└── evaluations/<classe>/<date>_<matière>[_vN]/
    ├── meta.json                       informations de l'évaluation
    ├── sujet_<classe>_<matière>.pdf    sujet imprimable
    ├── corrige_*.pdf                   corrigé professeur
    ├── layout.csv                      positions des cases (copy;page;qid;rid;is_multi;correct;x_sp;y_sp)
    ├── answer_key.json                 réponses attendues et métadonnées par question
    ├── source.tex · qcm_engine.sty     source LaTeX et moteur archivés
    ├── students.csv                    élèves (id;nom;prenom)
    ├── scans/                          vos PDF scannés
    ├── copies_corrigees/               copie_<id>_corrige.pdf
    ├── correction_session.pkl          session restaurable (88-98 Mo)
    ├── short_answers_grades.json       décisions validées sur les réponses courtes
    └── notes_pronote.csv               export Pronote
```
Les exports Éléa (`elea_notes_import.csv`, `elea_copies_feedback.zip`) sont écrits dans le dossier que vous choisissez. À la racine du projet se trouvent aussi des fichiers de travail partagés (`main.tex`, `layout.csv`, `students.csv`) et les PDF `subject_*.pdf` et `catalogue_*.pdf` produits par `make`.

> [!NOTE]
> `make clean` nettoie les fichiers temporaires de compilation à la racine (dont le fichier de travail `current_students.csv`, régénéré à chaque compilation) tout en préservant `students.csv`, `layout.csv` ainsi que les dossiers `evaluations/` et `data/`.

**Conservez** le dossier de chaque évaluation, en particulier `layout.csv` : sans lui, les scans ne peuvent pas être relus.

---

## 4. Modes de notation

Réglage « Barème » de l'onglet Correction. Le mode choisi est sauvegardé avec la session.

| Mode | Question à réponse unique | Question à choix multiples (♣) |
|---|---|---|
| **mz1** (défaut) | tout ou rien : 1 point si la réponse est juste, sinon 0 | tout ou rien : 1 point seulement si toutes les cases sont exactes |
| **standard** | +1 bonne, 0 sans réponse, −0,5 mauvaise | (bonnes − 0,5 × fausses) / nombre de bonnes, plancher 0 |
| **proportional** | tout ou rien | comme standard multiple |

- La **note sur 20** est calculée proportionnellement au total possible, avec un plancher à 0.
- **Réponses courtes** : toujours binaire (1 ou 0).
- Une page manquante donne 0 aux questions concernées, et la copie est marquée **Incomplète**.

---

## 5. Architecture technique (résumée)

L'application n'utilise plus AMC : la génération, la lecture optique et la notation sont faites par des modules Python et LaTeX maison.

**Dossier `core/`**
| Module | Rôle |
|---|---|
| `qcm_engine.sty` | extension LaTeX : mires, QR par page, cases, cadres de réponse courte, zone NAMEFIELD, positions via `zref-savepos` |
| `latex_engine.py` | assemble le sujet LaTeX (`build_monolithic_latex`), filtre QCM/court, construit `answer_key`, catalogue court |
| `evaluation_manager.py` | création et archivage des dossiers `evaluations/…`, chemins des fichiers |
| `compiler.py` | lance pdflatex et extrait les erreurs |
| `omr_engine.py` | `OMREngine` : QR, mires, redressement, lecture des cases, cadres courts, pages orphelines |
| `grader.py` | `Grader` : 3 modes de notation, statistiques, exports Pronote/Éléa, PDF annotés |
| `name_recognizer.py` | Tesseract, appariement flou, affectation optimale 1 élève ↔ 1 copie, IA Vision (planche-contact) |
| `short_answer_grader.py` | pré-correction IA des réponses courtes + vérification mathématique locale |
| `ai_service.py` | appels aux CLI `claude` et `agy`, génération et validation de questions |
| `scan_processor.py` | prétraitement optionnel des scans (hors flux de correction) |
| `amc_project.py` | héritage AMC (`amc_prepare_*` jamais appelées) ; seul `patch_amc_options` est encore importé |

**Dossier `web/`** (FastAPI, `127.0.0.1` uniquement) : routeurs, services et gabarits de l'interface (conception, classes, correction, suivi, paramètres). La gestion métier des classes (fusion, sauvegarde avant suppression, lecture des CSV Pronote) est dans `core/classes.py`. L'ancienne interface Tkinter (`gui/`) a été supprimée.

**Autres** : `Makefile` (outillage de développement : `make lint`, `make test`, `make clean` ; cibles historiques `make prepare` / `make catalogue` conservées en ligne de commande), `utils/` et `scripts/` (linter, renumérotation), `traiter_scans.py` (prétraitement en ligne de commande).

---

## 6. Dépannage / FAQ

**`./run.sh` ne démarre pas.**
Vérifiez que `.venv/` existe dans le dossier du projet. Le script ne l'indique pas lui-même.

**La génération échoue.**
Lisez l'erreur LaTeX affichée. Cherchez ensuite un ID de question en doublon (le linter bloque) ou un thème dont `\element` n'a pas le nom du fichier.

**Une page est « orpheline ».**
Mires introuvables : page décalée, coin masqué ou page à 90°. QR illisible ou incomplet : copie pâle ou mal imprimée. Rattachez-la à la main dans le dialogue **Pages orphelines**.

**Une copie est « Incomplète ».**
Une page manque dans le scan. Rescannez-la : elle sera rattachée si son QR est lisible, sinon utilisez les orphelines. Attention : relancer la correction demande confirmation puis écrase les décisions QCM/noms déjà prises (seules les réponses courtes validées sont conservées).

**Les noms sont mal reconnus.**
C'est normal avec Tesseract sur du manuscrit. Validez les `DOUBT` et `UNMATCHED` à la main, ou activez l'IA Vision (cloud). Un élève absent de `students.csv` reste `UNMATCHED`. Deux élèves de même nom (« Martin ») passent en `DOUBT` grâce à la marge d'ambiguïté de 8 points.

**L'IA ne répond pas.**
Il faut `claude` ou `agy` installé et connecté. En mode `auto`, un délai dépassé ou une erreur de Claude bascule automatiquement sur `agy`. Choisissez « Manuel uniquement » pour travailler sans IA. En cas d'erreur sur un lot, relancez l'IA sur la question concernée.

**Pronote refuse l'import.**
Vérifiez que vous utilisez bien l'import « Texte » avec le séparateur `;`. La colonne `Note` contient une valeur numérique pour les élèves notés et `Abs` pour les absents ; les remarques d'incomplétude sont dans la colonne `Remarque`. Aucune ligne sans ID n'est écrite.

**Je veux retrouver une ancienne correction.**
Choisissez l'évaluation dans la liste de l'onglet Correction : la session est rechargée. Si le fichier est illisible, un avertissement s'affiche dans la barre d'état et il faut relancer la correction.

---

## 7. Limites connues et points de vigilance issus de l'audit

### 7.1 Limites connues
- Linux uniquement (`xdg-open`), application mono-fenêtre, une correction à la fois.
- Scans A4 portrait, 200 dpi ou plus. Seule la rotation 180° est automatique.
- Tesseract est peu fiable sur le manuscrit. L'IA Vision est cloud, non déterministe, et elle exige une session valide et un quota.
- Le calcul mathématique local ne gère que des expressions simples (+ − × ÷ ^, `sqrt`, `pi`, fractions). Il ne gère pas la trigonométrie, `ln`/`exp`, ensembles, intervalles, inégalités, ni les réponses multiples séparées par `;` : l'IA décide alors seule (jusqu'au doute). `1/3` n'équivaut pas à `0,333`.
- Notes Pronote sur 20 uniquement. Les copies anonymes sont associées par le cadre NAMEFIELD et le QR.
- En cas d'homonymes parfaits sans e-mail dans Éléa, l'appariement reste arbitraire.
- Pas de test automatisé de l'interface.

### 7.2 Points de vigilance (bugs encore ouverts, par gravité)

Les anomalies critiques et moyennes relevées lors de l'audit initial (E1–E6, E8–E14, M1, M3, M5–M9, M12–M14, M16) ont été corrigées. Ne figurent ci-dessous que les points encore ouverts. Les numéros de ligne ont été mis à jour le 24/11/2026 (audit post-correctifs).

#### Gravité élevée
| Réf. | Problème | Où |
|---|---|---|
| E7 | `agy` est lancé avec `--dangerously-skip-permissions` (`agy` ne propose pas d'option lecture seule équivalente en mode non-interactif) : une image d'élève peut tenter une injection de prompt | `core/short_answer_grader.py:510`, `core/ai_service.py:645` |

#### Gravité moyenne
| Réf. | Problème | Où |
|---|---|---|
| M4 | Cases ambiguës (0,07–0,14) comptées non cochées tant qu'elles ne sont pas validées | `core/omr_engine.py:396-402` |
| M10 | L'IA reçoit la réponse attendue (biais de confirmation) ; `UNKNOWN` côté calcul suffit avec une confiance ≥ 85 % | `core/short_answer_grader.py:442, 459, 635-649` |
| M11 | Détection de colonnes/pages dans `load_layout` : heuristique fragile si la mise en page change | `core/omr_engine.py:36-41, 66-80` |
| M18 | Prompt IA des noms visible dans `ps` | `core/short_answer_grader.py:482, 506` (`-p prompt`) |

> Les points M2, M15, M17, « suppression d'une classe sans sauvegarde » et « modèles IA codés en dur » portaient sur l'interface Tkinter (`gui/`), supprimée le 05/12/2026 : ils ont été retirés de cette liste.

#### Gravité faible
- Makefile : la détection du niveau est approximative, `histoire` est forcé en 3ème (`Makefile:83-87`).
- Le gabarit ne gère que 5 titres de matières (`main.template.tex:32-37`) ; les noms de thèmes inconnus sont affichés bruts.
- `latex_to_plain_display` : conversion partielle, perd `\vec`, `\sum`… (`core/latex_engine.py:107-161`).
- Rotation 90°/270° non gérée (`core/omr_engine.py:217-331`) ; DPI et taille de case fixes (`core/omr_engine.py:19-25`).
- Badge et bandeau du PDF annoté en positions fixes (`core/grader.py:587-628`). Une page non décodable est ignorée et un PDF sans page exploitable reçoit une page blanche.
- Diagnostics par `print` : rien n'est visible sans console ; l'absence de Tesseract ne donne aucun message (`core/name_recognizer.py:125, 142`).
- `amc_prepare_*` : code mort (`core/amc_project.py`).

---

*Notice rédigée d'après le code, les audits `scratch/audit/audit-1.md` à `audit-4.md` et les correctifs appliqués.*
