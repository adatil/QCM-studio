def rendu_glouton(somme, pieces):
    rendu = []
    for p in pieces:
        while somme >= p:
            rendu.append(p)
            somme -= p
    return rendu
