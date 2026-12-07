#!/usr/bin/env python3
"""Assemble les modules HTML autonomes Éléa/Moodle pour Seconde et Première."""

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TEMPLATE_PATH = ROOT / "exports/elea_modules/template_atelier.html"
OUT_DIR = ROOT / "exports/elea_modules"


def frac(num: str, den: str) -> str:
    return f'<span class="frac"><span class="num">{num}</span><span class="den">{den}</span></span>'


def sqrt(expr: str) -> str:
    return f'<span class="sqrt">√<span class="radicand">{expr}</span></span>'


FICHES_2NDE = [
    {
        "theme": "calcul-numerique",
        "title": "Calcul numérique & algébrique — Seconde",
        "subtitle": "Fractions, puissances, racines carrées, développement, factorisation et équations du 1er degré.",
        "rappels": [
            f"<strong>Fractions :</strong> mettre au même dénominateur pour additionner ; multiplier numérateurs entre eux et dénominateurs entre eux ; diviser par {frac('c', 'd')} revient à multiplier par {frac('d', 'c')}.",
            f"<strong>Puissances :</strong> a<sup>m</sup> × a<sup>n</sup> = a<sup>m+n</sup>, {frac('a<sup>m</sup>', 'a<sup>n</sup>')} = a<sup>m−n</sup>, (a<sup>m</sup>)<sup>n</sup> = a<sup>m×n</sup>, a<sup>−n</sup> = {frac('1', 'a<sup>n</sup>')}.",
            "<strong>Identités remarquables :</strong> (a + b)<sup>2</sup> = a<sup>2</sup> + 2ab + b<sup>2</sup> ; (a − b)<sup>2</sup> = a<sup>2</sup> − 2ab + b<sup>2</sup> ; (a − b)(a + b) = a<sup>2</sup> − b<sup>2</sup>.",
            f"<strong>Racines carrées :</strong> {sqrt('a × b')} = {sqrt('a')} × {sqrt('b')} (a, b ≥ 0) et ({sqrt('a')})<sup>2</sup> = a.",
        ],
        "reflexes": [
            "Simplifier les fractions <strong>avant</strong> de multiplier (réduction croisée).",
            "Pour écrire en notation scientifique : un seul chiffre non nul avant la virgule (entre 1 et 9,99…), puis ajuster la puissance de 10.",
            "Pour isoler une variable dans une formule (ex : v = d/t), repérer les opérations inverses (× ↔ ÷, + ↔ −).",
            "Dans une équation produit A × B = 0, résoudre séparément A = 0 et B = 0.",
        ],
        "erreurs": [
            "Oublier le double produit : (x + 3)<sup>2</sup> ≠ x<sup>2</sup> + 9 (c'est x<sup>2</sup> + 6x + 9).",
            f"Additionner les dénominateurs : {frac('1', '2')} + {frac('1', '3')} ≠ {frac('2', '5')} (c'est {frac('5', '6')}).",
            f"Couper une racine sur une somme : {sqrt('9 + 16')} = {sqrt('25')} = 5, et surtout pas 3 + 4 = 7.",
            "Confondre −3<sup>2</sup> = −9 et (−3)<sup>2</sup> = 9.",
        ],
        "exemples": [
            {
                "enonce": f"Calculer et simplifier {frac('2', '3')} − {frac('5', '6')} × {frac('3', '10')}.",
                "solution": f"Priorité à la multiplication : {frac('5', '6')} × {frac('3', '10')} = {frac('1', '4')}. Puis {frac('2', '3')} − {frac('1', '4')} = {frac('8 − 3', '12')} = <strong>{frac('5', '12')}</strong>.",
            },
            {
                "enonce": f"Simplifier {sqrt('75')} − {sqrt('12')}.",
                "solution": f"{sqrt('75')} = {sqrt('25 × 3')} = 5{sqrt('3')} et {sqrt('12')} = {sqrt('4 × 3')} = 2{sqrt('3')}. Donc 5{sqrt('3')} − 2{sqrt('3')} = <strong>3{sqrt('3')}</strong>.",
            },
        ],
    },
    {
        "theme": "proportions-pourcentages",
        "title": "Proportions & Pourcentages — Seconde",
        "subtitle": "Calculer une proportion, appliquer un pourcentage, pourcentage de pourcentage et conversions.",
        "rappels": [
            f"<strong>Proportion :</strong> p = {frac('effectif de la sous-population', 'effectif total')} (nombre entre 0 et 1, exprimé en % en multipliant par 100).",
            f"<strong>Prendre t % d'une quantité Q :</strong> calculer Q × {frac('t', '100')}.",
            "<strong>Proportion de proportion :</strong> une proportion p<sub>1</sub> d'une proportion p<sub>2</sub> vaut <strong>p<sub>1</sub> × p<sub>2</sub></strong>.",
            f"<strong>Conversions clés :</strong> 50 % = {frac('1', '2')} ; 25 % = {frac('1', '4')} ; 20 % = {frac('1', '5')} ; 10 % = {frac('1', '10')} ; 75 % = {frac('3', '4')}.",
        ],
        "reflexes": [
            "Pour calculer 10 %, décaler la virgule d'un rang vers la gauche ; pour 5 %, prendre la moitié de 10 %.",
            "Décomposer les pourcentages mentalement : 15 % = 10 % + 5 % ; 30 % = 3 × 10 % ; 25 % = diviser par 4.",
            "Utiliser la symétrie : 16 % de 50 = 50 % de 16 = 8 !",
            "Toujours identifier clairement la <strong>population de référence</strong> (le dénominateur).",
        ],
        "erreurs": [
            "Additionner des pourcentages de sous-populations au lieu de les multiplier : 50 % de 40 % vaut 0,5 × 0,4 = 20 % (et non 90 %).",
            "Confondre la part et le total : si 12 élèves représentent 25 % de la classe, le total est 12 × 4 = 48 (et non 12 × 0,25).",
            "Oublier de multiplier par 100 pour passer d'une proportion décimale (0,08) au pourcentage (8 %).",
        ],
        "exemples": [
            {
                "enonce": "Dans un lycée de 600 élèves, 40 % sont en Seconde et 25 % des Secondes font latin. Quelle part du lycée représentent-ils ?",
                "solution": "On multiplie les proportions : 0,40 × 0,25 = 0,10, soit <strong>10 %</strong> du lycée (60 élèves).",
            },
            {
                "enonce": "Calculer mentalement 15 % de 240 €.",
                "solution": "10 % de 240 = 24 ; 5 % de 240 = 12. Donc 15 % de 240 = 24 + 12 = <strong>36 €</strong>.",
            },
        ],
    },
    {
        "theme": "evolutions-variations",
        "title": "Évolutions & Variations — Seconde",
        "subtitle": "Taux d'évolution, coefficient multiplicateur, évolutions successives et évolution réciproque.",
        "rappels": [
            f"<strong>Taux d'évolution :</strong> t = {frac('V<sub>finale</sub> − V<sub>initiale</sub>', 'V<sub>initiale</sub>')}. Positif → hausse ; négatif → baisse.",
            f"<strong>Coefficient multiplicateur (CM) :</strong> CM = 1 + t = 1 + {frac('t%', '100')}. Alors V<sub>finale</sub> = V<sub>initiale</sub> × CM.",
            "<strong>Évolutions successives :</strong> on <strong>multiplie</strong> les coefficients multiplicateurs : CM<sub>global</sub> = CM<sub>1</sub> × CM<sub>2</sub>.",
            f"<strong>Évolution réciproque :</strong> CM<sub>réciproque</sub> = {frac('1', 'CM')}, puis t<sub>réciproque</sub> = CM<sub>réciproque</sub> − 1.",
        ],
        "reflexes": [
            "Passer <strong>systématiquement</strong> par le coefficient multiplicateur : +20 % → ×1,2 ; −15 % → ×0,85 ; +100 % → ×2.",
            "Pour retrouver le taux à partir du CM : soustraire 1 et multiplier par 100 (ex : CM = 0,72 → −28 %).",
            "Pour retrouver la valeur initiale avant évolution : <strong>diviser</strong> la valeur finale par CM.",
            "Retenir les couples réciproques classiques : +25 % ↔ −20 % ; +100 % ↔ −50 % ; +50 % ↔ −33,3 %.",
        ],
        "erreurs": [
            "Croire que +20 % puis −20 % revient au prix initial : 1,2 × 0,8 = 0,96 → <strong>baisse de 4 %</strong> !",
            "Additionner les taux successifs : +10 % puis +10 % donne 1,1 × 1,1 = 1,21 → <strong>+21 %</strong> (et non +20 %).",
            "Calculer un taux d'évolution en divisant par la valeur finale au lieu de la valeur initiale.",
        ],
        "exemples": [
            {
                "enonce": "Un article passe de 80 € à 68 €. Quel est le taux d'évolution ?",
                "solution": f"t = {frac('68 − 80', '80')} = {frac('−12', '80')} = {frac('−3', '20')} = −0,15, soit une <strong>baisse de 15 %</strong>.",
            },
            {
                "enonce": "Un prix augmente de 25 %. Quel pourcentage de baisse permet de revenir au prix initial ?",
                "solution": f"CM = 1,25 = {frac('5', '4')}. Le CM réciproque est {frac('4', '5')} = 0,80 = 1 − 0,20, soit une <strong>baisse de 20 %</strong>.",
            },
        ],
    },
    {
        "theme": "fonctions-representations",
        "title": "Fonctions & Représentations — Seconde",
        "subtitle": "Images, antécédents, fonctions affines, tableaux de signes/variations et droites.",
        "rappels": [
            "<strong>Image & antécédent :</strong> si f(a) = b, alors b est l'<strong>image</strong> de a, et a est un <strong>antécédent</strong> de b. Le point M(a ; b) appartient à la courbe.",
            "<strong>Fonction affine :</strong> f(x) = mx + p. m est le <strong>coefficient directeur</strong> (pente), p est l'<strong>ordonnée à l'origine</strong> (f(0) = p).",
            f"<strong>Coefficient directeur entre A(x<sub>A</sub> ; y<sub>A</sub>) et B(x<sub>B</sub> ; y<sub>B</sub>) :</strong> m = {frac('y<sub>B</sub> − y<sub>A</sub>', 'x<sub>B</sub> − x<sub>A</sub>')}.",
            "<strong>Signe de mx + p :</strong> s'annule en x<sub>0</sub> = −p/m ; du signe de m à droite de x<sub>0</sub>.",
        ],
        "reflexes": [
            "Pour vérifier si un point A(x ; y) est sur la courbe de f, calculer f(x) et comparer avec y.",
            "Pour résoudre f(x) = k algébriquement, remplacer f(x) par son expression et isoler x.",
            "Sur un tableau de variations, une fonction croissante conserve l'ordre (a &lt; b ⇒ f(a) ≤ f(b)), une fonction décroissante l'inverse.",
            "Deux droites sont parallèles si et seulement si elles ont le <strong>même coefficient directeur</strong>.",
        ],
        "erreurs": [
            "Confondre image (on remplace x) et antécédent (on résout f(x) = y).",
            f"Inverser Δx et Δy dans la pente : c'est toujours {frac('Δy', 'Δx')} (vertical sur horizontal).",
            "Oublier de changer le sens d'une inégalité lorsqu'on multiplie ou divise par un nombre négatif.",
        ],
        "exemples": [
            {
                "enonce": "Soit f(x) = 3x − 5. Calculer l'image de −2 et l'antécédent de 7.",
                "solution": "Image de −2 : f(−2) = 3(−2) − 5 = <strong>−11</strong>. Antécédent de 7 : 3x − 5 = 7 ⇒ 3x = 12 ⇒ <strong>x = 4</strong>.",
            },
            {
                "enonce": "Déterminer le coefficient directeur de la droite passant par A(1 ; 4) et B(3 ; −2).",
                "solution": f"m = {frac('−2 − 4', '3 − 1')} = {frac('−6', '2')} = <strong>−3</strong>.",
            },
        ],
    },
    {
        "theme": "statistiques",
        "title": "Statistiques — Seconde",
        "subtitle": "Moyenne (simple et pondérée), médiane, quartiles, étendue et lecture de tableaux.",
        "rappels": [
            f"<strong>Moyenne pondérée :</strong> <span class=\"overline\">x</span> = {frac('n<sub>1</sub>x<sub>1</sub> + n<sub>2</sub>x<sub>2</sub> + … + n<sub>k</sub>x<sub>k</sub>', 'N')} où N est l'effectif total.",
            "<strong>Médiane (Me) :</strong> valeur qui partage la série <strong>ordonnée</strong> en deux groupes de même effectif (au moins 50 % ≤ Me et 50 % ≥ Me).",
            "<strong>Étendue :</strong> E = x<sub>max</sub> − x<sub>min</sub> (indicateur de dispersion).",
            "<strong>Linéarité de la moyenne :</strong> ajouter +a à toutes les valeurs ajoute +a à la moyenne ; multiplier par k multiplie la moyenne par k.",
        ],
        "reflexes": [
            "<strong>Toujours trier</strong> la série par ordre croissant avant de chercher la médiane ou les quartiles !",
            "Effectif N impair (ex : 7) → la médiane est la valeur de rang (N+1)/2 (la 4<sup>e</sup>). Effectif N pair (ex : 8) → demi-somme des rangs N/2 et N/2 + 1.",
            "Pour vérifier une moyenne : elle doit obligatoirement être comprise entre le minimum et le maximum.",
            "Retrouver une valeur manquante à partir de la moyenne : somme totale = moyenne × effectif total.",
        ],
        "erreurs": [
            "Calculer la médiane sans avoir rangé les valeurs dans l'ordre croissant.",
            "Faire la moyenne des moyennes de deux groupes d'effectifs différents sans pondérer par les effectifs !",
            "Confondre l'effectif total N et le nombre de colonnes du tableau.",
        ],
        "exemples": [
            {
                "enonce": "Trouver la médiane de la série : 14 ; 8 ; 19 ; 11 ; 15 ; 9 ; 12.",
                "solution": "On trie : 8 ; 9 ; 11 ; <strong>12</strong> ; 14 ; 15 ; 19. Il y a 7 valeurs (impair), la 4<sup>e</sup> est <strong>12</strong>.",
            },
            {
                "enonce": "Un élève a 12 de moyenne sur 3 contrôles. Quelle note doit-il avoir au 4<sup>e</sup> pour obtenir 13 de moyenne ?",
                "solution": "Somme actuelle = 3 × 12 = 36. Somme voulue sur 4 notes = 4 × 13 = 52. Note nécessaire = 52 − 36 = <strong>16</strong>.",
            },
        ],
    },
    {
        "theme": "probabilites",
        "title": "Probabilités — Seconde",
        "subtitle": "Équiprobabilité, événement contraire, réunion/intersection et tableaux croisés.",
        "rappels": [
            f"<strong>Équiprobabilité :</strong> P(A) = {frac('nombre d\'issues favorables à A', 'nombre total d\'issues')}, avec toujours 0 ≤ P(A) ≤ 1.",
            "<strong>Événement contraire :</strong> P(<span class=\"overline\">A</span>) = 1 − P(A).",
            "<strong>Formule de la réunion :</strong> P(A ∪ B) = P(A) + P(B) − P(A ∩ B).",
            "<strong>Événements incompatibles :</strong> si A ∩ B = ∅, alors P(A ∪ B) = P(A) + P(B).",
        ],
        "reflexes": [
            "Dès qu'on lit « au moins un », penser immédiatement à l'<strong>événement contraire</strong> (« aucun »).",
            "Dans un tableau à double entrée, vérifier les totaux en lignes et en colonnes avant de calculer.",
            "Réduire systématiquement les fractions (ex : 10/24 = 5/12) ou convertir proprement en décimal exact.",
            "La somme des probabilités de toutes les issues élémentaires vaut toujours <strong>1</strong>.",
        ],
        "erreurs": [
            "Trouver une probabilité supérieure à 1 ou négative : impossible, relire immédiatement le calcul !",
            "Additionner P(A) + P(B) sans retrancher P(A ∩ B) quand A et B peuvent se réaliser en même temps.",
            "Confondre « et » (intersection ∩) et « ou » (réunion ∪).",
        ],
        "exemples": [
            {
                "enonce": "On sait que P(A) = 0,4, P(B) = 0,5 et P(A ∩ B) = 0,15. Calculer P(A ∪ B).",
                "solution": "P(A ∪ B) = 0,4 + 0,5 − 0,15 = <strong>0,75</strong>.",
            },
            {
                "enonce": "Un sac contient 3 boules rouges, 5 bleues et 2 vertes. Probabilité de ne pas tirer une boule rouge ?",
                "solution": f"Total = 10 boules. P(R) = {frac('3', '10')} = 0,3, donc P(<span class=\"overline\">R</span>) = 1 − 0,3 = <strong>0,7</strong> (ou {frac('7', '10')}).",
            },
        ],
    },
]


