d = {"id": 101, "nom": "Dupont", "age": 17, "ville": "Paris"}
nb_str = 0
for cle in d:
    if type(d[cle]) == str:
        nb_str = nb_str + 1
print(nb_str)
