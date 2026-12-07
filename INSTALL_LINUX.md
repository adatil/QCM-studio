# Installer QCM Studio sous Linux (Ubuntu 22.04+ / Debian 12+)

Ce guide s'adresse à un·e collègue qui souhaite installer **QCM Studio** sur son ordinateur
personnel ou professionnel. L'installation se fait **sans droits administrateur** pour
l'application elle-même : seuls les paquets système (LaTeX, poppler…) demandent `sudo`, et le
script vous montre la commande exacte avant de l'exécuter.

## 1. Prérequis

| Élément | Paquets apt | Rôle |
|---|---|---|
| Outils de base | `make python3 xdg-utils curl` | compilation, ouverture des PDF |
| LaTeX | `texlive-latex-base texlive-latex-recommended texlive-latex-extra texlive-pictures texlive-lang-french` | sujets et corrigés (moteur `qcm_engine.sty` inclus) |
| PDF → image | `poppler-utils` | aperçus (`pdftoppm`) |
| QR codes | `libzbar0` | lecture des copies scannées |
| OCR | `tesseract-ocr tesseract-ocr-fra` | reconnaissance des noms |

Installation groupée (facultative : `install.sh` vous la propose lui-même) :

```bash
sudo apt install make python3 xdg-utils curl poppler-utils libzbar0 \
  tesseract-ocr tesseract-ocr-fra \
  texlive-latex-base texlive-latex-recommended texlive-latex-extra \
  texlive-pictures texlive-lang-french
```

Le script vérifie ensuite, via `kpsewhich`, la présence des fichiers LaTeX utilisés
(`tikz.sty`, `tkz-tab.sty`, `csvsimple.sty`, `multicol.sty`, `listings.sty`, `french.ldf`,
`amsmath.sty`, `amssymb.sty`, `geometry.sty`, `enumitem.sty`, `xcolor.sty`, `xstring.sty`,
`setspace.sty`, `etoolbox.sty`) et liste clairement ceux qui manquent.

Python 3.14 n'a **pas** besoin d'être installé sur le système : il est fourni par
[`uv`](https://docs.astral.sh/uv/) dans un environnement isolé.

## 2. Installation (une commande)

Depuis le dossier du dépôt (clone Git ou archive décompressée) :

```bash
./packaging/linux/install.sh
```

Le script :

1. refuse de s'exécuter en root (ne le lancez **pas** avec `sudo`) ;
2. vérifie la distribution (avertissement seulement si elle n'est pas Ubuntu ≥ 22.04 / Debian ≥ 12) ;
3. affiche la commande `sudo apt install …` pour les dépendances manquantes et demande confirmation ;
4. installe `uv` s'il est absent (version épinglée, **empreinte SHA-256 vérifiée**, jamais de
   `curl | sh`), puis Python 3.14 et les dépendances de `requirements.txt` ;
5. copie le code (sans aucune donnée personnelle) dans `~/.local/share/qcm-studio/app/` ;
6. crée l'espace de travail `~/QCM-Studio/` (`banque/`, `evaluations/`, `data/`, `exports/`,
   `scans/`, `logs/`) ; `data/`, `scans/`, `evaluations/` et `logs/` ne sont lisibles que par vous (`0700`) ;
7. ajoute **QCM Studio** au menu des applications (catégorie Éducation) et la commande `qcm-studio` ;
8. vérifie que l'application se charge et affiche un résumé.

Options utiles :

| Option | Effet |
|---|---|
| `--yes` | accepte automatiquement les confirmations (dont `apt`) |
| `--skip-apt` | n'installe aucun paquet système (affiche seulement la commande) |
| `--skip-uv` | ne (re)crée pas l'environnement Python |
| `--dev` | poste de développement : le lanceur pointe vers le dépôt au lieu d'une copie |

Pour placer l'espace de travail ailleurs (clé USB chiffrée, partition de données…) :

```bash
QCM_STUDIO_HOME=/chemin/vers/QCM-Studio ./packaging/linux/install.sh
```

Le chemin est mémorisé dans le lanceur du menu.

> **uv non installé ?** Si `uv` est absent, le script ne le télécharge que si son empreinte
> SHA-256 est épinglée (variables `UV_SHA256_*` en tête de `install.sh`, ou
> `QCM_UV_SHA256_X86_64=<empreinte>` en variable d'environnement). Sinon, installez `uv`
> vous-même (voir la documentation officielle) puis relancez le script.

Pour mettre à jour, récupérez la nouvelle version du dépôt et relancez `install.sh` :
le code est remplacé, l'environnement Python est réutilisé, vos données ne sont pas touchées.

## 3. Lancement

- **Menu des applications** → *QCM Studio* : démarre le serveur local et ouvre le navigateur.
- **Terminal** :

  ```bash
  qcm-studio                # interface web (http://127.0.0.1:<port>/…)
  qcm-studio --port 8765    # port fixe (ou variable QCM_STUDIO_PORT)
  qcm-studio --no-browser   # n'ouvre pas le navigateur (l'URL est affichée)
  ```

  L'ancienne interface Tkinter (`qcm-studio --tk`) a été retirée : l'option est refusée avec un message explicite.

Le serveur n'écoute **que** sur `127.0.0.1` : il n'est pas accessible depuis le réseau.
L'adresse contient un jeton de session : ne la partagez pas. Un seul lancement à la fois
est autorisé (verrou `~/.cache/qcm-studio/.qcm_studio.lock`). Pour arrêter le serveur lancé
depuis un terminal : `Ctrl+C`.

## 4. Intelligence artificielle : désactivée par défaut

QCM Studio fonctionne **entièrement sans IA** : conception des sujets, impression, lecture
optique et correction des QCM restent locales. Aucune clé d'API n'est configurée à
l'installation. Si vous activez un service d'IA en ligne (page *Paramètres*), un avertissement
RGPD vous rappelle que des extraits de copies peuvent être envoyés à un tiers ; les clés sont
stockées dans le trousseau du système (ou, à défaut, dans `~/.config/qcm-studio/secrets.env`
en `0600`).

## 5. Désinstallation (sans perte de données)

```bash
~/.local/share/qcm-studio/app/packaging/linux/uninstall.sh
# ou, depuis le dépôt : ./packaging/linux/uninstall.sh
```

Sont supprimés : `~/.local/share/qcm-studio/` (code, Python, uv privés), le lanceur du menu,
l'icône, la commande `qcm-studio` et `~/.cache/qcm-studio/`.

**Votre espace de travail `~/QCM-Studio/` (ou `$QCM_STUDIO_HOME`) n'est jamais supprimé** :
banque de questions, listes d'élèves, évaluations et scans sont conservés. Le script rappelle
son emplacement ; supprimez-le vous-même seulement si vous n'en avez plus besoin (il contient
des données d'élèves). Les préférences `~/.config/qcm-studio/` sont également conservées.

## 6. Dépannage

| Symptôme | Solution |
|---|---|
| « déjà en cours d'exécution » | une instance tourne déjà : fermez-la (`Ctrl+C` ou fermeture du terminal / de la fenêtre). Après un plantage, le verrou `flock` se libère tout seul |
| Pas d'icône dans le menu | déconnectez-vous / reconnectez-vous |
| `qcm-studio : commande introuvable` | `~/.local/bin` n'est pas dans le `PATH` : reconnectez-vous |
| Erreur LaTeX `File 'xxx.sty' not found` | relancez `install.sh` : il liste les paquets apt manquants |
| Lecture des QR codes impossible | `sudo apt install libzbar0` |
