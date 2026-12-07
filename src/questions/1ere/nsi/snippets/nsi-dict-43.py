d1 = {"a": 1, "b": 2}
d2 = {"b": 3, "c": 4}
communs = []
for k in d1:
    if k in d2:
        communs.append(k)
print(communs)
