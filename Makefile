# Safari Quote Assistant — developer tasks
# Override the interpreter used to create the venv with: make install PYTHON=/path/to/python3.12
PYTHON ?= $(shell command -v python3.12 2>/dev/null || command -v python3 2>/dev/null || command -v python)

# Windows venvs use Scripts/, POSIX venvs use bin/
ifneq ($(wildcard .venv/Scripts),)
VENV_BIN := .venv/Scripts
else ifeq ($(OS),Windows_NT)
VENV_BIN := .venv/Scripts
else
VENV_BIN := .venv/bin
endif
PY := $(VENV_BIN)/python

.PHONY: install dev test lint format seed migrate run

install:
	$(PYTHON) -m venv .venv
	$(PY) -m pip install -U pip
	$(PY) -m pip install -e ".[dev]"

migrate:
	$(VENV_BIN)/alembic upgrade head

seed: migrate
	$(PY) -m app.seed

dev:
	$(PY) -m uvicorn app.main:app --reload --host 127.0.0.1 --port 8000

run:
	$(PY) -m uvicorn app.main:app --host 0.0.0.0 --port 8000

test:
	$(PY) -m pytest -q

lint:
	$(VENV_BIN)/ruff check .
	$(VENV_BIN)/ruff format --check .

format:
	$(VENV_BIN)/ruff format .
	$(VENV_BIN)/ruff check --fix .
