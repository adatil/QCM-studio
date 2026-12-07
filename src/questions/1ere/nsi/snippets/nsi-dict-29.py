d = {"python": True, "java": False, "C": True}
compteur = 0
for cle in d:
    if d[cle]:
        compteur += 1
print(compteur)
