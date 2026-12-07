clefs = ["a", "b", "c"]
valeurs = [10, 20, 30]
d = {}
for i in range(len(clefs)):
    d[clefs[i]] = valeurs[i]
print(d["b"])
