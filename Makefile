# SchoolSync: works with only Python 3.11+ and PostgreSQL 16 (no Docker).
# Settings come from environment variables (or local .env if present).

ifeq ($(OS),Windows_NT)
	VENV_BIN := .venv/Scripts
	PYTHON := $(VENV_BIN)/python.exe
	ALEMBIC := $(VENV_BIN)/alembic.exe
	UVICORN := $(VENV_BIN)/uvicorn.exe
	PYTEST := $(VENV_BIN)/pytest.exe
	SYS_PYTHON := python
else
	VENV_BIN := .venv/bin
	PYTHON := $(VENV_BIN)/python
	ALEMBIC := $(VENV_BIN)/alembic
	UVICORN := $(VENV_BIN)/uvicorn
	PYTEST := $(VENV_BIN)/pytest
	SYS_PYTHON := python3
endif

.PHONY: setup migrate seed run test

setup:    ## create a virtual environment and install dependencies
	@test -d .venv || $(SYS_PYTHON) -m venv .venv
	$(PYTHON) -m pip install --upgrade pip
	$(PYTHON) -m pip install -e ".[dev]" -r tests/public/requirements.txt

migrate:  ## create every table your service needs, on an empty database
	$(ALEMBIC) upgrade head

seed:     ## load the raw rows (term 1)
	$(PYTHON) seed/load_seed.py

run:      ## start the API on http://localhost:8000
	$(UVICORN) schoolsync.main:app --host 0.0.0.0 --port 8000

test:     ## run unit tests, database integration tests, then tests/public
	$(PYTHON) scripts/run_tests.py
