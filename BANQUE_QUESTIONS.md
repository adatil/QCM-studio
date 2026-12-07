# Guide : Ajouter des Questions à la Banque

Ce guide explique comment créer de nouveaux thèmes et de nouvelles questions, par exemple pour l'**Histoire**, afin qu'ils apparaissent automatiquement dans votre Panneau de Contrôle.

---

## 📂 1. Créer le dossier
Le système scanne le dossier `src/questions/`. Pour ajouter l'histoire, créez simplement l'arborescence suivante :
- `src/questions/6eme/histoire/` (pour le niveau 6ème)
- `src/questions/5eme/histoire/` (pour le niveau 5ème)
... etc.

---

## 📄 2. Créer un fichier de Thème
Chaque fichier `.tex` dans ces dossiers devient un "Thème" dans l'interface graphique.
- Nommez vos fichiers sans espaces ni caractères spéciaux (ex: `prehistoire.tex`, `antiquite-egypte.tex`).
- **IMPORTANT** : N'utilisez **JAMAIS** de tiret bas (`_`) dans les noms de fichiers. Utilisez des tirets simples (`-`).

---

## ✍️ 3. Structure d'une Question (LaTeX)

Voici les deux modèles à copier-coller dans votre fichier `.tex`.

### Modèle A : Question Simple (une seule réponse juste)
```latex
\begin{question}{h-egypte-01} % Identifiant unique sans _
  Quel fleuve traverse l'Égypte ?
  \begin{choices}
    \correctchoice{Le Nil}
    \wrongchoice{Le Rhin}
    \wrongchoice{L'Amazone}
    \wrongchoice{Le Mississippi}
  \end{choices}
\end{question}
```

### Modèle B : Question Multiple (plusieurs réponses possibles)
*Le trèfle ($\clubsuit$) s'affichera automatiquement devant le numéro.*
```latex
\begin{questionmult}{h-revolution-01}
  Quels sont les piliers de la devise française ?
  \begin{choices}
    \correctchoice{Liberté}
    \correctchoice{Égalité}
    \correctchoice{Fraternité}
    \wrongchoice{Solidarité}
    \wrongchoice{Travail}
  \end{choices}
\end{questionmult}
```

---

## 💡 Conseils pour l'Histoire
- **Images** : Vous pouvez insérer des cartes ou des portraits. Placez vos images dans un dossier `src/images/` et utilisez `\includegraphics[width=5cm]{src/images/portrait.jpg}`.
- **Identifiants** : Donnez des noms clairs à vos questions (ex: `h-6-grece-05`) pour les retrouver facilement en cas d'erreur de frappe, mais n'utilisez toujours pas de `_`.

---

## 🏛 4. Guide par Matière

### 1. Mathématiques
Pour les maths, utilisez le mode mathématique avec les symboles `$`.

**Exemple : Équation et Fractions**
```latex
\begin{question}{m-calcul-01}
  Quelle est la solution de l'équation $2x + 3 = 11$ ?
  \begin{choices}
    \correctchoice{$x = 4$}
    \wrongchoice{$x = 7$}
    \wrongchoice{$x = \frac{8}{3}$}
    \wrongchoice{$x = \sqrt{16}$}
  \end{choices}
\end{question}
```
- **Fractions** : `\frac{numérateur}{dénominateur}`
- **Puissances** : `x^{n}`
- **Racines** : `\sqrt{x}`

### 2. Informatique (NSI / SNT)

#### Snippets Python (méthode recommandée)

Pour du code Python, **ne jamais écrire le code directement dans le `.tex`**. Utilisez des fichiers snippets séparés pour une coloration syntaxique robuste et un rendu propre.

**Étape 1 : Créer le dossier snippets**

Créez un sous-dossier `snippets/` à côté de votre fichier de questions :
```
src/questions/1ere/nsi/
├── nsi-listes.tex
└── snippets/
    ├── nsi-liste-01.py
    └── nsi-liste-02.py
```

