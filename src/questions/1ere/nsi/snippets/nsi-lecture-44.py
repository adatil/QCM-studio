inventaire = {"or": 5, "argent": 10}
butin = ["or", "fer", "or"]
for objet in butin:
    if objet in inventaire:
        inventaire[objet] = inventaire[objet] + 1
    else:
        inventaire[objet] = 1
print(inventaire["or"], inventaire["fer"])
