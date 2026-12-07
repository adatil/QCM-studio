scores = {"Leo": 15, "Ana": 18, "Tom": 12}
selection = []
for nom in scores:
    if scores[nom] >= 15:
        selection.append(nom)
print(len(selection))
