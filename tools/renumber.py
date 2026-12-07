#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
import sys
import re
import os

def renumber_file(filepath, prefix):
    if not os.path.exists(filepath):
        print(f"Error: File {filepath} not found.")
        return

    with open(filepath, 'r', encoding='utf-8') as f:
        content = f.read()

    # Regex to find \begin{question}{ID} or \begin{questionmult}{ID}
    # Group 1: 'mult' or None, Group 2: existing ID
    pattern = re.compile(r'(\\begin\{question(mult)?\})\{(.*?)\}')
    
    matches = list(pattern.finditer(content))
    if not matches:
        print(f"No questions found in {filepath}.")
        return

    new_content = content
    # We iterate backwards to avoid position shift issues
    for i, match in enumerate(reversed(matches)):
        # i goes from N-1 down to 0, but we want the questions numbered 1 to N
        # Since we reversed the list, index in the original list is len(matches) - 1 - i
        q_num = len(matches) - i
        new_id = f"{prefix}-{q_num:02d}"
        
        full_match = match.group(0) # \begin{question}{old-id}
        opening = match.group(1)   # \begin{question}
        
        replacement = f"{opening}{{{new_id}}}"
        
        # Replace only the specific occurrence
        start, end = match.span()
        new_content = new_content[:start] + replacement + new_content[end:]

    with open(filepath, 'w', encoding='utf-8') as f:
        f.write(new_content)

    print(f"Success: Renumbered {len(matches)} questions in {filepath} with prefix '{prefix}'.")

if __name__ == "__main__":
    if len(sys.argv) < 3:
        print("Usage: python3 renumber.py <file.tex> <prefix>")
        sys.exit(1)
    
    renumber_file(sys.argv[1], sys.argv[2])
