s = "nsi"
res = ""
for c in s:
    if c not in "aeiouy":
        res = res + c
print(res)
