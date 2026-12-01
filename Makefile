PYTEST := .venv/bin/pytest
ISORT := .venv/bin/isort
RUFF := .venv/bin/ruff

.PHONY: lint format test

lint:
	$(ISORT) --check-only .
	$(RUFF) check .
	$(RUFF) format --check .

format:
	$(ISORT) .
	$(RUFF) check --fix .
	$(RUFF) format .

test:
	$(PYTEST)
