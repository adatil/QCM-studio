capitales = {"France": "Paris", "Italie": "Rome", "Espagne": "Madrid"}
cpt = 0
for pays in capitales:
    if len(pays) == 6:
        cpt = cpt + 1
print(cpt)
