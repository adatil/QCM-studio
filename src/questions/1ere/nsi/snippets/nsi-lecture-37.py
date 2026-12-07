cles = ["pomme", "poire", "banane"]
prix = [2, 3, 1]
stock = {}
for i in range(len(cles)):
    stock[cles[i]] = prix[i]
print("poire" in stock, 3 in stock)
