scores = {"Alice": 14, "Bob": 16, "Charles": 12}
meilleur = ""
note_max = -1
for nom in scores:
    if scores[nom] > note_max:
        note_max = scores[nom]
        meilleur = nom
print(meilleur)
