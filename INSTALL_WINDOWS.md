# Installer QCM Studio sous Windows

Deux façons d'utiliser **QCM Studio** sous Windows 10/11 :

- le **pack portable** (recommandé) : **sans droits administrateur**, **sans ligne de commande**, et **sans modifier** un éventuel Python ou LaTeX déjà présent ;
- l'**installation depuis les sources**, pour les contributeurs (§ 6).

L'utilisation de l'interface est décrite dans le [manuel](MANUEL.md).

## 1. Quelle archive télécharger ?

Rendez-vous sur l'onglet **Releases** du dépôt GitHub et choisissez l'archive adaptée :

| Archive | Taille env. | Pour qui ? |
|---|---|---|
| **`QCM-Studio-vX.Y.Z-Windows-complet-autoextract.exe`** *(recommandé)* | ~240 Mo | **Clé en main & extraction rapide** (quelques secondes) : Python, toutes les bibliothèques et **TinyTeX** pré-équipé. Fonctionne **hors ligne** et sur un PC de lycée verrouillé. Existe aussi en `.zip` (`…-Windows-complet.zip`, ~340 Mo). |
| **`QCM-Studio-vX.Y.Z-Windows-leger.zip`** | ~230 Mo | Si vous disposez déjà d'une installation complète **TeX Live** ou **MiKTeX** (`pdflatex` dans le `PATH`). |

Un fichier `SHA256SUMS.txt` accompagne les archives pour vérifier leur intégrité.

## 2. Démarrage (2 clics)

1. **Décompressez** l'archive (de préférence avec l'`.exe` auto-extractible, beaucoup plus rapide que l'Explorateur Windows) sur le **disque local**, idéalement dans **`%LOCALAPPDATA%\QCM-Studio`** (`C:\Users\<vous>\AppData\Local\QCM-Studio`, accessible sans droits administrateur).
   > **À éviter** : un **lecteur réseau** (`P:\`, `U:\`, `H:\`) ou un dossier synchronisé par **OneDrive** (*Bureau*, *Documents*) : la lecture/synchronisation de milliers de fichiers Python/LaTeX ralentit fortement le démarrage et les compilations (le lanceur affiche un conseil dans ce cas). Vos **données** peuvent en revanche rester ailleurs (§ 3).
   > Si vous utilisez un `.zip`, ne lancez pas `QCM-Studio.bat` depuis l'aperçu du ZIP sans l'avoir extrait.
2. Double-cliquez sur **`QCM-Studio.bat`**.
   - Au premier lancement, Windows SmartScreen peut afficher *« Windows a protégé votre ordinateur »* : cliquez sur **Informations complémentaires** puis **Exécuter quand même**.
   - Au premier lancement, QCM Studio initialise le dossier `workspace\` (banque de questions et classe de démonstration) puis ouvre votre navigateur sur `http://127.0.0.1:…`.
3. Laissez la fenêtre noire ouverte pendant que vous travaillez : la fermer arrête QCM Studio proprement. Double-cliquer une 2ᵉ fois sur `QCM-Studio.bat` rouvre simplement l'onglet du navigateur.

Le serveur n'écoute que sur `127.0.0.1` : il n'est pas accessible depuis le réseau. L'adresse ouverte contient un jeton de session : ne la partagez pas.

## 3. Où sont mes données ?

Grâce au fichier marqueur `PORTABLE` à la racine du dossier extrait, **tout reste dans le dossier `QCM-Studio\`** :

| Dossier | Contenu |
|---|---|
| `app\` | code de l'application (ne pas modifier) |
| `python\`, `tinytex\` | Python et LaTeX embarqués (`tinytex\` uniquement dans l'archive *complet*) |
| `workspace\banque\` | vos banques de questions `.tex` |
| `workspace\data\` | vos listes d'élèves (CSV Pronote) |
| `workspace\evaluations\` | vos sujets, scans, corrections et exports |
| `config\` | vos préférences (`config.json`) ; les clés d'API vont dans le Gestionnaire d'identifiants Windows (repli : `config\secrets.env`) |
| `cache\` | fichiers temporaires |

Vous pouvez sauvegarder le dossier `QCM-Studio\` entier sur une clé USB ou un disque externe, ou synchroniser uniquement votre banque de questions avec **Nuage / Nextcloud** via le bouton **☁️ Synchro** de `/banque` (réglé dans **Paramètres → Dossiers & intégrations**, sans installer de client Nextcloud sur un PC de lycée).

**Garder ses données sur un lecteur réseau** : laissez l'application sur `C:\` et indiquez l'emplacement de l'espace de travail dans `config\config.json` (les barres obliques inverses sont doublées en JSON) :

```json
{
  "workspace": "P:\\QCM-Studio"
}
```

La variable d'environnement `QCM_STUDIO_HOME` a le même effet et reste prioritaire. L'espace de travail effectif est affiché (en lecture seule) dans **Paramètres → Dossiers & intégrations**.

## 4. Vous avez déjà TeX Live ou MiKTeX ?

- Le pack portable est **100 % isolé** : il ne touche ni au `PATH`, ni au registre, ni à votre installation LaTeX/Python existante (`PYTHONNOUSERSITE=1`).
- Avec le pack **complet**, pour utiliser votre propre `pdflatex` système (par exemple pour des paquets comme `profcollege` ou `chemfig`), ajoutez dans `config\config.json` :
  ```json
  {
    "prefer_system_latex": true
  }
  ```
  (ou utilisez directement l'archive **`Windows-leger.zip`**).

## 5. Dépannage

| Symptôme | Solution |
|---|---|
| `[ERREUR] Python embarque introuvable` | l'archive n'a pas été entièrement extraite : refaites *Extraire tout…* |
| Démarrage très lent | l'application est sur un lecteur réseau : déplacez-la dans `%LOCALAPPDATA%\QCM-Studio` |
| Erreur LaTeX avec l'archive *léger* | vérifiez que `pdflatex` est dans le `PATH` (TeX Live ou MiKTeX à jour) ou passez à l'archive *complet* |
| Le navigateur ne s'ouvre pas | copiez l'adresse `http://127.0.0.1:…/auth?token=…` affichée dans la fenêtre noire |
| Synchronisation Éléa automatique indisponible | elle requiert `playwright` et Chrome ; utilisez l'export manuel CSV + ZIP (voir le manuel, § 7.2) |

## 6. Installation depuis les sources (contributeurs)

Prérequis : Python **3.14**, une distribution LaTeX (TeX Live ou MiKTeX) avec `pdflatex` dans le `PATH`, Git et, de préférence, [`uv`](https://docs.astral.sh/uv/).

```powershell
git clone <url-du-dépôt> QCM-Studio
cd QCM-Studio
uv venv --python 3.14 .venv
uv pip install --python .venv\Scripts\python.exe -r requirements-dev.txt
.venv\Scripts\python.exe -m web              # options : --port 8765, --no-browser
```

Tests et qualité (équivalents de `make test`, `make lint`, `make ruff` sous Linux) :

```powershell
.venv\Scripts\python.exe -m pytest -q
.venv\Scripts\python.exe scripts\linter.py --banque demo\banque
.venv\Scripts\ruff.exe check .
```

Les scripts `run_web.sh` / `run.sh` et le `Makefile` visent Linux ; sous Windows, appelez directement les commandes ci-dessus. Le pack portable est produit par le workflow GitHub Actions `.github/workflows/build-windows-portable.yml` (lanceur `packaging/windows/QCM-Studio.bat`, test fumée `packaging/windows/smoke_test.py`).