FICHES_1ERE = [
    {
        "theme": "calcul-numerique",
        "title": "Calcul numérique & algébrique — Première",
        "subtitle": "Calcul littéral, puissances, racines, isolation de variable, équations/inéquations et Python.",
        "rappels": [
            f"<strong>Fractions & puissances :</strong> {frac('a', 'b')} + {frac('c', 'd')} = {frac('ad + bc', 'bd')} ; a<sup>m</sup> × a<sup>n</sup> = a<sup>m+n</sup> ; (a<sup>m</sup>)<sup>n</sup> = a<sup>mn</sup> ; a<sup>−n</sup> = {frac('1', 'a<sup>n</sup>')}.",
            "<strong>Identités remarquables :</strong> (a ± b)<sup>2</sup> = a<sup>2</sup> ± 2ab + b<sup>2</sup> ; a<sup>2</sup> − b<sup>2</sup> = (a − b)(a + b).",
            "<strong>Second degré (réflexes) :</strong> factorisation par x ou identité remarquable, racines évidentes, discriminant Δ = b<sup>2</sup> − 4ac.",
            "<strong>Isolation de variable :</strong> transformer une formule littérale étape par étape (chasser le dénominateur, regrouper, factoriser si besoin).",
        ],
        "reflexes": [
            "Pour factoriser rapidement : chercher d'abord un <strong>facteur commun</strong>, puis une identité remarquable (a<sup>2</sup> − b<sup>2</sup>).",
            "Pour tracer un script Python court (boucle <code>for</code>), faire un petit tableau de suivi des variables itération par itération.",
            "Pour les ordres de grandeur et puissances de 10 : regrouper les mantisses d'un côté et les puissances de 10 de l'autre.",
            "Dans une inéquation ax + b ≥ 0, vérifier le signe de a avant de diviser.",
        ],
        "erreurs": [
            "Simplifier un terme dans une somme au lieu d'un produit : " + frac("2x + 3", "2") + " ≠ x + 3 (c'est x + " + frac("3", "2") + ").",
            "Oublier une solution dans x<sup>2</sup> = 9 : il y a <strong>deux</strong> solutions, x = 3 et x = −3.",
            "Confondre " + frac("1", "a + b") + " avec " + frac("1", "a") + " + " + frac("1", "b") + ".",
            "En Python, oublier que <code>range(3)</code> fait 3 tours (i = 0, 1, 2).",
        ],
        "exemples": [
            {
                "enonce": f"Isoler b dans la formule de l'aire du trapèze A = {frac('(B + b)h', '2')}.",
                "solution": f"On multiplie par 2 : 2A = (B + b)h. On divise par h : {frac('2A', 'h')} = B + b. Donc <strong>b = {frac('2A', 'h')} − B</strong>.",
            },
            {
                "enonce": "Résoudre mentalement (2x − 6)(x + 4) = 0.",
                "solution": "Équation produit nul : 2x − 6 = 0 ⇒ x = 3, ou x + 4 = 0 ⇒ x = −4. Solutions : <strong>{−4 ; 3}</strong>.",
            },
        ],
    },
    {
        "theme": "proportions-pourcentages",
        "title": "Proportions & Pourcentages — Première",
        "subtitle": "Proportions imbriquées, pourcentages de répartition, comparaisons et tableaux d'effectifs.",
        "rappels": [
            f"<strong>Proportion d'une sous-population :</strong> p = {frac('n<sub>A</sub>', 'N')}.",
            "<strong>Proportion de proportion :</strong> si A ⊂ B ⊂ E, alors p<sub>E</sub>(A) = p<sub>E</sub>(B) × p<sub>B</sub>(A).",
            f"<strong>Retrouver le total N :</strong> si n<sub>A</sub> représente t % de N, alors N = {frac('n<sub>A</sub>', 't / 100')}.",
            "<strong>Écart en points de pourcentage ≠ taux d'évolution :</strong> passer de 20 % à 25 %, c'est +5 points, mais une hausse relative de +25 % !",
        ],
        "reflexes": [
            "Traduire immédiatement les fractions usuelles : 1/8 = 12,5 % ; 1/5 = 20 % ; 1/4 = 25 % ; 3/8 = 37,5 % ; 2/5 = 40 %.",
            "Pour comparer deux proportions sans calculatrice, passer par les fractions réduites ou un dénominateur commun.",
            "Toujours relire l'énoncé pour distinguer « parmi l'ensemble » et « parmi les filles / les externes… ».",
        ],
        "erreurs": [
            "Confondre <strong>points de pourcentage</strong> et <strong>pourcentage d'évolution</strong>.",
            "Diviser par le mauvais total dans un tableau croisé (bien repérer le « parmi »).",
            "Multiplier par 0,2 au lieu de diviser par 0,2 quand on cherche l'effectif total à partir d'une part de 20 %.",
        ],
        "exemples": [
            {
                "enonce": "Un taux de réussite passe de 40 % à 50 %. Quelle est la hausse en points, puis en pourcentage d'évolution ?",
                "solution": f"Hausse en points : 50 − 40 = <strong>+10 points</strong>. Taux d'évolution : {frac('50 − 40', '40')} = {frac('10', '40')} = 0,25 = <strong>+25 %</strong>.",
            },
            {
                "enonce": "Dans une entreprise, 60 % des salariés sont cadres et 30 % des cadres travaillent à temps partiel. Proportion de cadres à temps partiel ?",
                "solution": "0,60 × 0,30 = 0,18, soit <strong>18 %</strong> de l'ensemble des salariés.",
            },
        ],
    },
    {
        "theme": "evolutions-variations",
        "title": "Évolutions & Variations — Première",
        "subtitle": "Coefficients multiplicateurs, évolutions successives/réciproques, taux moyen et croissance exponentielle.",
        "rappels": [
            f"<strong>Coefficient multiplicateur :</strong> CM = 1 + t ; V<sub>1</sub> = V<sub>0</sub> × CM ; t = {frac('V<sub>1</sub> − V<sub>0</sub>', 'V<sub>0</sub>')} = CM − 1.",
            "<strong>n évolutions identiques de taux t :</strong> V<sub>n</sub> = V<sub>0</sub> × (1 + t)<sup>n</sup> (modèle géométrique).",
            f"<strong>Évolution réciproque :</strong> CM<sub>réc</sub> = {frac('1', 'CM')} et t<sub>réc</sub> = {frac('1', '1 + t')} − 1.",
            "<strong>Taux global sur 2 évolutions :</strong> (1 + t<sub>1</sub>)(1 + t<sub>2</sub>) − 1 = t<sub>1</sub> + t<sub>2</sub> + t<sub>1</sub>t<sub>2</sub>.",
        ],
        "reflexes": [
            "Utiliser la formule rapide t<sub>global</sub> = t<sub>1</sub> + t<sub>2</sub> + t<sub>1</sub>t<sub>2</sub> pour calculer mentalement deux évolutions (+10 % puis +20 % → 10 + 20 + 2 = +32 %).",
            "Reconnaître les petits taux : pour +10 % répété 3 fois, 1,1<sup>3</sup> = 1,331 → +33,1 %.",
            "Doubler une quantité = +100 % (×2) ; diviser par 2 = −50 % (×0,5) ; tripler = +200 % (×3).",
        ],
        "erreurs": [
            "Penser que multiplier par 3 correspond à +300 % : non, CM = 3 = 1 + 2 → <strong>+200 %</strong> !",
            "Croire que −10 % deux fois de suite donne −20 % : 0,9<sup>2</sup> = 0,81 → <strong>−19 %</strong>.",
            "Inverser le sens d'une évolution réciproque (+50 % est compensé par −33,3 %, pas par −50 %).",
        ],
        "exemples": [
            {
                "enonce": "Un loyer augmente de 10 % la 1<sup>re</sup> année puis baisse de 10 % la 2<sup>e</sup> année. Quel est le taux global ?",
                "solution": "CM = 1,1 × 0,9 = 0,99 = 1 − 0,01, soit une <strong>baisse globale de 1 %</strong>.",
            },
            {
                "enonce": "Un capital de 100 € augmente de 10 % chaque année pendant 3 ans. Quelle est sa valeur finale ?",
                "solution": "100 × 1,1<sup>3</sup> = 100 × 1,331 = <strong>133,1 €</strong>.",
            },
        ],
    },
    {
        "theme": "fonctions-representations",
        "title": "Fonctions & Représentations — Première",
        "subtitle": "Fonctions affines, polynômes du 2nd degré, dérivée/tangente, tableaux de signes et variations.",
        "rappels": [
            "<strong>Équation réduite de droite :</strong> y = mx + p, avec m = " + frac("y<sub>B</sub> − y<sub>A</sub>", "x<sub>B</sub> − x<sub>A</sub>") + ".",
            "<strong>Second degré :</strong> f(x) = a(x − x<sub>1</sub>)(x − x<sub>2</sub>) est du signe de a à l'extérieur des racines ; sommet en x<sub>S</sub> = −" + frac("b", "2a") + " = " + frac("x<sub>1</sub> + x<sub>2</sub>", "2") + ".",
            "<strong>Nombre dérivé & tangente :</strong> f'(a) est le coefficient directeur de la tangente au point d'abscisse a. Équation : y = f'(a)(x − a) + f(a).",
            "<strong>Lien dérivée / variations :</strong> f'(x) &gt; 0 ⇒ f strictement croissante ; f'(x) &lt; 0 ⇒ f strictement décroissante.",
        ],
        "reflexes": [
            "Pour déterminer le signe d'un produit ou quotient, faire un mini tableau de signes mental (règle des signes).",
            "Pour la parabole y = ax<sup>2</sup> + bx + c : si a &gt; 0 elle est tournée vers le haut (minimum) ; si a &lt; 0 vers le bas (maximum).",
            "Une tangente horizontale au point d'abscisse a signifie <strong>f'(a) = 0</strong>.",
            "Pour les dérivées usuelles : (x<sup>n</sup>)' = nx<sup>n−1</sup> ; (ax + b)' = a ; (constante)' = 0.",
        ],
        "erreurs": [
            "Confondre le <strong>signe de f(x)</strong> (position par rapport à l'axe des abscisses) et le <strong>sens de variation de f</strong> (signe de f'(x)).",
            "Oublier le signe − dans l'abscisse du sommet x<sub>S</sub> = −b/(2a).",
            "Dans y = f'(a)(x − a) + f(a), inverser f(a) et f'(a).",
        ],
        "exemples": [
            {
                "enonce": "Soit f(x) = −2(x − 1)(x + 3). Quelles sont les racines et l'abscisse du sommet ?",
                "solution": f"Racines : x<sub>1</sub> = 1 et x<sub>2</sub> = −3. Sommet au milieu : x<sub>S</sub> = {frac('1 + (−3)', '2')} = <strong>−1</strong>.",
            },
            {
                "enonce": "Si f(2) = 5 et f'(2) = −3, quelle est l'équation réduite de la tangente en x = 2 ?",
                "solution": "y = −3(x − 2) + 5 = −3x + 6 + 5 = <strong>−3x + 11</strong>.",
            },
        ],
    },
    {
        "theme": "statistiques",
        "title": "Statistiques — Première",
        "subtitle": "Moyenne, écart-type, médiane, quartiles, écart interquartile et transformations affines.",
        "rappels": [
            "<strong>Couple (moyenne, écart-type) :</strong> <span class=\"overline\">x</span> mesure la tendance centrale, σ mesure la dispersion autour de la moyenne.",
            "<strong>Couple (médiane, écart interquartile) :</strong> Me partage en 50 % / 50 % ; Q<sub>1</sub> (25 %), Q<sub>3</sub> (75 %), écart interquartile = Q<sub>3</sub> − Q<sub>1</sub>.",
            "<strong>Transformation affine y = ax + b :</strong> <span class=\"overline\">y</span> = a<span class=\"overline\">x</span> + b, mais l'écart-type vaut <strong>σ<sub>y</sub> = |a| × σ<sub>x</sub></strong> (ajouter b ne change pas la dispersion !).",
            "<strong>Sensibilité aux valeurs extrêmes :</strong> la moyenne et l'écart-type y sont sensibles, la médiane et Q<sub>3</sub> − Q<sub>1</sub> sont robustes.",
        ],
        "reflexes": [
            "Si on ajoute +2 points à toute la classe : la moyenne augmente de +2, mais l'écart-type et l'étendue sont <strong>inchangés</strong> !",
            "Si toutes les valeurs d'une série sont égales, l'écart-type vaut <strong>0</strong>.",
            "Pour les effectifs cumulés croissants (ECC), la médiane correspond au premier dépassement de N/2.",
        ],
        "erreurs": [
            "Ajouter +b à l'écart-type lors d'une translation des données : <strong>faux</strong>, l'écart-type est invariant par translation.",
            "Oublier la valeur absolue |a| pour l'écart-type (un écart-type est toujours ≥ 0).",
            "Confondre l'intervalle interquartile [Q<sub>1</sub> ; Q<sub>3</sub>] et l'écart interquartile Q<sub>3</sub> − Q<sub>1</sub> (un nombre).",
        ],
        "exemples": [
            {
                "enonce": "Une série a pour moyenne 9,5 et écart-type 2,4. On ajoute 1,5 point à chaque note. Nouvelles valeurs ?",
                "solution": "Moyenne : 9,5 + 1,5 = <strong>11</strong>. Écart-type inchangé : <strong>2,4</strong>.",
            },
            {
                "enonce": "Pour une série, Q<sub>1</sub> = 8, Me = 11 et Q<sub>3</sub> = 15. Quel est l'écart interquartile ?",
                "solution": "Q<sub>3</sub> − Q<sub>1</sub> = 15 − 8 = <strong>7</strong> (au moins 50 % des valeurs sont dans [8 ; 15]).",
            },
        ],
    },
    {
        "theme": "probabilites",
        "title": "Probabilités — Première",
        "subtitle": "Probabilités conditionnelles, arbres pondérés, probabilités totales et indépendance.",
        "rappels": [
            f"<strong>Probabilité conditionnelle :</strong> P<sub>A</sub>(B) = {frac('P(A ∩ B)', 'P(A)')}, d'où <strong>P(A ∩ B) = P(A) × P<sub>A</sub>(B)</strong>.",
            "<strong>Arbre pondéré :</strong> la somme des branches issues d'un même nœud vaut 1 ; la probabilité d'un chemin est le <strong>produit</strong> des poids.",
            "<strong>Probabilités totales :</strong> P(B) = P(A ∩ B) + P(<span class=\"overline\">A</span> ∩ B) = P(A)P<sub>A</sub>(B) + P(<span class=\"overline\">A</span>)P<sub><span class=\"overline\">A</span></sub>(B).",
            "<strong>Indépendance :</strong> A et B sont indépendants ⇔ P(A ∩ B) = P(A) × P(B) ⇔ P<sub>A</sub>(B) = P(B).",
        ],
        "reflexes": [
            "Lire attentivement le sens du conditionnement : « sachant A, probabilité de B » = P<sub>A</sub>(B) (A est en indice et au dénominateur !).",
            "Dans un tableau croisé d'effectifs, P<sub>A</sub>(B) se lit directement sur la seule ligne (ou colonne) de A : effectif(A ∩ B) / effectif(A).",
            "Pour tester l'indépendance, calculer P(A) × P(B) et comparer avec P(A ∩ B).",
        ],
        "erreurs": [
            "Confondre P<sub>A</sub>(B) et P<sub>B</sub>(A) (l'ordre du conditionnement change le dénominateur !).",
            "Confondre P<sub>A</sub>(B) (probabilité conditionnelle, sur une branche) et P(A ∩ B) (intersection, produit d'un chemin).",
            "Confondre événements <strong>incompatibles</strong> (A ∩ B = ∅) et événements <strong>indépendants</strong> (P(A ∩ B) = P(A)P(B)).",
        ],
        "exemples": [
            {
                "enonce": "On donne P(A) = 0,6 et P<sub>A</sub>(B) = 0,25. Calculer P(A ∩ B).",
                "solution": "P(A ∩ B) = P(A) × P<sub>A</sub>(B) = 0,6 × 0,25 = <strong>0,15</strong>.",
            },
            {
                "enonce": "Dans un arbre : P(A) = 0,4, P<sub>A</sub>(B) = 0,5 et P<sub><span class=\"overline\">A</span></sub>(B) = 0,2. Calculer P(B).",
                "solution": "P(<span class=\"overline\">A</span>) = 0,6. Formule des probabilités totales : P(B) = 0,4 × 0,5 + 0,6 × 0,2 = 0,20 + 0,12 = <strong>0,32</strong>.",
            },
        ],
    },
]


