# Manuel d'utilisation — QCM Studio

**QCM Studio** est une application web **locale** (`127.0.0.1` + LaTeX + moteur OMR intégré) pour concevoir, imprimer, scanner et corriger des évaluations **QCM** et **à réponses courtes**, suivre la progression des élèves et exporter les notes vers **Pronote** et **Éléa (Moodle)**.

> [!TIP]
> Installation : [`INSTALL_LINUX.md`](INSTALL_LINUX.md) ou [`INSTALL_WINDOWS.md`](INSTALL_WINDOWS.md). Rédaction de questions : [`BANQUE_QUESTIONS.md`](BANQUE_QUESTIONS.md). Index `studio.db`, tags et organisation de la banque : [`docs/STUDIO_DB.md`](docs/STUDIO_DB.md). Vue d'ensemble : [`README.md`](README.md).

---

## Sommaire

1. [Démarrage, espace de travail et navigation](#1-démarrage-espace-de-travail-et-navigation)
2. [Classes et listes d'élèves (`/classes`)](#2-classes-et-listes-délèves-classes)
3. [Conception d'un sujet (`/conception`)](#3-conception-dun-sujet-conception)
4. [Correction et scan OMR (`/correction`)](#4-correction-et-scan-omr-correction)
5. [Noms & copies](#5-noms--copies)
6. [Réponses courtes : la mosaïque](#6-réponses-courtes--la-mosaïque)
7. [Exports Pronote et Éléa / Moodle](#7-exports-pronote-et-éléa--moodle)
8. [Suivi longitudinal (`/suivi`)](#8-suivi-longitudinal-suivi)
9. [Paramètres et moteurs IA (`/parametres`)](#9-paramètres-et-moteurs-ia-parametres)
10. [RGPD et sécurité](#10-rgpd-et-sécurité)
11. [Dépannage](#11-dépannage)

---

## 1. Démarrage, espace de travail et navigation

### Lancer QCM Studio

| Installation | Commande |
|---|---|
| Linux, installée via `packaging/linux/install.sh` | menu *QCM Studio* ou `qcm-studio` (`--port 8765`, `--no-browser`) |
| Linux, depuis le dépôt (développement) | `./run_web.sh` ou `./run.sh` (mêmes options) |
| Windows, pack portable | double-clic sur `QCM-Studio.bat` |

Le serveur n'écoute que sur `127.0.0.1`. L'adresse ouverte (`/auth?token=…`) contient un **jeton de session** à ne pas partager. Relancer QCM Studio alors qu'il tourne déjà rouvre simplement l'onglet du navigateur.

### Où sont rangés vos fichiers ?

L'espace de travail est résolu dans cet ordre : variable `QCM_STUDIO_HOME` → clé `workspace` de la configuration utilisateur → **mode historique** (le dépôt lui-même s'il contient `data/`) → `~/QCM-Studio/`. En pack Windows portable, tout reste dans le dossier `QCM-Studio\` (sous-dossier `workspace\`).

| Dossier | Contenu |
|---|---|
| `banque/` *(source unique ; dépôt Git privé conseillé — `demo/banque/` en mode historique)* | Questions `.tex` rangées en `<niveau>/<matière>/<thème>.tex` ou `<matière>/[<domaine>/]<thème>.tex` (niveaux portés par `% niveaux:`), avec `snippets/` |
| `data/` | Listes d'élèves `<classe>.csv`, banque d'écritures, métadonnées de classes |
| `evaluations/` | Une évaluation par dossier : sujet, corrigé, `layout.csv`, `answer_key.json`, `session.json`, `scores.json`, copies annotées, exports |
| `scans/`, `exports/`, `logs/` | Scans, exports et journaux techniques (sans noms d'élèves ni clés) |
| `studio.db` | **Index SQLite** de la banque et du suivi, mis à jour automatiquement depuis les fichiers. Jetable : le supprimer ne fait rien perdre ; `QCM_STUDIO_DB=0` le désactive. Détails : [`docs/STUDIO_DB.md`](docs/STUDIO_DB.md) |

Sous Linux, `data/`, `scans/`, `evaluations/` et `logs/` sont créés en `0700` par l'installateur. Les préférences sont dans `~/.config/qcm-studio/config.json` (`0600`).

### Navigation

- **Rail de navigation** : *Conception*, *Banque*, *Correction*, *Suivi*, *Classes*, *Paramètres*.
- **`Ctrl+K`** : palette de commandes pour sauter d'un écran à l'autre.
- **Badge RGPD** (en haut à droite) : affiche `100 % local` ou l'état des moteurs distants ; un clic ouvre le tiroir *Confidentialité* avec le journal des appels sortants.

### Reprendre les données d'une ancienne installation (Linux)

```bash
qcm-studio --import /chemin/vers/ancien/dossier --merge --dry-run   # aperçu, aucune écriture
qcm-studio --import /chemin/vers/ancien/dossier --merge             # copie réelle (source intacte)
```

---

## 2. Classes et listes d'élèves (`/classes`)

### Importer un CSV Pronote ou AMC

Dans **Nouvelle classe / Import CSV** : saisissez le **nom de la classe** (ex. `2nde7`), éventuellement le **niveau** et la **matière** associés, choisissez le fichier puis **Créer / Importer**.

Formats acceptés (lecture par `core/roster.py`) :

| Aspect | Accepté |
|---|---|
| Séparateur | `,` **ou** `;` (détecté sur la première ligne) |
| Encodage | UTF-8 (avec ou sans BOM), Windows-1252, Latin-1 |
| Colonnes | `nom` + `prenom` (Pronote, Siècle, format AMC `id;nom;prenom`) **ou** une colonne unique « Élèves » au format `NOM Prénom` |
| Colonne `id` | **facultative** : conservée si c'est un entier positif, sinon les identifiants sont numérotés automatiquement |

Les noms sont normalisés (`NOM` en majuscules, `Prénom` capitalisé). Exemple minimal :

```csv
nom;prenom
DUPONT;Léa
MARTIN;Hugo
```

### Gérer l'effectif

Sélectionnez une classe à gauche pour modifier son niveau/matière, **+ Ajouter un élève**, **Retirer** un élève, puis **Enregistrer** (ou **Supprimer** la classe). Les identifiants restent stables d'une évaluation à l'autre, ce qui permet le suivi longitudinal.

---

## 3. Conception d'un sujet (`/conception`)

L'écran comporte trois colonnes : **Banque de questions**, **Sélection** (panier + génération) et **Aperçu PDF**.

### 3.1 Filtres de la banque

| Filtre | Valeurs |
|---|---|
| **Niveau** | sous-dossiers de la banque (`2nde`, `1ere`, `Terminale`…) |
| **Matière** | sous-dossiers du niveau (`maths`, `snt`, `nsi`…) ; les **automatismes** sont un domaine des `maths` (`maths/automatismes/`), pas une matière |
| **Format** | **QCM** (cases cochées lues par OMR) ou **Réponses courtes** (cadre manuscrit) |
| **Thèmes** | un fichier `.tex` = un thème, avec son nombre de questions, regroupés par domaine de la matière (ex. **Automatismes** en maths) ; la case ☑ à droite inclut le thème dans le tirage au sort |
| **Source** *(tirage)* | **Toutes**, **Statiques** (questions écrites dans la banque) ou **Dynamiques 🎲** (générateurs `core/generators/` qui tirent de nouvelles valeurs à chaque sujet) |

Le format filtre la liste : en *Réponses courtes*, seules les questions compatibles sont cochables (`\reponsecourte`, `\qcmoucourt`, marqueurs `% short-ok` / `% format:short`, ou question à réponse unique dont l'attendu est court). Une question marquée `% format:short-only` n'apparaît pas en QCM, et `% qcm-only` l'exclut des réponses courtes. Le format est **commun à toute l'évaluation** ; les questions `\qcmoucourt{…}{…}` s'adaptent automatiquement au format choisi.

**Banque multi-niveaux et tags.** Une question taguée `% niveaux: 2nde, 1ere` apparaît dans chacun de ces niveaux sans duplication de fichier. Cliquez une question puis cochez **Niveaux : 2nde / 1ère / Terminale** sous la *Source LaTeX* pour modifier ce tag en un clic (écrit dans le `.tex`). Les tags `% skill:` (compétence), `% diff:` (difficulté `1` à `5`, filtrable dans `/conception` et au tirage aléatoire) et `% format:` sont indexés dans `studio.db` et interrogeables par `/api/conception/recherche` ; avec une **Classe** choisie, **Masquer déjà posées** masque et exclut du tirage les questions déjà posées. Voir [`docs/STUDIO_DB.md`](docs/STUDIO_DB.md).

### 3.2 Composer la sélection

- **Cocher** une question (ou **double-cliquer** sa ligne) l'ajoute au panier ; un clic simple affiche son **code LaTeX**.
- **🎲 Tirer au sort** : tire *Nb / thème* questions (1 à 50) dans les thèmes cochés (ou, à défaut, le thème affiché), selon la *Source*.
- **Panier** : réordonnez (↑ ↓), retirez (✕) ou **Videz**.
- **✨ Gérer / créer des questions →** : ouvre l'écran **Banque** (`/banque`), où se font la création, l'édition et la génération IA de questions (§ 3.5). `/conception` est réservé à l'assemblage des évaluations.

### 3.3 Aperçu PDF et loupe

- **Compiler l'aperçu** produit le sujet complet en images (navigation par page, zoom − / +).
- **🔎 Loupe question** : aperçu PDF exact d'une seule question (bouton 🔎 sur chaque ligne, ou **🔎 Aperçu loupe** sous le code LaTeX). Cochez **Loupe auto au clic** pour l'afficher à chaque clic.
- Options : **2 colonnes**, **Thèmes** (titres de thèmes), **Corrigé** (aperçu avec les bonnes réponses). Les options *2 colonnes* et *Thèmes* s'appliquent aussi à la génération finale.
- En cas d'erreur, la section **Erreurs LaTeX** montre les messages et le *Journal de compilation*.

### 3.4 Sujets A/B, options et génération

Dans **Générer l'évaluation (PDF & archivage)** :

| Option | Effet |
|---|---|
| **Classe** | liste d'élèves utilisée pour les copies nominatives (« Aucune classe (mode anonyme) » si aucune) |
| **Nom du sujet** | facultatif (ex. `DS3_Automatismes`) |
| **Format A5** | deux pages A5 imposées sur une feuille A4 paysage. Si le sujet dépasse une page A5, préférez A4 en 2 colonnes |
| **Sujets A/B** | deux versions. Chaque question du panier porte un badge **A+B / A / B** (clic pour changer) ; **Répartir A/B** alterne automatiquement une question sur deux. Les générateurs 🎲 produisent des valeurs différentes en A et en B |
| **Copies anonymes** | cadre « Nom » vierge, 30 copies numérotées ; l'association aux élèves se fait après le scan (§ 5) |
| **Mélanger** | ordre des questions mélangé |

**Générer le sujet PDF** crée un dossier dans `evaluations/` contenant le sujet, le **corrigé professeur** (`corrige.pdf`), `layout.csv` (positions des cases), `answer_key.json`, `students.csv` et la source LaTeX. Les boutons **📄 Ouvrir sujet**, **✓ Ouvrir corrigé** et **→ Correction** apparaissent ensuite.

Imprimez le sujet **à 100 %** (sans « ajuster à la page ») : les mires et QR codes servent au recalage lors du scan.

### 3.5 Générer des questions par IA (écran Banque)

La génération IA se trouve dans **`/banque`** (bouton **✨ Générer IA** en haut de l'explorateur) : *Moteur IA* (moteur actif de `/parametres`, Ollama local, Albert, ou CLI Claude/agy), *Format*, *Niveau*, *Discipline*, *Thème cible* (nom du fichier `.tex`, ex. `nsi-listes`, créé s'il n'existe pas), *Nombre de questions* (1 à 50), *Sujet / notion de cours* et, en option, la **validation LaTeX** de chaque question dans un bac à sable `pdflatex`. La progression s'affiche en temps réel. L'IA produit un **JSON structuré** (avec consignes pédagogiques adaptées à la discipline : Maths/Automatismes, NSI, SNT, Physique-Chimie, SVT, Histoire-Géo, SES, Français, Philosophie, EMC, Langues) converti ensuite automatiquement en LaTeX sûr via l'éditeur visuel (repli automatique si un schéma TikZ/`tkz-tab` est demandé).

Chaque proposition est vérifiée (structure, accolades, identifiant unique, compilation) puis affichée en carte **à relire** : rien n'est écrit tant que vous n'avez pas cliqué sur **Enregistrer dans la banque** (ou **Enregistrer toutes les questions valides**). L'enregistrement passe par les mêmes contrôles que l'éditeur (linter, identifiant unique, écriture atomique), rafraîchit l'index `studio.db` et ouvre la question dans l'éditeur. **✎ Retoucher dans l'éditeur** charge une carte dans l'éditeur visuel sans l'écrire, pour la corriger d'abord.

🔒 Seul le sujet saisi est envoyé, aucune donnée d'élève. Quand le verrou « local uniquement » est actif, les moteurs distants sont grisés dans la liste et refusés par le serveur.

### 3.5b Synchroniser et partager la banque (Nuage / Nextcloud)

La banque de questions (`banque/`) est composée uniquement de fichiers `.tex`, d'extraits et d'images (sans données d'élèves) ; l'index `studio.db` est reconstruit localement. Deux modes permettent de retrouver sa banque entre postes (Linux ↔ Windows) ou de la partager avec des collègues :

1. **Dossier local synchronisé (Palier 1)** :
   - Soit en synchronisant directement `<workspace>/banque` avec le client Nextcloud / Nuage de votre PC *(en excluant `.git` si la banque est un dépôt Git)* ;
   - Soit en indiquant le chemin d'un dossier déjà synchronisé dans **Paramètres → Dossiers & intégrations → Dossier de la banque de questions** (`banque_dir` ou variable `QCM_BANQUE_DIR`), puis en redémarrant QCM Studio.
2. **Connecteur WebDAV intégré (Palier 2, idéal sur PC de lycée sans client Nuage)** :
   - Sur **Nuage** (`apps.education.fr`), générez un **mot de passe d'application** (*Paramètres → Sécurité → Appareils et sessions*).
   - Dans **Paramètres → Dossiers & intégrations**, renseignez l'**URL WebDAV** (ex. `https://nuageXX.apps.education.fr/remote.php/dav/files/<identifiant>/Banque-QCM-Studio`), votre **Identifiant WebDAV**, éventuellement les **Matières** / **Niveaux à synchroniser** (séparés par des virgules, vide = tout), puis enregistrez le **Mot de passe d'application** (stocké dans le trousseau système `keyring` / `secrets.env`) et cliquez sur **Enregistrer** en bas de la carte.
   - Dans **`/banque`**, cliquez sur **☁️ Synchro** : seuls les fichiers modifiés (`ETag` + `SHA-256`) sont transférés, `studio.db` est rafraîchi automatiquement, aucun fichier n'est supprimé, et en cas de modification concurrente une copie `<nom>.conflit.<date>.tex` est conservée.
   - **Partage avec un collègue en lecture seule** : si un dossier Nuage partagé est en lecture seule (`HTTP 403` à l'envoi), **☁️ Synchro** bascule automatiquement en mode lecture seule pour récupérer les mises à jour sans toucher aux fichiers locaux du collègue.

### 3.5c Importer, exporter, illustrer et partager (`/banque`)

Le panneau **📥 Import / Export** de `/banque` permet de gérer votre banque sans LaTeX :
- **Import / Export CSV, XLSX, Aiken, GIFT** : téléchargez un gabarit CSV, importez un tableur CSV/XLSX (avec prévisualisation avant écriture) ou un texte au format **Aiken / GIFT** simplifié, ou exportez vos questions en CSV (protégé contre l'injection de formules).
- **Images dans les questions** : déposez une image (**PNG**, **JPG** ou **PDF 1 page**) dans l'éditeur visuel (suppression automatique des métadonnées EXIF, avertissement noir & blanc pour l'impression/scan).
- **Gabarit Vrai / Faux** : dans l'éditeur visuel, choisissez le format *Vrai / Faux* pour pré-remplir automatiquement les deux choix et cocher la bonne réponse en un clic.
- **QCM sur document partagé** : le bouton **📄 Document partagé** permet de saisir un texte ou support commun une seule fois puis d'y rattacher 2 à 10 questions (QCM, Vrai/Faux, réponses courtes), enregistrées dans le même thème avec des identifiants séquentiels.
- **Matières personnalisées (`subjects.json`)** : le bouton **🏷️ Matières** permet d'ajouter, renommer ou retirer des disciplines dans `<banque>/subjects.json` (synchronisé avec votre banque).
- **Navigateur & importateur MathALÉA (CoopMaths)** : le bouton **🧮 MathALÉA** permet de parcourir le référentiel CoopMaths en local (cache indexé, badge **`Fixe`** sur les exercices non aléatoires), de générer des variantes AMC en 1 clic (ou de coller un export `.tex` hors-ligne), avec classement automatique dans les fichiers existants de votre banque, pré-remplissage de la compétence (`% skill:`) et validation `pdflatex` (`CC-BY-SA-4.0`).
- **Partage de thème (`.zip`)** : exportez un thème complet avec ses extraits de code et images en `.zip`, et importez-le dans une autre banque (détection automatique des doublons d'identifiants).

### 3.5d Mode rapide : Express QCM depuis un cours (`/conception`)

Dans `/conception`, le mode **⚡ Express QCM** crée un sujet complet en une étape à partir d'un support de cours :
1. Déposez un fichier (**PDF**, **TeX**, **TXT/MD**, **HTML**, **DOCX**, **ODT**, **PPTX**) ou collez un extrait de cours.
2. L'IA génère les questions, validées automatiquement par le linter et `pdflatex`.
3. Relisez/ajustez les cartes proposées : à la validation, les questions enrichissent automatiquement votre banque (`studio.db` + fichier `.tex` du thème) et le sujet PDF prêt à imprimer est assemblé directement.

### 3.6 Corrigé détaillé Pronote (IA)

Le bloc **📘 Corrigé détaillé Pronote (IA)** rédige un corrigé pédagogique A4 (démarche pas à pas) à déposer sur Pronote :

1. Choisissez l'**Évaluation** (la dernière générée est présélectionnée), le **Moteur IA** et le **Niveau de détail** : *Standard*, *Approfondi* (rappels de cours) ou *Concis*.
2. Options : encadrés **« Méthode / Piège »**, **Expliquer les mauvais choix (QCM)**, **Consignes** libres, **Enchaîner après « Générer le sujet PDF »**.
3. **Générer le corrigé Pronote** → **📘 Ouvrir le corrigé détaillé** (`corrige_detaille_<classe>_<matière>.pdf`, archivé avec son `.tex` dans le dossier de l'évaluation).
4. Le **code LaTeX reste modifiable** : corrigez-le puis **🔧 Recompiler le LaTeX édité**, sans relancer l'IA.

🔒 Seuls les énoncés et réponses attendues sont envoyés ; les moteurs distants sont refusés quand le verrou « local uniquement » est actif.

---

## 4. Correction et scan OMR (`/correction`)

En haut de l'écran : filtre **Classe**, choix de l'**Évaluation** (nombre de copies, 🔒 si verrouillée, réponses à valider), onglets **📊 Copies & Résultats** / **▦ Réponses courtes**, et l'interrupteur **🙈 Anonyme** (activé par défaut) qui masque les noms — gardez-le activé en vidéoprojection.

### 4.1 Lancer le scan OMR (100 % local)

Le panneau de scan s'ouvre automatiquement si l'évaluation n'a pas encore de copies (sinon : **➕ Scan PDF**).

1. **Scan PDF** : le PDF de toutes les copies (ordre et orientation quelconques).
2. **Barème** QCM :

   | Mode | Question simple | Question multiple (♣) |
   |---|---|---|
   | **mz1** *(défaut)* | 1 si parfaitement juste, 0 sinon | 1 si **toutes** les cases sont exactes, 0 sinon (tout ou rien) |
   | **Proportionnel** | 1 ou 0 | `(bonnes cochées − 0,5 × mauvaises cochées) / nombre de bonnes`, minimum 0 |
   | **Standard** | +1 juste, 0 sans réponse, −0,5 faux | même formule partielle que *Proportionnel* |

3. **Sur** : échelle initiale (*Points bruts*, */ 20*, */ 10*, */ 5*) — modifiable ensuite (§ 4.3).
4. **OCR noms (Ollama local)** : lit les noms manuscrits des copies anonymes avec Ollama sur votre machine (activé par défaut si Ollama est détecté).
5. **Mode** (si des copies existent déjà) :
   - **➕ Ajouter au scan existant** *(défaut)* : scan **incrémental** — seules les nouvelles copies ou pages sont ajoutées ; vos validations, associations et corrections sont **conservées**. Idéal pour un 2ᵉ paquet ou les rattrapages.
   - **🔄 Tout réinitialiser** : repart de zéro (confirmation demandée).
6. **Scanner & noter les QCM**. Les QCM sont notés immédiatement ; les réponses courtes passent « à valider ».

### 4.2 Tableau Copies & notes

Indicateurs de classe, puis un tableau triable : *Copie*, *Élève* (si l'anonymisation est désactivée), *Score*, *Note*, *Réponses courtes*, *Statut* (complète, incomplète si une page manque…). **Voir** ouvre la **visionneuse de copie** :

- navigation copie (Page ↑ / Page ↓) et page (← / →), zoom, **Cadres annotés** ;
- **↻ Pivoter 180°** (affichage seulement) ;
- **🔄 Relire** : relit la copie par OMR et la recale sur le bon sujet (A/B) ;
- **🗑️ Supprimer** : retire une copie de la session (mauvais scan, doublon) ;
- correction **QCM** case par case (lettres A, B, C… puis **💾 Enregistrer**) et **réponses courtes** (✓ ½ ✗).

### 4.3 Échelle de notation

Le sélecteur **Notation sur** propose **Points bruts**, **/ 20**, **/ 10**, **/ 5** et **Autre…** (valeur libre de 0,5 à 1000 par pas de 0,5, puis **Appliquer**). Toutes les notes de l'évaluation sont recalculées immédiatement ; le barème par question n'est pas modifié.

### 4.4 Doutes QCM

**⚠ Doutes QCM** liste uniquement les cases au noircissement incertain **qui peuvent changer la note**. Pour chacune : extrait de la copie (lien *Voir la page entière*), lettres à cocher (pointillés = case incertaine), **Valider**, **Suivant ›**.

### 4.5 Absents et rattrapage

**🩹 Absents** liste les élèves de la classe sans copie et **Générer PDF rattrapage** produit un sujet pour eux (**⬇ Télécharger le sujet de rattrapage**). Scannez ensuite leurs copies en mode **➕ Ajouter au scan existant**.

### 4.6 Évaluation verrouillée

Le badge **Verrouillée** (🔒) signale qu'un autre processus écrit dans le dossier de l'évaluation (verrou coopératif `.amc_studio.lock`) : la notation est suspendue jusqu'à sa libération.

---

## 5. Noms & copies

### 5.1 Copies nominatives

Chaque copie porte un QR code qui identifie l'élève : l'association est automatique au scan.

### 5.2 Copies anonymes : 🪪 Associer noms

> [!WARNING]
> Ce panneau affiche les noms des élèves : ne le projetez pas.

1. Choisissez le **Moteur** — tous **locaux** :
   - **Banque écriture + OCR local** : comparaison avec les écritures déjà apprises, alias de la classe et OCR local (Tesseract / RapidOCR) ;
   - **🟢 Ollama vision (local)** : modèle vision sur votre machine (par défaut `glm-ocr`) ;
   - **🟢 LM Studio vision (local)** : proposé si LM Studio est le moteur actif.
2. **Relire les associations auto** : relit aussi les copies déjà associées automatiquement (les associations manuelles et par QR code sont conservées).
3. **🧠 Reconnaître les noms** : la reconnaissance compare le résultat à la liste fermée de la classe (`students.csv`).
4. Pour chaque copie : en-tête manuscrit, liste déroulante **Élève**, **Associer**, **Dissocier**, **Suivante ›**. Un avertissement s'affiche si l'élève est déjà associé à une autre copie.

Chaque association validée **enrichit la banque d'écritures locale** de la classe : la reconnaissance s'améliore d'une évaluation à l'autre.

### 5.3 🧩 Pages orphelines

Une page dont le QR code est illisible (pli, tache, page blanche) devient **orpheline** :

1. sélectionnez-la (aperçu avec **pivoter**, **zoom** 🔍− / 🔍+) ;
2. choisissez la cible : une **copie scannée**, un **élève sans copie** (crée une nouvelle copie) ou **Autre n° de copie manuel…** ;
3. indiquez le **numéro de page** puis **Rattacher** : la page est redressée si besoin, ajoutée à la copie, et ses cases sont **relues automatiquement** ;
4. **🗑️ Ignorer** supprime une page blanche ou inutile.

---

## 6. Réponses courtes : la mosaïque

Onglet **▦ Réponses courtes** (le compteur indique les réponses à valider).

### 6.1 Organisation

- À gauche : les questions à réponse courte, avec barre de progression et compteurs ✓ / ½ / ✗ (et la version A/B le cas échéant).
- En tête : énoncé et **Attendu**, filtres **Toutes / À valider / Validées**, taille des vignettes **2 / 3 / 4 colonnes**.
- Chaque vignette montre l'extrait manuscrit d'une copie (anonymisée par défaut), la lecture IA éventuelle et les boutons de notation.

### 6.2 Notation 1 / 0,5 / 0

| Bouton | Raccourci | Points |
|---|---|---|
| ✓ Juste | `1` | 1 |
| ½ Demi | `2` | 0,5 |
| ✗ Faux | `3` | 0 |

Autres raccourcis : `j` / `↓` suivant, `k` / `↑` précédent, `Espace` zoom, `Maj`+clic sélection multiple, `Échap` fermer / vider. La **sélection multiple** se note d'un coup (✓ ½ ✗), avec **Tout sélectionner** et **Vider**. Le **zoom** permet d'ajouter un **commentaire** (500 caractères), visible dans la mosaïque et dans la visionneuse de copie.

### 6.3 Pré-correction et groupement IA (facultatifs)

1. **Moteur IA** : *Sans IA (correction manuelle)*, **🟢 Ollama local (RGPD)**, **🟡 Albert (DINUM)**, le moteur actif configuré dans `/parametres`, ou les CLI **Claude** / **agy** s'ils sont installés.
2. **🤖 Pré-corriger IA** : l'IA transcrit les réponses non validées et propose un verdict ; une vérification d'équivalence mathématique (SymPy, isolée et limitée dans le temps) compare la transcription à l'attendu.
3. **Groupes IA** : les réponses à transcription identique sont regroupées en pastilles (texte + effectif) ; ✓ ½ ✗ sur une pastille note **tout le groupe**.
4. **Confirmation** : **✓ Confirmer question IA** valide les pré-choix de la question affichée ; **✓ Confirmer tout IA** valide tous les pré-choix en attente de l'évaluation. Vous pouvez corriger n'importe quelle vignette avant ou après.

Seuls les **extraits de réponses isolés** sont envoyés, assemblés en planche-contact anonymisée (`C01`, `C02`…) : ni nom, ni classe, ni établissement.

### 6.4 Rendu des attendus sur les copies annotées

Sur les copies annotées (visionneuse et PDF), l'encadré **« Attendu : … »** affiche les expressions LaTeX rendues proprement (exposants, fractions, racines, symboles) grâce à un rendu léger `matplotlib.mathtext` (`core/math_render.py`), sans compilation `pdflatex`.

---

## 7. Exports Pronote et Éléa / Moodle

Groupe **Exporter** de la barre d'actions de `/correction`.

### 7.1 Pronote

- **📋 Copier Pronote** : copie dans le presse-papiers un tableau `Nom<TAB>Note` dans l'ordre de la liste de classe, prêt à coller dans la colonne de notes Pronote. Les élèves sans copie reçoivent `Abs`, une copie incomplète laisse la note vide, les copies non associées à un élève sont exclues. Si le navigateur refuse l'accès au presse-papiers, un panneau affiche le texte à copier (`Ctrl+A`, `Ctrl+C`).
- **`notes_pronote.csv`** : écrit dans `exports/` du dossier de l'évaluation à chaque scan (état des notes à cet instant). Après correction des réponses courtes, utilisez **Copier Pronote** pour obtenir les notes finales.
- **📑 PDF copies annotées** : un PDF unique (`exports/copies_corrigees_fusionnees.pdf` dans le dossier de l'évaluation) contenant toutes les copies avec leurs cadres de correction, points et réponses attendues, puis **⬇ Télécharger le PDF**. L'interrupteur **Régénérer** recalcule toutes les pages annotées depuis la session.
- Le **corrigé détaillé** (§ 3.6) se dépose également sur Pronote.

### 7.2 Éléa / Moodle

> [!IMPORTANT]
> Utilisez une activité **Devoir** (`/mod/assign/`). Les activités **Test** (quiz) Moodle ne prennent pas en charge le dépôt de **fichiers de feedback PDF** : les copies annotées ne pourraient pas y être rendues aux élèves.

**📦 Export Éléa** ouvre deux possibilités :

**1. Export manuel (CSV de notes + ZIP de copies)**

1. Sur Éléa, dans le Devoir, activez *Feuille d'évaluation hors ligne* et *Fichiers de feedback* (types de feedback), puis téléchargez la **feuille d'évaluation** (CSV).
2. Dans QCM Studio, importez cette feuille puis **Générer CSV + ZIP**.
3. Téléchargez `elea_notes_import.csv` (**⬇ Télécharger CSV notes**) et `elea_copies_feedback.zip` (**⬇ Télécharger ZIP copies**).
4. Sur Éléa : *Importer la feuille d'évaluation* (CSV), puis *Importer plusieurs fichiers de feedback dans un ZIP*.

**2. Synchronisation automatique (Playwright / Chrome)**

- **URL** : cours (`/course/view.php?id=…`), section (`/course/section.php?id=…`) ou devoir existant (`/mod/assign/view.php?id=…`). L'URL par défaut se règle dans `/parametres`.
- Pour un cours ou une section : **Titre du devoir à créer** (obligatoire), **Section** (numéro ou extrait du titre) et **Note max** ; le devoir est créé avec feuille d'évaluation hors ligne et fichiers de feedback.
- Pour un devoir existant : notes et copies PDF annotées y sont déposées directement.
- **Lancer la synchro Éléa** ouvre Chrome (profil persistant : connexion ENT conservée), puis affiche un résumé et **↗ Ouvrir le devoir sur Éléa**.
- Prérequis : le module Python `playwright` et Google Chrome/Chromium ; ils ne font pas partie de `requirements.txt` (sans eux, utilisez l'export manuel).

---

## 8. Suivi longitudinal (`/suivi`)

L'écran agrège les `scores.json` des évaluations corrigées (via l'index `studio.db`, qui ne relit que les évaluations modifiées — [`docs/STUDIO_DB.md`](docs/STUDIO_DB.md)) :

- filtres **Classe** et **Matière**, vues *Notes* et *Compétences* ;
- indicateurs (effectif, moyenne /20, nombre d'évaluations, points d'attention), heatmap élèves × évaluations, fiche élève et évolution ;
- **mode Anonyme** pour le vidéoprojecteur ou le conseil de classe ;
- **⬇ Export CSV** et **🩹 Fiche de remédiation** PDF ciblée sur les compétences fragiles.

---

## 9. Paramètres et moteurs IA (`/parametres`)

### Sans IA par défaut

Sans aucune configuration, QCM Studio fonctionne entièrement : conception, tirage, génération LaTeX, scan OMR, correction manuelle, suivi et exports.

### Cartes de la page

| Carte | Rôle |
|---|---|
| **Apparence & Densité** | thème Clair / Sombre, densité Compact / Confort |
| **Confidentialité & RGPD** | bouton **Couper toute IA distante** |
| **Dossiers & intégrations** | espace de travail (lecture seule), dossier de la banque (`banque_dir`), dossier de cours (génération IA), PDF officiel des automatismes (BO), URL Éléa / Moodle, synchro WebDAV Nuage / Nextcloud |
| **Moteur IA (OpenAI-compatible)** | profils, clés, modèles, test de connexion |
| **Moteurs spécialisés & options avancées** | état d'Ollama, Albert, CLI Claude / agy |
| **Diagnostic de l'environnement** | outils système et bibliothèques Python : *Prêt*, *Manquant* ou *Optionnel* |

### Configurer un moteur IA

| Profil | Point d'accès | Niveau RGPD |
|---|---|---|
| **Ollama** | `http://localhost:11434/v1` | 🟢 local |
| **LM Studio** | `http://localhost:1234/v1` | 🟢 local |
| **Albert (Etalab)** | `https://albert.api.etalab.gouv.fr/v1` | 🟡 hébergement public français |
| **Mistral AI** | `https://api.mistral.ai/v1` | 🟠 cloud UE |
| **OpenAI** | `https://api.openai.com/v1` | 🔴 hors UE |
| **Serveur personnalisé** | URL à saisir | 🔴 non vérifié |

1. Si nécessaire, collez la **clé d'API** puis **Enregistrer** (trousseau système, sinon `~/.config/qcm-studio/secrets.env` en `0600` ; jamais réaffichée).
2. **Tester la connexion** remplit les listes de modèles détectés.
3. Choisissez le **Modèle Conception / Texte** et, facultativement, le **Modèle Vision (copies & noms)** (repli sur le modèle texte).
4. Pour les profils hors UE, cochez l'accusé de lecture puis **Activer** (ou **Mettre à jour**). **Désactiver l'IA** revient au fonctionnement sans IA.

---

## 10. RGPD et sécurité

| Traitement | Où ? |
|---|---|
| Scan OMR, QR codes, notation QCM, copies annotées, exports | **100 % local** |
| Reconnaissance des noms | **strictement locale ou manuelle** (refus côté serveur de tout moteur distant) |
| Réponses courtes vers une IA | extraits **isolés et anonymisés** (planche-contact `C01`…), uniquement si vous lancez la pré-correction avec un moteur distant |
| Génération de questions, corrigé détaillé | contenus pédagogiques uniquement, aucune donnée d'élève |

- **Verrou « local uniquement »** : **Couper toute IA distante** (dans `/parametres` ou le tiroir RGPD) bloque tout appel distant pour toute la durée de la session serveur, jusqu'au redémarrage. Activez-le avant de corriger des copies si vous voulez une garantie stricte.
- **Journal des appels** : le tiroir RGPD liste chaque appel sortant (fournisseur et usage, sans contenu).
- **Serveur local** : écoute sur `127.0.0.1` uniquement, filtrage de l'en-tête `Host`, jeton de session, politique de sécurité du contenu (CSP) stricte.
- **Anonymisation à l'écran** : interrupteur **🙈 Anonyme** en correction, mode anonyme dans le suivi.
- **Fichiers** : dossiers de données en `0700`, configuration et secrets en `0600` (Linux).

---

## 11. Dépannage

| Symptôme | Solution |
|---|---|
| « Déjà en cours d'exécution » sans fenêtre visible | relancez QCM Studio : l'onglet se rouvre. Si un processus est bloqué : `pkill -f "python -u -m web"` puis relancez |
| Interface pas à jour après une mise à jour | rechargement forcé `Ctrl+Shift+R` |
| Erreur LaTeX à l'aperçu ou à la génération | lisez *Erreurs LaTeX* / *Journal de compilation* ; vérifiez la question avec `make lint` |
| Copies « incomplètes » | une page manque : scannez-la en **➕ Ajouter au scan existant** ou rattachez-la dans **🧩 Orphelines** |
| Nombreuses pages orphelines | vérifiez l'impression à 100 % et la qualité du scan (300 dpi, contraste) |
| Ollama ne répond pas | `ollama serve` puis `ollama list` (un modèle doit être installé) |
| Banque ou suivi incohérents avec les fichiers | arrêtez QCM Studio, supprimez `<espace de travail>/studio.db` puis relancez (reconstruction automatique, aucune perte) ; `QCM_STUDIO_DB=0` pour comparer sans index |
| La synchro Éléa échoue (« playwright n'est pas installé ») | installez `playwright` dans `.venv` ou utilisez l'export manuel CSV + ZIP |

Désinstallation Linux (vos données sont conservées) :

```bash
~/.local/share/qcm-studio/app/packaging/linux/uninstall.sh
```
