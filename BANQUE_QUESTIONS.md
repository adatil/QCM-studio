# Guide : écrire la banque de questions

Ce guide explique comment créer des thèmes et des questions LaTeX pour **QCM Studio**, afin qu'ils apparaissent automatiquement dans l'écran **Conception** (`/conception`). La syntaxe des questions est compatible avec celle d'Auto Multiple Choice (`question`, `questionmult`, `choices`, `\element`), interprétée par le moteur `core/qcm_engine.sty`.

> Exemples complets et commentés : la banque de démonstration [`demo/banque/`](demo/banque/) (voir [`demo/README.md`](demo/README.md)).

---

## 1. Où ranger les fichiers ?

La banque suit l'arborescence `<niveau>/<matière>/[<domaine>/]<thème>.tex` :

```text
banque/                       ← ~/QCM-Studio/banque (dépôt Git privé, source unique)
├── 2nde/
│   ├── maths/
│   │   ├── vecteurs.tex
│   │   └── automatismes/     ← domaine (sous-catégorie) des maths, pas une matière
│   │       └── calcul-numerique.tex
│   └── snt/
│       ├── snt-web.tex       ← un fichier = un thème
│       └── snippets/         ← extraits de code Python (\codeSNT)
└── 1ere/
    └── nsi/
        ├── nsi-listes.tex
        └── snippets/
```

