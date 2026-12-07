# Manuel d'utilisation — QCM Studio *(compatible syntaxe AMC)*

**QCM Studio** est une application web locale (`127.0.0.1` + LaTeX + moteur OMR intégré) pour concevoir, imprimer, scanner et corriger des évaluations **QCM** et **réponses courtes**, suivre la progression des élèves et exporter les notes vers **Pronote** et **Éléa**.

> [!TIP]
> Pour l'installation sous Linux (Ubuntu 22.04+ / Debian 12+), consultez [`INSTALL_LINUX.md`](INSTALL_LINUX.md). Pour la rédaction de questions LaTeX, consultez [`BANQUE_QUESTIONS.md`](BANQUE_QUESTIONS.md).

---

## Sommaire
1. [Démarrage, espace de travail et navigation](#1-démarrage-espace-de-travail-et-navigation)
2. [Gérer ses classes (`/classes`)](#2-gérer-ses-classes-classes)
3. [Concevoir un sujet (`/conception`)](#3-concevoir-un-sujet-conception)
4. [Scanner et corriger (`/correction`)](#4-scanner-et-corriger-correction)
5. [Suivi longitudinal et remédiation (`/suivi`)](#5-suivi-longitudinal-et-remédiation-suivi)
6. [Paramètres, IA par tâche et RGPD (`/parametres`)](#6-paramètres-ia-par-tâche-et-rgpd-parametres)
7. [Dépannage rapide](#7-dépannage-rapide)

---

## 1. Démarrage, espace de travail et navigation

### Lancer QCM Studio
- Depuis le menu d'applications : cliquez sur **QCM Studio**.
- Ou en terminal :
  ```bash
  qcm-studio              # lance le serveur local et ouvre votre navigateur
  qcm-studio --no-browser # démarre le serveur sans ouvrir d'onglet
  ```
- **2e clic sur l'icône** : si QCM Studio tourne déjà en arrière-plan, relancer **QCM Studio** rouvre directement l'onglet dans votre navigateur.

### Où sont rangés vos fichiers ?
Par défaut, vos données personnelles vivent séparément du code dans **`~/QCM-Studio/`** *(ou le dossier choisi via `QCM_STUDIO_HOME`)* :

| Dossier | Contenu | Droits |
|---|---|---|
| `banque/` | Vos questions `.tex` (`<niveau>/<matière>/<thème>.tex`) et `snippets/` | Lecture/écriture |
| `data/` | Listes d'élèves (`.csv`) et métadonnées de classes | `0700` (propriétaire seul) |
| `evaluations/` | Évaluations générées, `session.json`, `scores.json`, copies annotées | `0700` |
| `scans/` | PDFs de copies scannées | `0700` |
| `exports/` | Catalogues et exports générés | Standard |
| `logs/` | Journaux techniques (sans noms d'élèves ni clés API) | `0700` |

Vos préférences personnelles (hors clés API) sont stockées dans `~/.config/qcm-studio/config.json` (`0600`).

### Raccourcis et barre supérieure
- **`Ctrl+K`** : palette de commandes rapide pour sauter vers n'importe quel écran (*Conception*, *Correction*, *Suivi*, *Classes*, *Paramètres*).
- **Indicateur RGPD permanent** (en haut à droite) : affiche en permanence **`🟢 100 % local`** ou le statut des moteurs distants, avec accès au journal des appels.

### Importer des données depuis un ancien dossier
```bash
qcm-studio --import /chemin/vers/ancien/dossier --merge --dry-run  # aperçu sans écriture
qcm-studio --import /chemin/vers/ancien/dossier --merge            # copie réelle (source intacte)
```
L'import **copie uniquement** (sans rien supprimer dans la source) et exclut automatiquement les cookies Éléa, profils Chrome, `.env` et caches.

---

## 2. Gérer ses classes (`/classes`)

1. **Importer un CSV Pronote** : déposez votre export élève (séparateur `,` ou `;`, UTF-8 ou Windows-1252 détectés automatiquement).
2. **Créer ou modifier une classe** : ajoutez, modifiez ou supprimez des élèves directement dans le tableau, puis enregistrez.
3. Les identifiants d'élèves restent stables pour le suivi longitudinal d'un devoir à l'autre.

---

## 3. Concevoir un sujet (`/conception`)

### Sélection des questions
1. Choisissez la **Classe**, le **Niveau**, la **Matière** et le **Format** :
   - **QCM** : cases à cocher détectées par OMR. Le symbole trèfle ($\clubsuit$) signale une question à choix multiples (`questionmult`).
   - **Réponses courtes** : zone d'écriture manuscrite encadrée. Seules les questions compatibles sont affichées (`\reponsecourte`, `\qcmoucourt`, marqueurs `% short-ok` / `% format:short-only`).
2. **Parcourir la banque** :
   - Questions statiques issues de `banque/<niveau>/<matière>/*.tex`.
   - Générateurs dynamiques (`🎲`) produisant des variantes numériques à la volée.
   - **Loupe / Aperçu** : cliquez sur l'aperçu d'une question pour compiler et visualiser son rendu PDF exact.
3. **Remplir le panier** :
   - Sélection manuelle (avec réordonnancement par glisser/boutons),
   - **Tirage aléatoire** par thèmes,
   - ou **Générateur IA** *(si un moteur texte est configuré dans Paramètres)* pour proposer de nouvelles questions à relire avant ajout.

### Options de mise en page et variantes
- **Format papier** :
  - **A4** (1 ou 2 colonnes) : recommandé pour la majorité des devoirs.
  - **A5 (2-par-page)** : impose 2 pages A5 côte à côte sur A4 paysage avec trait de coupe. *Astuce : si votre sujet dépasse 1 page A5 par élève, passez plutôt en **A4 (2 colonnes)** pour conserver l'économie de papier.*
- **Deux versions (Sujet A / Sujet B)** :
  - En tirage aléatoire statique, QCM Studio met le maximum de questions inédites dans B (et complète au besoin dans un ordre garanti différent).
  - En tirage dynamique (`🎲`), chaque générateur produit des valeurs numériques différentes entre A et B.
  - En sélection manuelle, A et B conservent les mêmes questions dans un ordre mélangé différent.
- **Copies nominatives vs anonymes** :
  - **Nominatives** : nom pré-imprimé + QR code élève (association automatique au scan).
  - **Anonymes** : cadre vierge où l'élève écrit son nom (utile pour des copies réutilisables ou une distribution libre), associé après le scan.

Cliquez sur **Générer** : QCM Studio produit le sujet PDF, le corrigé professeur (`corrige.pdf`), `layout.csv` et `answer_key.json` dans `evaluations/`.

### Corrigé détaillé pour Pronote (IA)
Sous le panneau de génération, le bloc **📘 Corrigé détaillé Pronote (IA)** rédige un corrigé A4 pédagogique (démarche étape par étape) à déposer sur Pronote, distinct du corrigé professeur :
- choisissez l'**évaluation** (celle que vous venez de générer est sélectionnée automatiquement), le **moteur IA**, le **niveau de détail** (standard, approfondi, concis), les encadrés « Méthode / Piège », l'explication des mauvais choix QCM et d'éventuelles consignes ;
- cochez **Enchaîner après « Générer le sujet PDF »** pour lancer le corrigé dès que le sujet est prêt ;
- le PDF (`corrige_detaille_<classe>_<matière>.pdf`) et son `.tex` sont archivés dans le dossier de l'évaluation ; le **code LaTeX reste modifiable** puis recompilable sans relancer l'IA.

🔒 Seuls les énoncés et réponses attendues partent vers l'IA (aucune donnée d'élève) ; les moteurs distants sont refusés en mode « local uniquement ».

---

## 4. Scanner et corriger (`/correction`)

### Étape 1 — Lancer le scan OMR (100 % local)
1. Sélectionnez la **Classe** et l'**Évaluation**, puis choisissez le PDF scanné.
2. Réglez le **Barème** (`mz1`, `proportionnel`, `standard`), l'**Échelle** (`/20` par défaut) et l'option **`OCR noms (Ollama local)`** (pour tenter de lire en local les noms des copies anonymes).
3. **Mode d'insertion** (si une session existe déjà) :
   - **`➕ Ajouter au scan existant`** *(par défaut)* : ajoute uniquement les nouvelles copies/pages (rattrapages, 2e paquet) **sans écraser** vos corrections déjà saisies.
   - **`🔄 Tout réinitialiser`** : repart de zéro après confirmation explicite.
4. Cliquez sur **Lancer le scan OMR**. Les QCM sont notés immédiatement ; les réponses courtes restent en attente pour validation.

### Étape 2 — Vérifier et corriger
- **Doutes QCM** : passez rapidement en revue les cases ambiguës (ratures, cochage léger).
- **Orphelines** : rattachez d'éventuelles pages dont le QR code était illisible à la bonne copie.
- **Associer noms** *(copies anonymes)* :
  - **Strictement local ou manuel (RGPD)** : les noms des élèves ne sont **jamais** envoyés à un service en ligne.
  - Associez manuellement ou lancez la reconnaissance locale (`Banque écriture + OCR local`, `🟢 Ollama vision (local)` ou `🟢 LM Studio`).
  - Chaque association validée enrichit automatiquement la banque d'écriture locale de la classe.
- **Mosaïque réponses courtes** :
  - Affiche toutes les réponses manuscrites regroupées par question (2 ou 4 colonnes, navigation clavier rapide).
  - **Choix du mode dans la barre Moteur IA** :
    - **`Sans IA (correction manuelle)`** : notez directement au clavier/clic.
    - **`🟢 Ollama local (RGPD)`** (100 % local, ex. avec `glm-ocr:latest`) ou tout **moteur IA en ligne configuré** (**Albert**, **Mistral**, **OpenAI / personnalisé**, ou **Claude/agy CLI** si installés) : cliquez sur **🤖 Pré-corriger IA**, ajustez les éventuels désaccords puis validez avec **✓ Confirmer IA**.
    - *RGPD : seules les **réponses courtes isolées** sont envoyées au moteur IA, **sans aucune autre mention** (ni nom, ni prénom, ni classe, ni établissement). La reconnaissance des noms reste **strictement locale ou manuelle**, et l'indicateur RGPD en haut à droite journalise tout appel distant (avec le bouton **Couper toute IA distante** dans Paramètres).*
- **Visionneuse de copie complète** (*Voir* sur une ligne) : inspectez la copie entière, pivotez à 180° si besoin, modifiez une case QCM ou une note courte.

### Étape 3 — Exports et retours aux élèves
- **PDF copies annotées** : génère le PDF complet avec coches, points et commentaires.
- **Absents** : liste les absents et génère si besoin un sujet de rattrapage.
- **Copier Pronote** : copie le tableau prêt à coller dans Pronote (en incluant les absents).
- **Export Éléa** : génère l'archive CSV + ZIP des copies annotées individuelles (ou synchronise directement vers votre cours Éléa).

---

## 5. Suivi longitudinal et remédiation (`/suivi`)

L'écran **Suivi** agrège automatiquement les `scores.json` des évaluations corrigées :
- Filtrez par **classe**, **matière** ou **élève**.
- Consultez les **heatmaps** de notes et de compétences/thèmes, les courbes d'évolution comparées à la moyenne de classe et les alertes douces.
- Activez le **mode Anonyme / Projection** avant d'afficher l'écran en classe.
- Exportez la synthèse en CSV ou générez des **fiches de remédiation PDF** ciblées.

---

## 6. Paramètres, IA par tâche et RGPD (`/parametres`)

### Fonctionnement sans IA par défaut
Sans aucune configuration IA, QCM Studio fonctionne intégralement : génération LaTeX, tirage aléatoire, scan OMR, correction manuelle, suivi et exports Pronote/Éléa.

### Configurer un moteur IA et des modèles par tâche
1. Dans **Moteur IA**, choisissez votre profil :
   - **`🟢 Ollama`** (`http://localhost:11434/v1`) ou **`🟢 LM Studio`** (`http://localhost:1234/v1`) : **100 % local**, aucune donnée ne quitte l'ordinateur.
   - **`🟡 Albert (Etalab)`** (`https://albert.api.etalab.gouv.fr/v1`) : hébergement public français (DINUM) — utilisable pour la **conception** et les **réponses courtes isolées** (sans aucune autre mention) ; les noms d'élèves restent strictement locaux.
   - **`🟠 Mistral`** : Cloud UE — utilisable pour la **conception** et les **réponses courtes isolées** (sans aucune autre mention) ; **interdit** pour les noms d'élèves.
   - **`🔴 OpenAI / Serveur personnalisé`** : hors UE (ou non vérifié) — utilisable pour la **conception** et les **réponses courtes isolées** (sans aucune autre mention, après acceptation dans Paramètres) ; **strictement interdit** pour les noms d'élèves.
2. Si le profil demande une clé API, collez-la et cliquez sur **Enregistrer** (stockée dans le trousseau système `keyring`, ou repli sur `~/.config/qcm-studio/secrets.env` en `0600` ; jamais réaffichée en clair).
3. Cliquez sur **Tester la connexion** : les deux menus déroulants se remplissent avec les modèles exposés par l'API :
   - **Modèle Conception / Texte** : génération de questions, corrigés détaillés, remédiations.
   - **Modèle Vision (copies & noms, optionnel)** : pré-correction des réponses courtes et OCR des noms (repli automatique sur le modèle texte si laissé vide).
4. Cliquez sur **Activer** (ou **Mettre à jour**).

> [!IMPORTANT]
> Le bouton **Couper toute IA distante** en haut de `/parametres` bloque immédiatement tout appel réseau hors localhost (utile avant de corriger des copies).

### Dossiers & intégrations
Dans la carte **Dossiers & intégrations**, vous pouvez personnaliser votre dossier de cours (`courses_dir`), le chemin du PDF officiel du BO et l'URL par défaut de votre plateforme Éléa.

---

## 7. Dépannage rapide

- **« Déjà en cours d'exécution » alors qu'aucune fenêtre n'est visible** :
  - Cliquez à nouveau sur **QCM Studio** : si le serveur répond, le navigateur s'ouvre directement.
  - Si un ancien processus est bloqué : `pkill -f "python -u -m web"` puis relancez `qcm-studio`.
- **Interface web non mise à jour après une mise à jour du code** : forcez le rechargement dans le navigateur avec `Ctrl+Shift+R`.
- **Ollama ne répond pas dans Paramètres** : vérifiez qu'Ollama est démarré (`ollama serve`) et qu'un modèle est installé (`ollama list`).
- **Désinstaller QCM Studio sans perdre ses données** :
  ```bash
  ~/.local/share/qcm-studio/app/packaging/linux/uninstall.sh
  ```
  *(Vos dossiers `~/QCM-Studio/` et `~/.config/qcm-studio/` sont toujours conservés.)*
