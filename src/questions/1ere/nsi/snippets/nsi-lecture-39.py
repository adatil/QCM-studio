grille = [
    [1, 10],
    [2, 20],
    [3, 30]
]
resultat = []
for j in range(2):
    s = 0
    for i in range(3):
        s = s + grille[i][j]
    resultat.append(s)
print(resultat)
