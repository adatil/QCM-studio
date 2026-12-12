# SPDX-License-Identifier: AGPL-3.0-or-later
# Makefile pour QCM Studio
#
# Compilation hors du dossier du code (aucun fichier écrit dans l'application) :
#   make -C <build_dir> -f <app>/Makefile prepare DATA_DIR=<workspace>/data CLASS=… SKIP_IMPORTS=1
# Les gabarits (core/, src/, catalogue_template.tex) sont trouvés via TEXINPUTS ; les fichiers
# générés (main.tex, questions_imports.tex, layout.csv, PDF…) restent dans le dossier courant.

# Racine de l'application (dossier de ce Makefile, avec « / » final)
MAKEFILE_DIR := $(dir $(abspath $(lastword $(MAKEFILE_LIST))))
APP_DIR ?= $(MAKEFILE_DIR)
# Espace de travail : listes d'élèves et banque de questions.
# La banque réelle vit hors du dépôt (ex. ~/QCM-Studio/banque, dépôt Git privé) : l'application
# passe toujours BANQUE_DIR explicitement. Défaut de développement : la banque de démo du dépôt.
#   make lint BANQUE_DIR=~/QCM-Studio/banque   # linter la banque personnelle
DATA_DIR ?= $(APP_DIR)data
BANQUE_DIR ?= $(APP_DIR)demo/banque

# « . » (dossier de build) d'abord, puis l'application, puis les chemins TeX par défaut (« : » final)
export TEXINPUTS := .:$(APP_DIR):$(APP_DIR)core//:$(APP_DIR)src//:$(TEXINPUTS)

# Interpréteur du venv (repli sur python3 si .venv est absent)
PYTHON := $(if $(wildcard $(APP_DIR).venv/bin/python),$(APP_DIR).venv/bin/python,python3)
CLEAN_SCRIPT = $(APP_DIR)scripts/clean_csv.py
PDFLATEX = pdflatex -interaction=nonstopmode -halt-on-error
SRC = main.tex
TEMP_CSV = students.csv
IMPORTS_TEX = questions_imports.tex

# Paramètres par défaut
SUBJECT ?= maths
# Domaine de la matière (sous-catégorie, ex. DOMAIN=automatismes pour les automatismes de maths)
DOMAIN ?=
THEMES ?= maths/1
SHUFFLE ?= 0
LEVEL ?= 2nde
COLUMNS ?= 1
SPACING ?= 3
SHOWTHEMES ?= 1
FIXED ?= 1

.PHONY: all prepare catalogue clean stats help csv imports lint lint-target test ruff aidememoire

all: help

help:
	@echo "Logiciel de Pilotage AMC-QCM"
	@echo "Usage : make prepare CLASS=xxx LEVEL=2nde SUBJECT=yyy THEMES=t1/n1,t2/n2 [SHUFFLE=1] [DOMAIN=automatismes]"
	@echo "        make lint   (banque BANQUE_DIR, défaut demo/banque)   |   make test   (suite de tests)   |   make ruff   (qualité Python)"

# Force 3eme pour l'histoire si non spécifié
ifeq ($(SUBJECT),histoire)
  ifeq ($(LEVEL),2nde)
    LEVEL = 3eme
  endif
endif

imports:
ifeq ($(SKIP_IMPORTS),1)
	@echo "Utilisation du fichier d'imports personnalisé généré par l'interface."
else
	@rm -f $(IMPORTS_TEX) catalogue_insertions.tex
	@echo "Recherche des questions pour $(LEVEL)/$(SUBJECT)..."
	@echo "% Fichier généré automatiquement" > $(IMPORTS_TEX)
	@find "$(BANQUE_DIR)/$(LEVEL)/$(SUBJECT)" -name "*.tex" | sort | sed 's|^|\\input{|;s|$$|}|' >> $(IMPORTS_TEX)
	@if [ ! -s $(IMPORTS_TEX) ]; then \
		echo "Attention : Aucun fichier trouvé dans $(BANQUE_DIR)/$(LEVEL)/$(SUBJECT)/"; \
		echo "% Aucun fichier trouvé" >> $(IMPORTS_TEX); \
	fi
endif

csv:
	@if [ -z "$(CLASS)" ]; then echo "Erreur : CLASS manquant"; exit 1; fi
	$(PYTHON) $(CLEAN_SCRIPT) "$(DATA_DIR)/$(CLASS).csv" "$(DATA_DIR)/$(CLASS)_amc.csv"

prepare: lint-target imports
	@if [ -z "$(CLASS)" ]; then echo "Erreur : CLASS manquant"; exit 1; fi
	@echo "Préparation $(SUBJECT) pour $(CLASS) (Niveau $(LEVEL))..."
	$(PYTHON) $(CLEAN_SCRIPT) "$(DATA_DIR)/$(CLASS).csv" $(TEMP_CSV)
