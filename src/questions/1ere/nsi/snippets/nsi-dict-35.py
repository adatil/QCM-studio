phrase = "abracadabra"
d = {}
for c in phrase:
    if c not in d:
        d[c] = 1
    else:
        d[c] = d[c] + 1
print(d["a"])
