PY ?= .venv/bin/python
BIN := .venv/bin

.PHONY: venv install lint format test cov evaluate roi demo reports up down clean

venv:
	uv venv --python 3.12 .venv

install: venv
	uv pip install --python $(PY) -e ".[dev]"

lint:
	$(BIN)/ruff check .
	$(BIN)/ruff format --check .

format:
	$(BIN)/ruff check --fix .
	$(BIN)/ruff format .

test:
	$(PY) -m pytest

cov:
	$(PY) -m pytest --cov=smartfactory --cov-report=term-missing

evaluate:
	$(BIN)/smartfactory evaluate --seeds 50 --machines 2 --out reports

roi:
	$(BIN)/smartfactory roi --config config/roi_assumptions.toml --evaluation reports/evaluation_summary.json --out reports/roi.md

demo:
	$(BIN)/smartfactory --log-level ERROR demo --out reports/demo

reports: evaluate roi demo

up:
	docker compose up --build

down:
	docker compose down

clean:
	rm -rf .pytest_cache .ruff_cache data models reports/demo/*.sqlite* htmlcov .coverage
