L = [5, 2, 8, 1]
m = L[0]
for i in range(1, len(L)):
    if L[i] > m:
        m = L[i]
print(m)
