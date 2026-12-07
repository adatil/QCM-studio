# Contribuer à QCM Studio

Merci de votre intérêt ! Ce guide résume les règles du projet ; les conventions détaillées sont dans [`CLAUDE.md`](CLAUDE.md) et [`AGENTS.md`](AGENTS.md).

## ⛔ Données d'élèves : interdiction absolue
QCM Studio traite des données personnelles de mineurs (RGPD). **Ne joignez jamais**, ni dans une issue, ni dans une *pull request*, ni dans un commit, ni dans un message :
- des **copies** d'élèves, des **scans** ou des photos de copies (PDF, images) ;
- des **listes d'élèves** (`students*.csv`, exports Pronote/Siècle/Éléa, `data/`) ;
- des **résultats ou notes**, des dossiers `evaluations/`, `projets/`, `scans/`, `logs/` ;
- vos fichiers `.env`, `config.json`, `secrets.env` ou toute clé d'API.

Pour illustrer un problème, utilisez la classe fictive [`demo/data/classe-demo.csv`](demo/data/classe-demo.csv) et la banque [`demo/banque/`](demo/banque/), ou un sujet vierge généré avec elles. Masquez noms et visages sur toute capture d'écran. Toute pièce jointe contenant des données réelles sera supprimée.

## Avant de proposer une modification
1. Depuis la racine du dépôt : `make lint` (banque de questions) et `make test` (suite de tests).
2. `.venv/bin/ruff check .` pour le style Python.
3. Vérifiez `git status` : aucun fichier de données ni secret ne doit apparaître.
4. Messages de commit clairs : `feat:`, `fix:`, `refactor:`, `docs:`, `test:`…

Règles techniques à respecter :
- **Interface web** : CSP stricte — aucun `<script>` ni `<style>` inline, aucun attribut `style=` dans `web/templates/`.
- **Sécurité / RGPD** : conserver la confirmation RGPD avant tout envoi vers une IA en ligne, l'isolation/timeout de `_to_sympy_expr`, et ne jamais réintroduire `--dangerously-skip-permissions`.
- **Tests** : toujours dans des dossiers temporaires (`tmp_path`), jamais sur `data/` ou `evaluations/`.
- **Questions** (`.tex`) : identifiants uniques sans `_`, `\element{<nom_du_fichier>}{…}`, préfixes de matière (`snt-`, `nsi-`), contraintes de programme décrites dans `CLAUDE.md`.

## Licences des contributions
En contribuant, vous acceptez que votre apport soit diffusé sous la licence du fichier concerné (voir [`NOTICE.md`](NOTICE.md)) :
- code (Python, web, scripts) : `AGPL-3.0-or-later` — ajoutez `# SPDX-License-Identifier: AGPL-3.0-or-later` en tête des nouveaux fichiers Python (`tools/add_spdx_headers.py --apply`) ;
- `core/qcm_engine.sty` : `LPPL-1.3c` ;
- banque `demo/` : `CC-BY-SA-4.0`.

Ne proposez que du contenu dont vous êtes l'auteur ou dont la licence est compatible. **Aucune question copiée** depuis un manuel, des annales ou un sujet sous droits, et aucun code issu d'Auto Multiple Choice (GPL-2.0-or-later) dans `core/qcm_engine.sty`.