ifeq ($(SKIP_IMPORTS),1)
	$(PDFLATEX) -jobname=main main
	$(PDFLATEX) -jobname=main main
else
	$(PDFLATEX) -jobname=main "\providecommand{\targetclasse}{$(CLASS)}\providecommand{\targetsubject}{$(SUBJECT)}\providecommand{\targetdomain}{$(DOMAIN)}\providecommand{\targetthemes}{$(THEMES)}\providecommand{\globalshuffle}{$(SHUFFLE)}\providecommand{\targetcolumns}{$(COLUMNS)}\providecommand{\targetspacing}{$(SPACING)}\providecommand{\showthemes}{$(SHOWTHEMES)}\providecommand{\fixedselection}{$(FIXED)}\input{main}"
	$(PDFLATEX) -jobname=main "\providecommand{\targetclasse}{$(CLASS)}\providecommand{\targetsubject}{$(SUBJECT)}\providecommand{\targetdomain}{$(DOMAIN)}\providecommand{\targetthemes}{$(THEMES)}\providecommand{\globalshuffle}{$(SHUFFLE)}\providecommand{\targetcolumns}{$(COLUMNS)}\providecommand{\targetspacing}{$(SPACING)}\providecommand{\showthemes}{$(SHOWTHEMES)}\providecommand{\fixedselection}{$(FIXED)}\input{main}"
endif
	mv main.pdf "subject_$(CLASS)_$(SUBJECT).pdf"
	@echo "[OK] Sujet généré : subject_$(CLASS)_$(SUBJECT).pdf"

catalogue: lint-target imports
	@echo "DEBUG: LEVEL=$(LEVEL) SUBJECT=$(SUBJECT)"
	@if [ ! -d "$(BANQUE_DIR)/$(LEVEL)/$(SUBJECT)" ]; then \
		echo "Erreur : Le répertoire $(BANQUE_DIR)/$(LEVEL)/$(SUBJECT) n'existe pas."; \
		exit 1; \
	fi
	@echo "Génération du catalogue visuel pour $(THEMES)..."
	$(PDFLATEX) -jobname=catalogue "\providecommand{\targetthemes}{$(THEMES)}\input{catalogue_template}"
	$(PDFLATEX) -jobname=catalogue "\providecommand{\targetthemes}{$(THEMES)}\input{catalogue_template}"
	@if [ -n "$(THEME)" ]; then \
		mv catalogue.pdf catalogue_$(THEME).pdf; \
		echo "[OK] Catalogue généré : catalogue_$(THEME).pdf"; \
	else \
		mv catalogue.pdf catalogue_$(SUBJECT).pdf; \
		echo "[OK] Catalogue généré : catalogue_$(SUBJECT).pdf"; \
	fi

# Linter global (toute la banque : détection des ID dupliqués inter-matières)
lint:
	@$(PYTHON) $(APP_DIR)scripts/linter.py --banque "$(BANQUE_DIR)"

# Linter limité au niveau/matière ciblés (utilisé par prepare et catalogue) :
# une erreur dans une autre matière ne bloque plus la génération.
lint-target:
	@$(PYTHON) $(APP_DIR)scripts/linter.py --banque "$(BANQUE_DIR)" --level "$(LEVEL)" --subject "$(SUBJECT)"

# Suite de tests complète (pytest si installé, sinon unittest + tests style pytest)
test:
	@$(PYTHON) -B $(APP_DIR)scripts/run_tests.py

# Qualité du code Python (ruff : .venv si requirements-dev.txt installé, sinon uvx)
ruff:
	@if [ -x "$(APP_DIR).venv/bin/ruff" ]; then "$(APP_DIR).venv/bin/ruff" check "$(APP_DIR)."; \
	else uvx ruff@0.17.6 check "$(APP_DIR)."; fi

clean:
	@echo "Nettoyage..."
	rm -f *.aux *.log *.out *.amc current_students.csv questions_imports.tex manual_questions_filter.tex catalogue_insertions.tex
	rm -f subject_*.pdf catalogue_*.pdf aide_memoire.pdf

aidememoire:
	$(PDFLATEX) -jobname=aide_memoire aide_memoire
	$(PDFLATEX) -jobname=aide_memoire aide_memoire
	@echo "[OK] Aide-mémoire généré : aide_memoire.pdf"

stats:
	@echo "Classes disponibles :"
	@find "$(DATA_DIR)" -name "*.csv" ! -name "*_amc.csv" -exec basename {} .csv \;
