.DEFAULT_GOAL := run
PYTHON ?= python3
MODE ?= debug
SUITE ?= swift
FILTER ?=
CATEGORY ?=
RELAUNCH ?= 0
# Not ?=, so a variable left in the shell can't turn a preview into a deletion.
APPLY = 0
VENV = 0
export MODE SUITE FILTER CATEGORY RELAUNCH APPLY VENV

.PHONY: run build companion test server logs help clean-artifacts
run build companion test server logs help:
	$(PYTHON) -B scripts/dev.py $@

clean-artifacts:
	$(PYTHON) -B scripts/clean_artifacts.py
