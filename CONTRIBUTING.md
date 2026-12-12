# Contribuer à QCM Studio

Merci de votre intérêt ! Ce guide résume les règles du projet. L'architecture technique est décrite dans [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) ; les conventions détaillées (banque de questions, contraintes de programme) sont dans [`CLAUDE.md`](CLAUDE.md), [`AGENTS.md`](AGENTS.md) et [`BANQUE_QUESTIONS.md`](BANQUE_QUESTIONS.md).

## ⛔ Données d'élèves : interdiction absolue

QCM Studio traite des données personnelles de mineurs (RGPD). **Ne joignez jamais**, ni dans une issue, ni dans une *pull request*, ni dans un commit, ni dans un message :

- des **copies** d'élèves, des **scans** ou des photos de copies (PDF, images) ;
- des **listes d'élèves** (`students*.csv`, exports Pronote/Siècle/Éléa, `data/`) ;
- des **résultats ou notes**, des dossiers `evaluations/`, `projets/`, `scans/`, `logs/`, `scratch/` ;
- vos fichiers `.env`, `config.json`, `secrets.env` ou toute clé d'API.

Pour illustrer un problème, utilisez la classe fictive [`demo/data/classe-demo.csv`](demo/data/classe-demo.csv) et la banque [`demo/banque/`](demo/banque/), ou un sujet vierge généré avec elles. Masquez noms et visages sur toute capture d'écran. Toute pièce jointe contenant des données réelles sera supprimée.

## Préparer son poste

Linux (détails : [`INSTALL_LINUX.md`](INSTALL_LINUX.md), § 4) :

```bash
uv venv --python 3.14 .venv
uv pip install --python .venv/bin/python -r requirements-dev.txt   # requirements.txt + pytest + ruff
./run_web.sh --port 8765              # interface sur http://127.0.0.1:8765 (ou ./run.sh)
```

Windows : voir [`INSTALL_WINDOWS.md`](INSTALL_WINDOWS.md), § 6.

## Avant de proposer une modification

Depuis la racine du dépôt :

| Commande | Vérifie |
|---|---|
| `make lint` | banque de questions (`scripts/linter.py`) |
| `make test` | suite de tests (`scripts/run_tests.py` : pytest si installé, sinon unittest) |
| `make ruff` | style et erreurs Python (configuration dans `pyproject.toml`) |

Équivalents directs : `.venv/bin/python -m pytest -q`, `.venv/bin/ruff check .`, `.venv/bin/python scripts/linter.py --banque demo/banque` (la banque réelle n'est pas dans le dépôt : elle vit dans l'espace de travail, `<workspace>/banque`). La CI GitHub (`.github/workflows/tests.yml`) exécute ces trois contrôles sous Python 3.14.

Puis :

1. Vérifiez `git status` : aucun fichier de données ni secret ne doit apparaître.
2. Messages de commit clairs : `feat:`, `fix:`, `refactor:`, `docs:`, `test:`…
3. Mettez à jour la documentation concernée ([`MANUEL.md`](MANUEL.md) pour l'interface, [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) pour la structure).

## Règles techniques

- **Interface web** : CSP stricte (`script-src 'self'`, `style-src 'self'`) — aucun `<script>` ni `<style>` inline, aucun attribut `style=`, aucun gestionnaire `on…=` dans `web/templates/`. Les composants utilisent la **build CSP d'Alpine.js** : expressions simples dans les attributs, logique dans `Alpine.data(...)` (`web/static/js/`).
- **Logique métier** dans `core/` (sans dépendance à FastAPI) ; `web/services/` valide les entrées et adapte ; `web/routers/` ne fait que du HTTP.
- **Tâches longues** (compilation, scan, IA) : via `JobManager` (`web/jobs.py`), jamais dans la requête HTTP.
- **Sécurité / RGPD** : conserver la confirmation RGPD et le verrou « local uniquement » avant tout envoi vers une IA en ligne, la reconnaissance des noms strictement locale, l'isolation/timeout de `_to_sympy_expr`, et ne jamais réintroduire `--dangerously-skip-permissions`.
- **Tests** : toujours dans des dossiers temporaires (`tmp_path`, `tempfile`), jamais sur `data/` ou `evaluations/`. `tests/conftest.py` isole déjà la configuration utilisateur et les secrets.
- **Interface Tkinter** : supprimée, ne pas la réintroduire.
- **Questions** (`.tex`) : identifiants uniques sans `_`, `\element{<nom_du_fichier>}{…}`, préfixes de matière (`snt-`, `nsi-`), contraintes de programme décrites dans [`BANQUE_QUESTIONS.md`](BANQUE_QUESTIONS.md).

## Licences des contributions

En contribuant, vous acceptez que votre apport soit diffusé sous la licence du fichier concerné (voir [`NOTICE.md`](NOTICE.md)) :

- code (Python, web, scripts) : `AGPL-3.0-or-later` — ajoutez `# SPDX-License-Identifier: AGPL-3.0-or-later` en tête des nouveaux fichiers Python (`.venv/bin/python tools/add_spdx_headers.py --apply`) ;
- `core/qcm_engine.sty` : `LPPL-1.3c` ;
- banque `demo/` : `CC-BY-SA-4.0`.

Ne proposez que du contenu dont vous êtes l'auteur ou dont la licence est compatible. **Aucune question copiée** depuis un manuel, des annales ou un sujet sous droits, et aucun code issu d'Auto Multiple Choice (GPL-2.0-or-later) dans `core/qcm_engine.sty`.
