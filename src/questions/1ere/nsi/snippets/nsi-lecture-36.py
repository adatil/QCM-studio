a = 1
b = 2
for i in range(3):
    a, b = b, a + b
print(a, b)
