L = [2, 3, 5]
for i in range(len(L) - 1):
    L[i+1] = L[i] + L[i+1]
print(L)
