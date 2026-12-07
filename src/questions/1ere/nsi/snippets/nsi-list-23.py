L = [10, 20, 30, 40, 50]
s = 0
for i in range(len(L)):
    if i % 2 == 0:
        s = s + L[i]
print(s)
