matrice = [
    [1, 2, 3],
    [4, 5, 6],
    [7, 8, 9]
]
somme = 0
for i in range(3):
    somme = somme + matrice[i][i]
print(somme)