def safe_json_for_script(obj) -> str:
    return json.dumps(obj, ensure_ascii=False).replace("</", "<\\/")


def build_module(level_code: str, level_title: str, level_subtitle: str, storage_key: str,
                 fiches: list, data_path: Path, out_path: Path) -> dict:
    template = TEMPLATE_PATH.read_text(encoding="utf-8")
    questions = json.loads(data_path.read_text(encoding="utf-8"))

    html = (
        template
        .replace("__LEVEL_CODE__", level_code)
        .replace("__LEVEL_TITLE__", level_title)
        .replace("__LEVEL_SUBTITLE__", level_subtitle)
        .replace("__STORAGE_KEY__", storage_key)
        .replace("__FICHES_JSON__", safe_json_for_script(fiches))
        .replace("__QUESTIONS_JSON__", safe_json_for_script(questions))
    )
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(html, encoding="utf-8")
    return {
        "out_path": str(out_path),
        "bytes": out_path.stat().st_size,
        "questions": len(questions),
        "short_ok": sum(1 for q in questions if q.get("short_ok")),
    }


def main():
    r2 = build_module(
        level_code="2nde",
        level_title="Seconde",
        level_subtitle="BO 2025 — Lycée général et technologique",
        storage_key="elea_atelier_2nde_v1",
        fiches=FICHES_2NDE,
        data_path=ROOT / "scratch/elea_data_2nde.json",
        out_path=OUT_DIR / "atelier_automatismes_seconde.html",
    )
    r1 = build_module(
        level_code="1ere",
        level_title="Première",
        level_subtitle="BO 2025 — Préparation épreuve anticipée",
        storage_key="elea_atelier_1ere_v1",
        fiches=FICHES_1ERE,
        data_path=ROOT / "scratch/elea_data_1ere.json",
        out_path=OUT_DIR / "atelier_automatismes_premiere.html",
    )
    print(json.dumps({"seconde": r2, "premiere": r1}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
