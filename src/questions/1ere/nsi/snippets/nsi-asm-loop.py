# Boucle de sommation assembleur
MOV R0, #0
MOV R1, #1
loop:
CMP R1, #4
BGE fin
ADD R0, R0, R1
ADD R1, R1, #1
B loop
fin:
HALT
