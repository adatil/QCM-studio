d = {"A": 10, "B": 20}
for cle in ["A", "C"]:
    if cle in d:
        d[cle] = d[cle] + 1
    else:
        d[cle] = 1
print(d["A"], d["C"])
