L = [10, 20, 30, 40]
cpt = 0
for i in range(1, len(L)):
    if L[i] > L[i-1]:
        cpt = cpt + 1
print(cpt)