**Étape 2 : Déclarer le chemin en tête du fichier `.tex`**

Si votre fichier n'est **pas** dans `2nde/snt/`, ajoutez cette ligne tout en haut de votre `.tex` (avant le premier `\element`) :
```latex
\renewcommand{\snippetpath}{src/questions/1ere/nsi/snippets}
```
Pour `2nde/snt/`, rien à faire — c'est le chemin par défaut.

**Étape 3 : Utiliser la macro `\codeSNT{id}`**

```latex
\element{nsi-listes}{
  \begin{question}{nsi-liste-01}
    Que contient la liste \texttt{t} après ce code ?
    \codeSNT{nsi-liste-01}
    \begin{choices}
      \correctchoice{\texttt{[0, 1, 2, 3]}}
      \wrongchoice{\texttt{[1, 2, 3, 4]}}
      \wrongchoice{\texttt{[]}}
      \wrongchoice{\texttt{[0, 1, 2]}}
    \end{choices}
  \end{question}}
```

Le fichier `snippets/nsi-liste-01.py` contient juste le code Python :
```python
t = []
for i in range(4):
    t.append(i)
```

> Le panel Python retrouve automatiquement les snippets dans n'importe quel dossier `snippets/` du projet — aucune configuration supplémentaire nécessaire côté interface.

#### Balises HTML (SNT)
```latex
\begin{question}{snt-html-01}
  Quelle balise permet de créer un titre de niveau 1 ?
  \begin{choices}
    \correctchoice{\texttt{<h1>}}
    \wrongchoice{\texttt{<p>}}
    \wrongchoice{\texttt{<title>}}
    \wrongchoice{\texttt{<head>}}
  \end{choices}
\end{question}
```

---

## 🎯 Prompt de génération pour IA (à copier-coller)

Copiez-collez le texte ci-dessous à votre IA (ChatGPT, Claude, etc.) pour qu'elle prépare vos fichiers de questions :

> **Prompt :**
> "Agis en tant qu'expert LaTeX et Auto-Multiple-Choice (AMC). Génère une banque de 5 questions sur le thème [VOTRE THÈME ICI] pour des élèves de [VOTRE NIVEAU].
> 
> **Règles strictes :**
> 1. Utilise exclusivement l'encodage LaTeX UTF-8.
> 2. Chaque question DOIT être encadrée dans un bloc `\element{NOM_THEME}{` séparé, avec `\begin{question}` sur la ligne suivante (JAMAIS sur la même ligne que `\element{`). Format obligatoire :
> ```
> \element{NOM_THEME}{
>   \begin{question}{ID}
>     Texte de la question
>     \begin{choices}
>       \correctchoice{Bonne réponse}
>       \wrongchoice{Mauvaise réponse}
>     \end{choices}
>   \end{question}
> }
> ```
> 3. Utilise `\begin{question}{ID}` pour les questions simples et `\begin{questionmult}{ID}` pour les questions multiples.
> 4. Identifiants (IDs) : Les IDs doivent être uniques et ne doivent JAMAIS contenir d'underscore (`_`). Utilise des tirets (ex: `h-egypte-01`).
> 5. Mathématiques : Utilise `$ ... $` pour les formules simples.
> 6. Informatique (code Python) : Utilise la macro `\codeSNT{id}` (jamais `\begin{lstlisting}` directement). Fournis le code Python dans un fichier séparé `snippets/id.py` et indique `\renewcommand{\snippetpath}{src/questions/NIVEAU/MATIERE/snippets}` en tête du fichier si ce n'est pas 2nde/snt.
> 7. Fournis uniquement le code des questions, sans préambule LaTeX."

---

## 🔄 5. Voir les changements
Une fois le fichier enregistré :
1. Rechargez la page **Conception** de l'interface web (`qcm-studio` ou `./run.sh`).
2. Sélectionnez le niveau (ex: **6eme**) et la matière (**histoire** ou **maths**).
3. Votre nouveau thème apparaîtra avec le nombre de questions détectées automatiquement !
