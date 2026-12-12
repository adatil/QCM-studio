# Banque de démonstration QCM Studio

© 2026 Anthony Datil et contributeurs — CC-BY-SA-4.0

Contenu **100 % original**, rédigé pour QCM Studio : il ne reprend aucune source sous droits (manuels, annales, sujets d'examen publiés). Il sert à découvrir l'application, à tester une installation et à illustrer le format de la banque de questions.

## Contenu
| Fichier | Niveau / matière | Questions | Ce qu'il illustre |
|---|---|---|---|
| `banque/2nde/snt/snt-web.tex` | 2nde SNT | 9 | `question`, `questionmult`, schéma TikZ, extrait Python `\codeSNT`, `\qcmoucourt`, réponse courte |
| `banque/1ere/nsi/nsi-listes.tex` | 1ère NSI | 10 | listes Python (sans slicing ni `.get()`), deux `\codeSNT`, schéma TikZ, réponse courte |
| `banque/2nde/maths/automatismes/maths-automatismes.tex` | 2nde Maths › Automatismes (domaine) | 10 | calcul, repère TikZ, tableau de variations `tkz-tab`, `questionmult`, réponse courte |
| `data/classe-demo.csv` | — | 12 élèves | liste de classe **fictive** (`Élève Démo 01` … `12`) au format `id;nom;prenom` |

Les extraits de code sont dans `banque/<niveau>/<matière>/snippets/`. QCM Studio réécrit `\snippetpath` pour chaque question lors de la génération ; le `\renewcommand{\snippetpath}{1ere/nsi/snippets}` en tête de `nsi-listes.tex` est relatif à la racine de la banque.

Les fichiers respectent `CLAUDE.md` et `scripts/linter.py` : identifiants uniques sans `_`, groupe `\element{…}` identique au nom de fichier, préfixes `snt-` / `nsi-`, pas de `$\clubsuit$` manuel.

```bash
.venv/bin/python scripts/linter.py --banque demo/banque     # contrôle de la banque démo
.venv/bin/pytest tests/test_demo_bank.py                    # lint + CSV + compilation d'un catalogue
```

L'installateur Linux (`packaging/linux/install.sh`) copie `banque/` dans l'espace de travail lorsque celui-ci est vide.

## Licence et attribution
Ce dossier est mis à disposition selon les termes de la licence **Creative Commons Attribution – Partage dans les mêmes conditions 4.0 International** (`CC-BY-SA-4.0`) — texte intégral : [`LICENSE-CC-BY-SA-4.0.txt`](LICENSE-CC-BY-SA-4.0.txt).

En cas de réutilisation (sujet distribué, banque partagée, publication), indiquez :

> Questions issues de la banque de démonstration QCM Studio — © 2026 Anthony Datil et contributeurs — CC-BY-SA-4.0

et diffusez vos versions modifiées de ces questions sous la même licence. Vos propres questions, sujets et corrigés restent votre propriété (voir `NOTICE.md`).

## Données personnelles
Les élèves de `classe-demo.csv` sont fictifs. N'ajoutez **jamais** dans ce dossier (ni ailleurs dans le dépôt) de vraie liste d'élèves, de copie ou de scan.
