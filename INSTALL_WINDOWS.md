# Installer QCM Studio sous Windows (pack portable autonome)

Ce guide permet d'utiliser **QCM Studio** sur n'importe quel PC Windows 10/11 — **sans droits administrateur**, **sans ligne de commande**, et **sans modifier** un éventuel Python ou LaTeX déjà présent sur l'ordinateur.

## 1. Quelle archive télécharger ?

Rendez-vous sur l'onglet **Releases** du dépôt GitHub (`QCM-studio`) et choisissez l'archive adaptée :

| Archive | Taille env. | Pour qui ? |
|---|---|---|
| **`QCM-Studio-vX.Y.Z-Windows-complet.zip`** *(recommandé)* | ~250 Mo | **Clé en main** : inclut Python, toutes les bibliothèques et **TinyTeX** pré-équipé. Fonctionne même **hors-ligne** ou sur un PC de lycée verrouillé. |
| **`QCM-Studio-vX.Y.Z-Windows-leger.zip`** | ~90 Mo | Si vous disposez déjà d'une installation complète **TeX Live** ou **MiKTeX** (`pdflatex` dans le `PATH`). |

## 2. Démarrage (2 clics)

1. **Décompressez** entièrement le fichier `.zip` (clic droit → *Extraire tout…*) sur le **disque local** — par exemple dans **`%LOCALAPPDATA%\QCM-Studio`** (`C:\Users\<vous>\AppData\Local\QCM-Studio`, accessible **sans droits administrateur**).
   > **Important sur les PC de lycée** : évitez de décompresser l'application sur un **lecteur réseau** (`P:\`, `U:\`, `H:\`, `Mes Documents` redirigé) — la lecture de milliers de fichiers Python/LaTeX à travers le réseau est 10 à 30× plus lente. Si vous voulez que vos données (banques, copies, évaluations) restent sur `P:\`, laissez l'application sur `C:\` et indiquez simplement votre dossier `P:\QCM-Studio` dans **Paramètres → Espace de travail**.
   > Ne lancez pas `QCM-Studio.bat` directement depuis l'aperçu du ZIP sans l'avoir extrait.
2. Double-cliquez sur **`QCM-Studio.bat`**.
   - Au premier lancement, Windows SmartScreen peut afficher *« Windows a protégé votre ordinateur »* : cliquez sur **Informations complémentaires** puis **Exécuter quand même**.
   - QCM Studio initialise automatiquement le dossier `workspace\` (avec la banque de questions et une classe démo) et ouvre votre navigateur sur `http://127.0.0.1:...`.
3. Laissez la fenêtre noire ouverte pendant que vous travaillez (la fermer arrête QCM Studio proprement). Si vous double-cliquez une 2e fois sur `QCM-Studio.bat`, QCM Studio rouvre simplement l'onglet du navigateur.

## 3. Où sont mes données ?

Grâce au fichier marqueur `PORTABLE` présent à la racine du dossier extrait, **tout reste dans le dossier `QCM-Studio\`** :

- `workspace\banque\` — vos banques de questions `.tex`
- `workspace\data\` — vos listes d'élèves (CSV Pronote)
- `workspace\evaluations\` — vos sujets, scans et corrections
- `config\` — vos préférences et clés API (chiffrées via le Gestionnaire d'identifiants Windows)

Vous pouvez copier ou sauvegarder le dossier `QCM-Studio\` entier sur une clé USB ou un disque externe.

## 4. Vous avez déjà TeX Live ou MiKTeX ?

- Le pack portable est **100 % isolé** : il ne touche ni au `PATH`, ni au registre, ni à votre installation LaTeX/Python existante.
- Si vous utilisez le pack **complet** mais souhaitez utiliser votre propre `pdflatex` système (par exemple pour profiter de paquets comme `profcollege` ou `chemfig`), ajoutez dans `config\config.json` :
  ```json
  {
    "prefer_system_latex": true
  }
  ```
  (ou utilisez directement l'archive **`Windows-leger.zip`**).
