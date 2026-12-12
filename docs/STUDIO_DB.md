# `studio.db` — Carte de la base de données & Mode d'emploi

Ce document décrit l'**architecture hybride** de QCM Studio : des **fichiers texte** (banque `.tex`, dossiers `evaluations/`) qui restent la **seule source de vérité**, et un **index SQLite `studio.db`** qui en est une copie dérivée, rapide à interroger, reconstruite automatiquement et **supprimable sans perte**.

- Partie A — [Principes](#a-principes) : ce qui est stocké où, et pourquoi.
- Partie B — [Carte de `studio.db`](#b-carte-de-studiodb) : tables, colonnes, clés, relations, flux de synchronisation.
- Partie C — [Fonctionnalités](#c-fonctionnalités-disponibles) : indexation incrémentale, organisations de la banque, tags, édition en un clic, recherche, « déjà posée », suivi.
- Partie D — [Mode d'emploi de l'enseignant](#d-mode-demploi-de-lenseignant) : où sont les fichiers, ajouter / modifier / tagger des questions, versionner la banque, régénérer l'index.
- Partie E — [Référence développeur](#e-référence-développeur) : modules, API Python, points d'appel.

Voir aussi : [`ARCHITECTURE.md`](ARCHITECTURE.md) (architecture générale), [`../MANUEL.md`](../MANUEL.md) (utilisation), [`../BANQUE_QUESTIONS.md`](../BANQUE_QUESTIONS.md) (rédaction des questions).

---

## A. Principes

```text
                 SOURCE DE VÉRITÉ (fichiers, éditables, versionnés)          INDEX DÉRIVÉ (jetable)
 ┌───────────────────────────────────────────────────────────────┐     ┌───────────────────────────┐
 │ <workspace>/banque/**/*.tex        (questions + tags « % … ») │──▶──│  Rôle 1 : banque          │
 │ core/generators/                   (générateurs dynamiques 🎲)│──▶──│  bank_files, questions,   │
 │                                                               │     │  question_levels          │
 │ <workspace>/evaluations/<classe>/<éval>/                      │     │                           │
 │   meta.json, answer_key.json, scores.json, session.json,      │──▶──│  Rôle 2 : activité/suivi  │
 │   students.csv, exports/notes_pronote.csv…                    │     │  classes, students,       │
 └───────────────────────────────────────────────────────────────┘     │  evaluations, eval_*,     │
              ▲  écriture uniquement par l'enseignant ou               │  student_answers,         │
              │  l'interface (ex. tag « % niveaux: »)                  │  skills_mastery           │
                                                                       └─────────────┬─────────────┘
                                                                                     │ lecture seule
                                                                   /conception, /suivi, tirage, recherche
```

| Règle | Conséquence |
|---|---|
| **Les fichiers font foi** | `studio.db` n'est jamais écrit à la main ni sauvegardé ; on ne le commite pas. |
| **Synchronisation à la demande, incrémentale** | Chaque écran qui lit la banque ou le suivi met d'abord l'index à jour, en ne relisant **que** les fichiers modifiés. |
| **Lecture seule côté fichiers** | La synchronisation ne modifie jamais un `.tex`, un `.json` ni un `.csv`. |
| **Repli transparent** | Toute erreur SQLite → l'appelant relit directement les fichiers (mêmes résultats, juste plus lent). |
| **Désactivable** | `QCM_STUDIO_DB=0` (ou `off`, `false`, `no`) coupe totalement l'index. |
| **Auto-réparation** | Schéma obsolète → tables recréées ; fichier corrompu → supprimé et reconstruit. |
| **Aucune dépendance** | `sqlite3` de la bibliothèque standard Python. |

### Emplacement

| Situation | Chemin de `studio.db` |
|---|---|
| Espace de travail séparé (cas normal) | `<workspace>/studio.db` — ici `/media/adatil/Stockage_2/QCM-Studio/studio.db`, **à côté** de `banque/` (donc hors du dépôt Git de la banque) |
| Mode historique (workspace = dépôt applicatif) | `<cache utilisateur>/studio-<hash12>.db` (ex. `~/.cache/qcm-studio/studio-…db`) : rien n'est écrit dans le code |
| Pack portable Windows | `QCM-Studio\workspace\studio.db` |

Résolution : `core.paths.studio_db_path(workspace)` (propriété `StudioPaths.studio_db`).

---

## B. Carte de `studio.db`

Version de schéma : `PRAGMA user_version = 1` (`core.studio_db.SCHEMA_VERSION`). Si la version lue diffère, **toutes** les tables sont supprimées puis recréées (l'index étant dérivé, rien n'est perdu).

> Les relations ci-dessous sont **logiques** : aucune contrainte `FOREIGN KEY` n'est déclarée. L'intégrité est garantie par le code de synchronisation, qui supprime puis réinsère toutes les lignes d'un fichier `.tex` ou d'une évaluation en une seule transaction (`BEGIN IMMEDIATE`).

### B.1 Diagramme des relations

```text
 meta (key → value)                         ← état de synchronisation

 ── Rôle 1 : BANQUE ───────────────────────────────────────────────────────────────
 bank_files ─────1:N────▶ questions ─────1:N────▶ question_levels
  relpath (PK)            id (PK)                  question_id → questions.id
                          relpath → bank_files     level, level_canon
                          (NULL si dynamic = 1)
                          qid, base_qid ◀────────────────────────────┐
                                                                     │ jointure par base_qid
 ── Rôle 2 : ACTIVITÉ / SUIVI ───────────────────────────────────────┼──────────────
 classes ◀── evaluations.classe                                      │
  name (PK)    id (PK) = "<classe>/<dossier>"                        │
                 │                                                   │
                 ├──1:N──▶ eval_results     (notes par élève)        │
                 ├──1:N──▶ eval_questions   (clé de réponses) ───────┤ base_qid
                 ├──1:N──▶ eval_copies ──1:N──▶ student_answers ─────┘ base_qid
                 │          (eval_id, ord)      (eval_id, copy_ord)
 students (classe, sid) ◀── eval_results.sid / student_answers.sid

 skills_mastery (classe, sid, skill_id)   ← agrégat : student_answers × questions(skill_id)
```

La **jointure transversale** `questions.base_qid ↔ eval_questions.base_qid / student_answers.base_qid` relie la banque à l'activité : c'est elle qui permet l'exclusion « déjà posée » et l'agrégation par compétence. `base_qid` est l'identifiant **normalisé** (variantes de sujet A/B ramenées à la même question, `core.short_mosaic_helpers.normalize_skill_id`).

### B.2 Table `meta`

| Colonne | Type | Rôle |
|---|---|---|
| `key` | TEXT **PK** | nom de la clé |
| `value` | TEXT | valeur |

| Clé | Contenu | Effet si elle change |
|---|---|---|
| `bank_root` | chemin absolu de la banque indexée | banque différente → purge des 3 tables banque puis réindexation complète |
| `generators` | signature `sha1(id:matière:thème:niveaux…)[:16]:<nombre>` des générateurs 🎲 | réindexation des seules lignes `dynamic = 1` |
| `bank_refreshed_at` | horodatage Unix du dernier rafraîchissement banque | — |
| `evaluations_root` | chemin absolu de `evaluations/` | dossier différent → purge des 8 tables d'activité |
| `activity_synced_at` | horodatage de la dernière synchro d'activité | — |

### B.3 Rôle 1 — Banque de questions

#### `bank_files` — un fichier `.tex` indexé

| Colonne | Type | Description |
|---|---|---|
| `relpath` | TEXT **PK** | chemin relatif à la banque (`2nde/maths/fonctions.tex`, `2nde/maths/automatismes/fractions.tex`, `maths/automatismes/fractions.tex`) |
| `mtime_ns`, `size` | INTEGER | signature du fichier : s'ils changent, le fichier est réindexé |
| `layout` | TEXT | `level` (`<niveau>/<matière>/…`) ou `subject` (`<matière>/[<domaine>/…]`) |
| `level_home` | TEXT | niveau d'origine (vide pour `layout = subject`) |
| `subject` | TEXT | matière (`maths`, `nsi`, `snt`…) |
| `domain` | TEXT | sous-dossiers entre matière et thème : domaine de la matière (`automatismes`, `geometrie/plane`…), sinon `''` ; pour un générateur 🎲, son `domain` |
| `theme` | TEXT | nom du fichier sans `.tex` (= nom du groupe `\element{…}`) |
| `header_levels` | TEXT (JSON) | liste du `% niveaux:` d'en-tête de fichier, ou `NULL` |
| `has_levels_tag` | INTEGER 0/1 | le fichier contient au moins un `% niveaux:` (en-tête ou question) |
| `title` | TEXT | titre lisible (ligne `% Banque de questions — <Titre>` sinon nom humanisé) |

#### `questions` — un bloc `\element{…}{…}` (ou un générateur 🎲)

| Colonne | Type | Description |
|---|---|---|
| `id` | INTEGER **PK** | identifiant interne (réattribué à chaque réindexation : ne pas le stocker ailleurs) |
| `relpath` | TEXT → `bank_files.relpath` | fichier source ; `NULL` pour un générateur dynamique |
| `block_ord` | INTEGER | rang du bloc dans le fichier (ordre d'affichage) |
| `qid` | TEXT | identifiant de `\begin{question}{qid}` ; `NULL` si le bloc ne contient pas de question |
| `base_qid` | TEXT | `qid` normalisé (variantes A/B fusionnées) — clé de jointure avec l'activité |
| `layout`, `level_home`, `subject`, `domain`, `theme` | TEXT | recopiés de la classification du fichier (`dynamic` pour un générateur) |
| `skill_id` | TEXT | compétence : slug du tag `% skill:` sinon `base_qid` |
| `skill_label` | TEXT | libellé : texte du tag `% skill:` sinon `<titre du thème> #<n>` |
| `skill_explicit` | INTEGER 0/1 | 1 si la compétence vient d'un tag `% skill:` / `% competence:` / `% tag:` |
| `diff` | TEXT | difficulté normalisée (minuscules, espaces réduits) — tag de la question, sinon d'en-tête, sinon `''` |
| `answer_format` | TEXT | tag `% format:` (`short`, `short-only`, `qcm-only`…) ou drapeau `qcm-only` / `short-ok` ; à défaut **déduit** : `both`, `qcm` ou `short` |
| `dynamic` | INTEGER 0/1 | 1 = générateur `core/generators/` |
| `multiple` | INTEGER 0/1 | 1 = `questionmult` (♣, réponses multiples) |
| `compatible_qcm`, `compatible_short` | INTEGER 0/1 | compatibilité réelle (`core.latex_engine.is_question_compatible`) — **utilisée par les filtres** |
| `preview_qcm`, `preview_short` | TEXT | aperçu texte de l'énoncé (220 caractères max) dans chaque format |
| `latex` | TEXT | bloc sans sauts de ligne de bord (affiché dans « Source LaTeX ») |
| `block` | TEXT | bloc brut, tel qu'extrait du fichier |
| `own_levels` | TEXT (JSON) | `% niveaux:` porté par la question elle-même, ou `NULL` |
| `levels` | TEXT (JSON) | niveaux **effectifs** affichés : `own_levels`, sinon en-tête, sinon `[]` |
| `source_path` | TEXT | chemin absolu du `.tex` (vide pour un générateur) |

Index : `(subject, theme, layout, level_home)`, `qid`, `base_qid`, `skill_id`, `relpath`.

#### `question_levels` — niveaux où une question est visible

| Colonne | Type | Description |
|---|---|---|
| `question_id` | INTEGER → `questions.id` | |
| `level` | TEXT | niveau tel qu'écrit (`1ère`, `Terminale`, nom du dossier d'origine…) |
| `level_canon` | TEXT | forme canonique sans accents ni casse (`1ere`, `terminale`) — **utilisée par la recherche** |

Contenu : le **niveau d'origine** (`layout = level`) + chaque niveau des tags effectifs (`% niveaux:` de la question, sinon de l'en-tête). Pour un générateur : ses `levels` déclarés. Index : `(level_canon, question_id)`, `(question_id)`.

### B.4 Rôle 2 — Activité & suivi

Clé fonctionnelle d'une évaluation : `eval_id = "<classe>/<nom du dossier>"` (ex. `2nde7/2026-11-14_Automatismes`).

#### `classes`

| Colonne | Type | Description |
|---|---|---|
| `name` | TEXT **PK** | nom de classe (= sous-dossier de `evaluations/`) ; les classes sans évaluation sont purgées |

#### `students`

| Colonne | Type | Description |
|---|---|---|
| `classe`, `sid` | TEXT **PK composite** | classe + identifiant élève (celui du QR code / du CSV) |
| `nom`, `prenom` | TEXT | dernier nom connu ; un nom de repli « `Élève <id>` » n'écrase jamais un vrai nom |

Alimentée à partir de `eval_results` (donc des évaluations), pas directement de `data/classes/*.csv`.

#### `evaluations`

| Colonne | Type | Description |
|---|---|---|
| `id` | TEXT **PK** | `<classe>/<dossier>` |
| `classe`, `name` | TEXT | classe et nom du dossier |
| `subject`, `date`, `created_at` | TEXT (JSON) | depuis `meta.json`, sinon déduits du nom `AAAA-MM-JJ_Matière` |
| `level` | TEXT | `meta.json → level` |
| `dir` | TEXT | chemin absolu du dossier |
| `meta_json`, `paths_json` | TEXT (JSON) | `meta.json` complet et chemins standard (`core.evaluation_manager.get_evaluation_paths`) |
| `signature` | TEXT | `mtime_ns:size` de 8 fichiers surveillés (voir B.6) |
| `scored` | INTEGER 0/1 | 1 si `scores.json` (ou session) contient des copies notées |
| `synced_at` | REAL | horodatage de la dernière relecture |

#### `eval_results` — notes par élève

| Colonne | Type | Description |
|---|---|---|
| `eval_id`, `ord` | → `evaluations.id`, rang | |
| `sid`, `nom`, `prenom` | TEXT | élève |
| `grade`, `grade_max`, `note_20` | REAL | note brute, barème, note ramenée sur 20 |
| `absent` | INTEGER 0/1 | absent (ou sans note) |
| `remarque` | TEXT | ex. « Incomplète » |

Source, par priorité : `scores.json` → `exports/notes_pronote.csv` (ou `notes_pronote.csv`) → session complète (`session.json`, ancien `.pkl` en lecture seule) — mêmes règles que `core.student_tracker._eval_records`.

#### `eval_questions` — clé de réponses

| Colonne | Type | Description |
|---|---|---|
| `eval_id`, `ord` | → `evaluations.id`, rang | ordre de `answer_key.json` |
| `qid`, `base_qid` | TEXT | identifiant posé et forme normalisée (→ `questions.base_qid`) |
| `theme`, `prompt` | TEXT | thème et énoncé enregistrés au moment de la génération |
| `ak_json` | TEXT (JSON) | extrait réduit de la clé (`theme`, `prompt`, `text`) |

#### `eval_copies` — copies scannées

| Colonne | Type | Description |
|---|---|---|
| `eval_id`, `ord` | → `evaluations.id`, rang de la copie | |
| `copy_key` | TEXT | clé de la copie dans `all_scores` |
| `student_id` | TEXT | identifiant brut (peut être `UNMATCHED`, `ANON…`) |

#### `student_answers` — réponse d'une copie à une question

| Colonne | Type | Description |
|---|---|---|
| `eval_id`, `copy_ord` | → `eval_copies (eval_id, ord)` | |
| `ord` | INTEGER | rang de la question sur la copie |
| `sid` | TEXT | identifiant élève (nettoyé) |
| `qid`, `base_qid` | TEXT | question (→ `questions.base_qid`) |
| `points`, `max` | REAL | points obtenus / maximum (`NULL` si réponse manquante) |
| `missing` | INTEGER 0/1 | question absente de la copie (page manquante…) |
| `is_correct` | INTEGER 0/1/NULL | verdict brut s'il est connu |

Index : `(eval_id, copy_ord, ord)` et `(sid, base_qid)`. Les copies non rattachées (`sid` vide, `UNMATCHED`, `ANON…`) sont **exclues** de toutes les agrégations.

#### `skills_mastery` — maîtrise élève × compétence (agrégat matérialisé)

| Colonne | Type | Description |
|---|---|---|
| `classe`, `sid`, `skill_id` | TEXT **PK composite** | |
| `skill_label` | TEXT | libellé de la compétence |
| `pts`, `max` | REAL | somme des points / du maximum |
| `attempts` | INTEGER | nombre de réponses prises en compte |
| `rate` | REAL | taux de réussite en % (1 décimale) |

Recalculée **à la demande** par `StudioDB.skills_mastery(classe)` (jointure `student_answers` × `questions`, compétence explicite `% skill:` prioritaire, sinon `base_qid`) ; vidée à chaque synchronisation d'activité qui change quelque chose.

### B.5 Flux de synchronisation — banque (`StudioDB.refresh_bank`)

```text
 parcours de <banque>/** (*.tex ; dossiers snippets/ et cachés ignorés ; liens hors banque ignorés)
   │  classify_bank_file → {layout, level_home, subject, domain, theme}   (None → fichier ignoré)
   ▼
 comparaison avec bank_files (mtime_ns, size, classification)
   ├─ fichier disparu ................ DELETE question_levels, questions, bank_files
   ├─ fichier inchangé ............... rien (aucune lecture du .tex)
   └─ nouveau / modifié / déplacé .... DELETE puis _index_file :
         • bank_files ← en-tête (% niveaux:, titre)
         • pour chaque \element : qid, base_qid, tags (% skill:, % diff:, % format:, % niveaux:),
           compatibilités QCM/courte, aperçus → questions
         • niveaux visibles → question_levels
 signature des générateurs changée ? → réindexation des lignes dynamic = 1
 meta.bank_refreshed_at ← maintenant          (le tout dans UNE transaction)
```

Déclencheurs : chaque appel à `web.services.conception_service._bank_index` — liste des matières, des thèmes, des questions, tirage au sort, recherche, et **immédiatement après** l'édition d'un tag `% niveaux:` depuis l'interface.

### B.6 Flux de synchronisation — activité (`StudioDB.sync_evaluations`)

```text
 parcours de <workspace>/evaluations/<classe>/<évaluation>/   (dossiers « _… » et « .… » ignorés)
   │  signature = mtime_ns + taille de : meta.json, answer_key.json, scores.json, session.json,
   │              correction_session.pkl, notes_pronote.csv, exports/notes_pronote.csv, students.csv
   ▼
 aucune différence ? → sortie immédiate (aucune écriture)
 sinon, dans UNE transaction :
   ├─ évaluation disparue .... DELETE eval_results, eval_questions, eval_copies, student_answers, evaluations
   ├─ nouvelle / modifiée .... DELETE puis relecture (meta, notes, answer_key, scores) → INSERT
   ├─ classes sans évaluation → DELETE
   └─ skills_mastery vidée (sera recalculée à la demande)
```

Déclencheurs : toutes les fonctions de `core.student_tracker` (écran `/suivi`, export CSV, remédiation, liste « déjà posées » de `/conception`), `conception_service.asked_qids` (tirage avec `exclude_class`) et la recherche avec `exclude_class`.

---

## C. Fonctionnalités disponibles

### C.1 Indexation incrémentale

- Seuls les `.tex` dont la **taille**, la **date de modification** ou l'**emplacement** a changé sont relus ; un fichier supprimé disparaît de l'index au rafraîchissement suivant.
- Côté évaluations, seul le dossier dont un des 8 fichiers surveillés a changé est relu.
- Aucun redémarrage n'est nécessaire : modifiez un `.tex` dans votre éditeur, puis rechargez la liste des thèmes ou des questions dans `/conception`.

### C.2 Deux organisations de la banque, combinables

| Organisation | Arborescence | Visibilité dans les niveaux |
|---|---|---|
| **Par niveau** (historique) | `banque/<niveau>/<matière>/[<domaine>/…/]<thème>.tex` | toujours dans `<niveau>` ; dans d'autres niveaux **de la même matière** si le tag `% niveaux:` les cite |
| **Par matière / domaine** | `banque/<matière>/<thème>.tex` ou `banque/<matière>/<domaine>/…/<thème>.tex` | **uniquement** dans les niveaux cités par `% niveaux:` (pas de niveau d'origine) |

Un dossier de premier niveau est une **racine de matière** si son nom ne ressemble pas à un niveau (`2nde`, `1ere`, `Terminale`, `3eme`, `CM2`, `BTS…`) **et** qu'il contient directement des `.tex` ou porte un nom de matière connu (`maths`, `nsi`, `snt`, `physique-chimie`, `histoire-geo`, `svt`…, liste `core.bank_levels.KNOWN_SUBJECTS`).

Règles communes :

- le thème affiché est **le nom du fichier** ; un même thème peut être alimenté par plusieurs fichiers (natif, autres niveaux, rangement par matière) ;
- ordre d'affichage : fichier natif du niveau → fichiers partagés des autres niveaux (ordre alphabétique) → fichiers rangés par matière (ordre des chemins) ;
- un même `qid` n'apparaît **qu'une fois** (première occurrence conservée) ;
- les niveaux cités par les tags `% niveaux:` des questions **rangées par matière** apparaissent dans le menu **Niveau** même sans dossier `banque/<niveau>/` ;
- un sous-dossier de matière est un **domaine** (`banque/<niveau>/<matière>/<domaine>/<thème>.tex`) : ses thèmes sont affichés dans la matière, regroupés par domaine dans `/conception` (ex. `2nde/maths/automatismes/` : les **automatismes sont un domaine des maths**, pas une matière). L'ancien nom de dossier `automatismes` reste lu comme racine de matière (alias) tant que la banque n'est pas migrée par `tools/migrate_automatismes_domain.py`.

### C.3 Tags reconnus (commentaires LaTeX)

Tous les tags sont des lignes de commentaire `% clé: valeur` (insensibles à la casse). Placés **avant le premier `\element`** ils valent pour tout le fichier ; placés **dans la question** ils sont **prioritaires**.

| Tag | Variantes | Valeurs | Effet / colonne |
|---|---|---|---|
| `% niveaux: 2nde, 1ere, Terminale` | — | liste séparée par des virgules, sans doublon ; casse et accents ignorés (`1ère` ≡ `1ere`) | visibilité multi-niveaux → `question_levels`, `levels`, badge de niveaux |
| `% skill: Résoudre une équation` | `% competence:`, `% compétence:`, `% tag:` | texte libre | compétence (`skill_id` = slug, `skill_label`) → vue *Compétences* de `/suivi`, remédiation, recherche `skill=` |
| `% diff: 2` | `% difficulte:`, `% difficulté:`, `% difficulty:` | texte libre, normalisé en minuscules (`1`/`2`/`3`, `facile`/`moyen`/`difficile`…) | `diff`, recherche `diff=` (égalité exacte après normalisation) |
| `% format: short` | `% format: short-only`, `% format: qcm-only`, drapeaux `% qcm-only`, `% short-ok` | voir [`BANQUE_QUESTIONS.md`](../BANQUE_QUESTIONS.md) | compatibilité QCM / réponses courtes ; valeur conservée dans `answer_format` |

Le `qid` (et donc l'historique « déjà posée » et les statistiques) est **le même dans tous les niveaux** : partager une question n'en crée pas de copie.

Exemple complet :

```latex
% Banque de questions — Calcul littéral
% niveaux: 2nde, 1ere
% diff: 1

\element{calcul-litteral}{
  \begin{question}{auto-calc-01}
    % skill: Développer une expression
    % niveaux: 2nde, 1ere, Terminale
    % diff: 2
    Développer $(x+3)^2$.
    \begin{reponses}
      \bonne{$x^2+6x+9$}
      \mauvaise{$x^2+9$}
      \mauvaise{$x^2+3x+9$}
    \end{reponses}
  \end{question}}
```

### C.4 Édition du tag `% niveaux:` en un clic (`/conception`)

1. Dans **Banque de questions**, cliquez une question statique : la **Source LaTeX** s'affiche avec la ligne **Niveaux : ☐ 2nde ☐ 1ère ☐ Terminale**.
2. Cochez / décochez : l'enregistrement est immédiat (`PATCH /api/conception/question/niveaux`), le statut affiche « ✓ Enregistré » et le badge de niveaux de la ligne est mis à jour.
3. Côté serveur : la question est retrouvée dans **son fichier source** (même si elle est partagée depuis un autre niveau ou rangée par matière), le tag de la question est remplacé ou inséré (après `% skill:` s'il existe), le fichier est validé par `utils.linter.check_niveaux_tags` **avant** écriture, puis l'index est rafraîchi.
4. Au moins un niveau est obligatoire. Les générateurs 🎲 ne sont pas éditables (leurs niveaux sont dans le code).

Pensez à **commiter** la banque ensuite (§ D.4) : c'est le fichier `.tex` qui a changé.

### C.5 Recherche multi-critères — `GET /api/conception/recherche`

Recherche dans **toute la banque** (tous niveaux, toutes organisations, générateurs compris).

| Paramètre | Effet |
|---|---|
| `level` | niveau d'origine **ou** cité par `% niveaux:` (accents/casse ignorés) |
| `subject`, `theme` | égalité exacte (matière, nom de fichier) |
| `skill` | `skill_id` **ou** libellé `% skill:` (casse ignorée) |
| `diff` | valeur `% diff:` normalisée |
| `answer_format` | `qcm` ou `short` : questions **compatibles** avec ce format |
| `q` | texte libre dans l'aperçu de l'énoncé ou dans l'identifiant |
| `exclude_class` | écarte les questions déjà posées à cette classe (`qid` ou variante A/B) |
| `limit` | 1 à 1000 (défaut 200) |

Réponse : `{"count": N, "questions": [{qid, base_qid, layout, level_home, subject, domain, theme, skill_id, skill_label, skill_explicit, diff, answer_format, dynamic, multiple, compatible_qcm, compatible_short, preview_text, latex, levels, source_path, relpath}, …]}`. Erreur 400 si un paramètre est invalide ou si l'index est indisponible (`QCM_STUDIO_DB=0`). Tri : statiques puis dynamiques, par matière, thème, niveau, fichier, rang.

L'API est appelable depuis le navigateur une fois connecté (cookie de session), par exemple :

```text
/api/conception/recherche?level=1ere&subject=maths&domain=automatismes&skill=Développer une expression
/api/conception/recherche?diff=3&answer_format=short&exclude_class=2nde7
/api/conception/recherche?q=pourcentage&limit=50
```

### C.5 bis Gestionnaire de banque — page `/banque` (Phase 7.1)

Explorateur et éditeur sans LaTeX, branchés sur l'index (`StudioDB.bank_facets` pour les menus, `StudioDB.query_questions(dynamic=False, skill_explicit=False…)` pour la recherche) :

| Route | Rôle |
|---|---|
| `GET /api/banque/facettes` | niveaux, matières, thèmes, fichiers `.tex`, compétences `% skill:` (autocomplétion), difficultés |
| `GET /api/banque/questions` | `level`, `subject`, `theme`, `skill`, `diff`, `qformat` (`qcm` / `questionmult` / `short` = compatible réponse courte), `q`, `no_skill=true` (questions sans `% skill:`), `limit` ≤ 500 |
| `GET /api/banque/question?relpath=…&qid=…` | bloc LaTeX, modèle visuel (`core.question_model.from_latex`) ou raison du mode « LaTeX brut », métadonnées, cible de la loupe |
| `POST /api/banque/convertir` / `POST /api/banque/analyser` | formulaire → LaTeX / LaTeX → formulaire (aucune écriture) |
| `POST /api/banque/question` | création (`relpath` existant ou `new_file` = `{level, subject, theme}`) ou modification (`original_qid`, identifiant non modifiable) |

Chaque écriture est validée par `utils.linter.check_file` sur une copie temporaire (seules les erreurs **nouvelles** bloquent), écrite atomiquement dans le `.tex`, puis l'index est rafraîchi immédiatement. Les questions créées portent `% origine: editeur`.

### C.6 Exclusion « déjà posée »

- **Dans l'interface** : choisissez une **Classe** dans le bloc de génération ; chaque question déjà posée reçoit un badge **« Posée n× (MM-JJ) »** (infobulle : évaluations et taux de réussite). La case **Masquer déjà posées (n)** les masque **et** les exclut du **🎲 Tirer au sort**.
- **Par l'API** : `POST /api/conception/tirage` accepte `exclude_qids` et `exclude_class` ; la recherche accepte `exclude_class`.
- Une question est « posée » si elle figure dans la clé de réponses d'une évaluation de la classe **ou** dans une copie corrigée rattachée à un élève ; les variantes A/B comptent comme la même question.

### C.7 Suivi longitudinal et graphiques (`/suivi`)

`core.student_tracker` lit l'activité via `studio.db` (repli fichiers automatique) :

- vue **Notes** : moyennes /20, tendance, absences, **heatmap élèves × évaluations**, fiche et courbe d'évolution de chaque élève, export CSV ;
- vue **Compétences** : réussite par compétence (`% skill:`, sinon identifiant de question), heatmap élèves × compétences, portée *toutes les évaluations* / *dernière* / *une évaluation* ;
- vue **Questions** : réussite question par question (alimente aussi les badges « déjà posée ») ;
- **remédiation** : fiches PDF ciblées sur les compétences fragiles, groupes, variantes IA, export Éléa.

Grâce à l'index, ces écrans ne relisent plus des dizaines de `scores.json` à chaque affichage : seules les évaluations modifiées depuis la dernière visite sont relues.

---

## D. Mode d'emploi de l'enseignant

### D.1 Où sont les fichiers ?

```text
/media/adatil/Stockage_2/QCM-Studio/        ← espace de travail (QCM_STUDIO_HOME ou config.json)
├── banque/                 ← VOS QUESTIONS (source de vérité, dépôt Git privé)
│   ├── 2nde/maths/fonctions.tex           organisation par niveau
│   ├── 1ere/nsi/nsi-listes.tex
│   ├── 1ere/nsi/snippets/                 codes Python pour \codeSNT{…}
│   ├── 2nde/maths/automatismes/calcul-numerique.tex  domaine « automatismes » des maths
│   └── maths/automatismes/fractions.tex   organisation par matière/domaine (+ % niveaux:)
├── data/                   ← listes d'élèves (données personnelles)
├── evaluations/            ← sujets, corrigés, scans, notes (données personnelles)
├── studio.db               ← INDEX (jetable, ne pas commiter, ne pas modifier)
└── scans/, exports/, logs/
```

Le dépôt applicatif (`AMC-QCM-Clone/`) ne contient **que** `demo/banque/` : n'y ajoutez jamais de vraies questions.

### D.2 Ajouter une question

1. Ouvrez (ou créez) le fichier du thème dans `banque/`. Nom du fichier = nom du groupe : `nsi-web.tex` ↔ `\element{nsi-web}{…}` (préfixe de matière obligatoire pour les thèmes partagés entre matières, pas d'underscore dans les identifiants).
2. Ajoutez le bloc, `\begin{question}{id-unique}` **sur une nouvelle ligne** après `\element{…}{`.
3. Ajoutez les tags utiles (`% skill:`, `% diff:`, `% niveaux:`, `% format:`) — § C.3.
4. Vérifiez : `make lint BANQUE_DIR=/media/adatil/Stockage_2/QCM-Studio/banque`.
5. Dans `/conception`, rechargez le thème : la question apparaît (index rafraîchi automatiquement) ; contrôlez-la avec **🔎 Loupe**.

Alternatives : l'éditeur de **`/banque`** (« + Nouvelle question »), ou **`/banque` → ✨ Générer IA** → **Enregistrer dans la banque** : écriture validée par le linter dans `<thème>.tex` (créé si absent) et rafraîchissement immédiat de `studio.db` (`POST /api/banque/ia/enregistrer`).

### D.3 Modifier ou tagger une question existante

- **Niveaux** : en un clic dans `/conception` (§ C.4) ou à la main dans le `.tex`.
- **Compétence, difficulté, format, énoncé** : éditez le `.tex` (VS Code, etc.) ; la modification est prise en compte au prochain affichage.
- **Ne changez pas un `qid` déjà utilisé en évaluation** : l'historique « déjà posée » et les statistiques sont rattachés à cet identifiant.
- **Déplacer / renommer un fichier** est sans risque pour l'index (réindexation automatique), mais pensez à garder l'accord fichier ↔ `\element{…}`.

### D.4 Versionner la banque (`QCM-Studio/banque/`)

La banque est un **dépôt Git local privé** (jamais de `git push`, elle n'a pas vocation à être publiée) :

```bash
cd /media/adatil/Stockage_2/QCM-Studio/banque
git status                         # voir les fichiers modifiés (y compris par l'interface)
git diff                           # relire les changements
git add -A
git commit -m "maths: tags % skill: et % diff: sur calcul-litteral"
git log --oneline -5               # historique
git checkout -- 2nde/maths/x.tex   # annuler une modification non commitée
```

`studio.db`, `data/` et `evaluations/` sont **en dehors** de `banque/` : ils ne sont jamais embarqués dans ce dépôt.

### D.5 Régénérer `studio.db` si besoin

En temps normal **rien à faire** : l'index se met à jour tout seul et se répare s'il est corrompu ou d'une ancienne version. Pour repartir de zéro (comportement étrange, disque plein, déplacement de l'espace de travail) :

1. Arrêtez QCM Studio (pour ne pas supprimer la base pendant une écriture).
2. Supprimez l'index (et ses fichiers annexes éventuels) :
   ```bash
   rm -f /media/adatil/Stockage_2/QCM-Studio/studio.db \
         /media/adatil/Stockage_2/QCM-Studio/studio.db-journal
   ```
3. Relancez QCM Studio et ouvrez `/conception` puis `/suivi` : l'index est reconstruit à la première lecture (quelques secondes pour une grosse banque).

Reconstruction sans interface (depuis le dépôt applicatif) :

```bash
cd /media/adatil/Stockage_2/AMC-QCM-Clone
QCM_STUDIO_HOME=/media/adatil/Stockage_2/QCM-Studio .venv/bin/python - <<'PY'
from core import studio_db
from core.paths import bank_root, workspace_root
ws = workspace_root()
db = studio_db.open_db(ws)
print("banque :", db.refresh_bank(bank_root(ws)))   # {'added': …, 'updated': …, 'removed': …}
print("suivi  :", db.sync_evaluations(ws))
print(db.bank_stats())                               # {'files': …, 'questions': …, 'dynamic': …}
PY
```

Supprimer `studio.db` ne fait perdre **aucune** donnée : questions, notes et copies restent dans les fichiers.

### D.6 Désactiver l'index : `QCM_STUDIO_DB=0`

```bash
QCM_STUDIO_DB=0 qcm-studio          # ou : QCM_STUDIO_DB=0 ./run.sh
```

Valeurs reconnues : `0`, `off`, `false`, `no`. Effets :

- `/conception` et `/suivi` fonctionnent à l'identique en lisant directement les fichiers (plus lent sur une grosse banque) ;
- l'exclusion « déjà posée » passe par le suivi fichiers ;
- seule la **recherche multi-critères** (`/api/conception/recherche`) est indisponible (erreur 400).

Utile pour diagnostiquer un écart entre l'index et les fichiers : si le résultat diffère avec `QCM_STUDIO_DB=0`, supprimez `studio.db` (§ D.5).

### D.7 Dépannage rapide

| Symptôme | Cause probable / solution |
|---|---|
| Une question modifiée n'apparaît pas | fichier hors `banque/`, dans un dossier `snippets/` ou caché, ou nom de fichier ≠ `\element{…}` ; lancez `make lint BANQUE_DIR=…` |
| Question visible dans la recherche mais pas dans un niveau | fichier sous `banque/<niveau>/<matière>/<sous-dossier>/` (§ C.2) ou tag `% niveaux:` absent pour ce niveau |
| Thème partagé absent d'un niveau | le niveau doit être cité dans `% niveaux:` et la **matière** doit porter le même nom |
| « Index de la banque (studio.db) indisponible » | `QCM_STUDIO_DB=0` actif, disque en lecture seule, ou base verrouillée : voir les journaux `[studio.db]`, puis § D.5 |
| Avertissement « Mode historique actif » | l'espace de travail est le dépôt ; définissez `QCM_STUDIO_HOME` (l'index part alors dans `~/.cache/qcm-studio/`) |

---

## E. Référence développeur

| Module | Rôle |
|---|---|
| `core/studio_db.py` | Schéma, `StudioDB` (`refresh_bank`, `theme_entries`, `theme_names`, `theme_counts`, `shared_subjects`, `query_questions`, `bank_stats`, `sync_evaluations`, `evaluations`, `eval_records`, `eval_store`, `eval_answer_key`, `asked_qids`, `students`, `skills_mastery`), `open_db`, `enabled`, extraction `% diff:` / `% format:` |
| `core/bank_levels.py` | Règles de visibilité multi-niveaux et de classification (`classify_bank_file`, `is_subject_root`, `canon_level`, `theme_entries`…) ; **implémentation de référence** sur fichiers dont `StudioDB.theme_entries / theme_names / shared_subjects` sont le miroir exact |
| `core/paths.py` | `studio_db_path`, `StudioPaths.studio_db`, `bank_root`, `workspace_root` |
| `core/student_tracker.py` | `_DbSource` (index) / `_FileSource` (repli) ; `_with_source` rejoue le calcul sur les fichiers si l'index échoue en cours de route |
| `core/skills.py` | `extract_skill_tag`, `slugify_skill`, titre de thème |
| `web/services/conception_service.py` | `_bank_index` (ouvre + rafraîchit), `list_subjects/themes/questions`, `pick_random_questions`, `asked_qids`, `search_questions`, `update_question_levels` |
| `web/routers/conception.py` | `GET /api/conception/recherche`, `POST /api/conception/tirage`, `PATCH /api/conception/question/niveaux` |
| `utils/linter.py` | `check_niveaux_tags` (validation avant écriture) |
| `core/question_model.py` | modèle `Question` (`to_latex`, `from_latex` strict, mini-balisage) |
| `web/services/bank_service.py`, `web/routers/bank.py` | page `/banque` : `facets`, `search`, `get_question`, `save_question` |

Règles pour faire évoluer l'index :

1. **Les fichiers restent la source de vérité** : n'ajoutez jamais une donnée qui n'existerait que dans `studio.db`.
2. Toute modification du schéma `_SCHEMA` → **incrémenter `SCHEMA_VERSION`** (la base est alors recréée chez tous les utilisateurs).
3. Toute lecture via l'index doit garder un **repli fichiers** équivalent, et les tests doivent couvrir les deux chemins (`QCM_STUDIO_DB=0` via `monkeypatch.setenv`).
4. Les requêtes « par niveau » doivent rester l'**exact miroir** de `core.bank_levels` (ordre, déduplication par `qid`).
5. Tests sur `tmp_path` uniquement (jamais sur `data/`, `evaluations/` ou la banque réelle).
