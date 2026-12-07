#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
import sys
import os

# Ajouter le répertoire de base au chemin Python
base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if base_dir not in sys.path:
    sys.path.insert(0, base_dir)

from utils.csv_helper import clean_csv

if __name__ == "__main__":
    if len(sys.argv) < 3:
        print("Usage: scripts/clean_csv.py <input_pronote.csv> <output_amc.csv>")
        sys.exit(1)
    try:
        clean_csv(sys.argv[1], sys.argv[2])
    except Exception as e:
        print(f"Erreur : {e}")
        sys.exit(1)