- **Mode installé** : `~/QCM-Studio/banque/` (ou `$QCM_STUDIO_HOME/banque/`, `workspace\banque\` en pack Windows).
- **Une seule source de vérité** : la banque réelle vit **uniquement** dans l'espace de travail ; le dépôt applicatif ne contient que `demo/banque/` et les fixtures de tests. Versionnez votre banque comme un dépôt Git local privé (`git init` dans `banque/`, jamais de `git push` public).
- **Mode historique / développement** (dépôt contenant `data/`, sans espace de travail configuré) : banque de démo `demo/banque/`. Un avertissement est journalisé si ce mode est actif alors qu'un espace de travail (`config.json` → `workspace`, ou `~/QCM-Studio`) existe.

Les dossiers de niveau et de matière sont détectés automatiquement (le dossier `snippets/` est ignoré). Après ajout ou modification, rechargez la page **Conception**.

**Domaines.** Un sous-dossier d'une matière est un *domaine* de cette matière : ses thèmes apparaissent dans la matière (regroupés sous l'intitulé du domaine dans **Conception**). Les **automatismes** sont un domaine des **mathématiques** : rangez-les dans `<niveau>/maths/automatismes/`, pas dans un dossier `<niveau>/automatismes/`. Quand tous les thèmes d'un sujet viennent de ce domaine, le sujet s'intitule « Mathématiques — Épreuve d'Automatismes » et, en réponses courtes, porte la mention « Calculatrice interdite ». Une ancienne banque se migre avec `python tools/migrate_automatismes_domain.py` (simulation), puis `--apply`.

---

## 2. Règles de nommage (vérifiées par le linter)

| Règle | Exemple correct | À éviter |
|---|---|---|
| Nom de fichier sans espace ni `_` | `antiquite-egypte.tex` | `antiquité egypte.tex`, `antiquite_egypte.tex` |
| Groupe `\element{…}` **identique** au nom du fichier (sans `.tex`) | `nsi-listes.tex` → `\element{nsi-listes}{…}` | `\element{listes}{…}` |
| Préfixe de matière pour les thèmes partagés | `snt-web.tex`, `nsi-web.tex` | `web.tex` dans deux matières |
| Le nom de groupe ne se termine pas par un chiffre | `maths-chap-a` | `maths-chap1` (erreur « Missing number ») |
| Identifiant de question **unique dans toute la banque**, sans `_` | `h-egypte-01` | `h_egypte_01` |
| Pas de `$\clubsuit$` manuel | — | le trèfle des `questionmult` est ajouté automatiquement |

---

## 3. Structure d'une question

**Règle d'or de mise en page** : `\begin{question}` (ou `questionmult`) commence **sur une nouvelle ligne** après `\element{…}{`, sinon la question peut déborder en mode deux colonnes.

### Question à réponse unique

```latex
\element{h-egypte}{
  \begin{question}{h-egypte-01}
    Quel fleuve traverse l'Égypte ?
    \begin{choices}
      \correctchoice{Le Nil}
      \wrongchoice{Le Rhin}
      \wrongchoice{L'Amazone}
      \wrongchoice{Le Mississippi}
    \end{choices}
  \end{question}}
```

### Question à réponses multiples

```latex
\element{h-revolution}{
  \begin{questionmult}{h-revolution-01}
    Quels mots composent la devise de la République française ?
    \begin{choices}
      \correctchoice{Liberté}
      \correctchoice{Égalité}
      \correctchoice{Fraternité}
      \wrongchoice{Solidarité}
    \end{choices}
  \end{questionmult}}
```

Le barème (tout ou rien `mz1`, proportionnel ou standard) se choisit au moment du scan, pas dans le fichier. Variante horizontale : `choiceshoriz` (alias `reponses` / `reponseshoriz`, `\bonne` / `\mauvaise`).

---

## 4. Réponses courtes

Une évaluation se génère soit au format **QCM**, soit au format **Réponses courtes** (cadre manuscrit corrigé dans la mosaïque). Une question peut servir aux deux.

### Question uniquement à réponse courte

```latex
\element{snt-web}{
  \begin{question}{demo-snt-web-09}
    % format:short-only
    Donner le sigle du langage qui décrit la structure et le contenu d'une page web.
    \reponsecourte{HTML}
  \end{question}}
```

`\reponsecourte[hauteur]{attendu}` dessine le cadre de réponse ; l'*attendu* (texte ou LaTeX, ex. `$\frac{3}{4}$`) est affiché au correcteur et rendu sur les copies annotées. La hauteur est facultative.

### Question QCM **ou** réponse courte

```latex
\element{nsi-listes}{
  \begin{question}{demo-nsi-list-02}
    \qcmoucourt{Que renvoie l'appel \texttt{len([3, 1, 4, 1, 5])} ?}{Donner la valeur renvoyée par l'appel \texttt{len([3, 1, 4, 1, 5])} :}
    \begin{choices}
      \correctchoice{\texttt{5}}
      \wrongchoice{\texttt{4}}
      \wrongchoice{\texttt{14}}
    \end{choices}
  \end{question}}
```

`\qcmoucourt{énoncé QCM}{énoncé réponse courte}` choisit la formulation selon le format ; en réponse courte, l'attendu est la bonne réponse.

### Marqueurs de compatibilité (commentaires LaTeX)

| Marqueur | Effet |
|---|---|
| `% format:short-only` | question masquée en format QCM |
| `% qcm-only` (ou `% format:qcm-only`) | question masquée en format Réponses courtes |
| `% short-ok` (ou `% format:short`) | force la compatibilité avec le format Réponses courtes |

Sans marqueur, une question à réponse **unique** est proposée en réponses courtes si son attendu est court et que sa formulation n'est pas propre au QCM ; une `questionmult` ne l'est pas.

---

## 5. Mathématiques

Mode mathématique `$…$` et environnements `amsmath` (`pmatrix`, `align`…). Raccourcis disponibles dans `src/preamble.tex` : `\R`, `\N`, `\Z`, `\Q`, `\D`, `\C`, `\V` / `\vec` (flèche), `\Coor{x}{y}`.

```latex
\element{maths-equations}{
  \begin{question}{m-calcul-01}
    Quelle est la solution de l'équation $2x + 3 = 11$ ?
    \begin{choices}
      \correctchoice{$x = 4$}
      \wrongchoice{$x = 7$}
      \wrongchoice{$x = \frac{8}{3}$}
    \end{choices}
  \end{question}}
```

Les schémas **TikZ** et les tableaux de variations **`tkz-tab`** sont pris en charge (exemples dans `demo/banque/2nde/maths/automatismes/maths-automatismes.tex`).

### Questions dynamiques 🎲

Les générateurs Python de `core/generators/` (matière `maths`, domaine `automatismes` : calcul numérique, proportions et pourcentages, évolutions, fonctions, statistiques, probabilités) produisent des questions dont les valeurs changent à chaque sujet et entre les sujets A et B. Ils apparaissent dans la Conception avec le badge 🎲 (filtre *Source → Dynamiques*). Pour en ajouter, inspirez-vous d'un module existant et de `core/generators/base.py` (enregistrement via `register_template`).

---

## 6. Code informatique (NSI / SNT) : snippets

N'écrivez **jamais** le code directement dans le `.tex` (`\begin{lstlisting}` est à éviter) : placez-le dans un fichier `snippets/<id>.py` à côté du thème et appelez `\codeSNT{<id>}`.

```text
banque/1ere/nsi/
├── nsi-listes.tex
└── snippets/
    └── nsi-liste-01.py      ← t = []
                               for i in range(4):
                                   t.append(i)
```

```latex
\renewcommand{\snippetpath}{1ere/nsi/snippets}   % en tête du fichier, hors 2nde/snt (relatif à la banque)

\element{nsi-listes}{
  \begin{question}{nsi-liste-01}
    Que contient la liste \texttt{t} après ce code ?
    \codeSNT{nsi-liste-01}
    \begin{choices}
      \correctchoice{\texttt{[0, 1, 2, 3]}}
      \wrongchoice{\texttt{[1, 2, 3, 4]}}
      \wrongchoice{\texttt{[]}}
    \end{choices}
  \end{question}}
```

Par défaut (`src/preamble.tex`), `\snippetpath` vaut `src/questions/2nde/snt/snippets`. À la génération, QCM Studio **réécrit automatiquement** `\snippetpath` vers `<banque>/<niveau>/<matière>/snippets` (en chemin absolu) pour chaque question : la ligne `\renewcommand` en tête de fichier reste utile pour les compilations en ligne de commande (`make catalogue`). La banque démo utilise un chemin relatif à la racine de la banque (`1ere/nsi/snippets`), également pris en charge. Le linter vérifie la syntaxe Python des snippets.

Balises HTML (SNT) : utilisez `\texttt{<h1>}`.

---

## 7. Contraintes de programme

| Niveau | Contraintes |
|---|---|
| **2nde SNT** | pas de NAT, d'adresses MAC complexes ni de sockets ; Python très introductif (pas de listes ni de boucles complexes) |
| **1ère NSI – logique** | lois de De Morgan **hors programme** (ne pas les mentionner ni opposer $\overline{A \cdot B}$ et $\overline{A} + \overline{B}$) ; portes logiques en symbologie US/ANSI ; pas de questions de pure reconnaissance |
| **1ère NSI – Python** | pas d'effets de bord, pas de slicing (`L[1:3]`), pas de `.get()` sur les dictionnaires, pas de fusion de conteneurs (le linter signale slicing et `.get()`) |

**Distracteurs** : privilégiez les erreurs classiques d'élèves et évitez les anachronismes absurdes.

---

## 8. Vérifier sa banque

```bash
.venv/bin/python scripts/linter.py                  # banque active (IDs dupliqués inter-matières)
.venv/bin/python scripts/linter.py --banque ~/QCM-Studio/banque --level 1ere --subject nsi   # un niveau / une matière
.venv/bin/python scripts/linter.py ~/QCM-Studio/banque/1ere/nsi/nsi-listes.tex   # un fichier
make lint BANQUE_DIR=~/QCM-Studio/banque            # via make (défaut : demo/banque)
```

Le linter (`utils/linter.py`) signale : identifiants dupliqués ou contenant `_`, `\element` différent du nom de fichier ou finissant par un chiffre, questions hors `\element`, absence de `choices` / `\reponsecourte` ou de `\correctchoice`, accolades déséquilibrées, `_` non protégés, violations de la règle 1ère NSI et erreurs de syntaxe des snippets.

Dans l'interface, la **🔎 loupe** compile une question seule : c'est le moyen le plus rapide de vérifier son rendu.

---

## 9. Générer des questions avec une IA

**Dans QCM Studio** : *Banque (`/banque`) → ✨ Générer IA* produit des questions validées (structure, identifiant unique) que vous ajoutez à la banque après relecture (voir [`MANUEL.md`](MANUEL.md), § 3.5).

**Avec une IA externe**, copiez-collez ce prompt :

> Agis en expert LaTeX. Génère [N] questions sur le thème [THÈME] pour des élèves de [NIVEAU], destinées au fichier `[nom-du-theme].tex` de QCM Studio (syntaxe compatible AMC).
>
> Règles strictes :
> 1. LaTeX UTF-8, sans préambule (`\documentclass`, `\usepackage`…).
> 2. Chaque question dans son propre bloc `\element{[nom-du-theme]}{` avec `\begin{question}` sur la ligne suivante :
>    ```
>    \element{[nom-du-theme]}{
>      \begin{question}{ID}
>        Énoncé
>        \begin{choices}
>          \correctchoice{Bonne réponse}
>          \wrongchoice{Mauvaise réponse}
>        \end{choices}
>      \end{question}}
>    ```
> 3. `question` pour une seule bonne réponse, `questionmult` pour plusieurs ; jamais de `$\clubsuit$`.
> 4. IDs uniques avec des tirets, **jamais** de `_` (ex. `h-egypte-01`).
> 5. Réponse courte : `\reponsecourte{attendu}` ; question utilisable dans les deux formats : `\qcmoucourt{énoncé QCM}{énoncé court}`.
> 6. Maths en `$…$` et `amsmath`. Code Python : `\codeSNT{id}` avec le code fourni séparément dans `snippets/id.py`.
> 7. Distracteurs pédagogiques (erreurs classiques d'élèves), sans anachronisme.
> 8. Respecte le programme officiel du niveau [préciser les notions exclues].

Vérifiez ensuite le fichier avec `make lint` (ou la loupe) avant de l'utiliser.
