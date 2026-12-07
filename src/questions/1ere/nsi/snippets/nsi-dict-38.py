prix = {"stylo": 2, "cahier": 5, "agenda": 10}
for article in prix:
    if prix[article] > 3:
        prix[article] = prix[article] - 1
print(prix["cahier"])
