# Recipes are single cross-platform commands, so each one also works without make.
.PHONY: install run run-vulnerable lint test demo-vulnerable demo-secure demo-ollama attack

install:
	uv sync

run:
	SECURITY_MODE=secure uv run python -m app.main

run-vulnerable:
	SECURITY_MODE=vulnerable HOST=127.0.0.1 uv run python -m app.main

lint:
	uv run ruff check .
	uv run ruff format --check .
	uv run mypy app attacks

test:
	uv run pytest

# Both modes, fresh temporary servers and databases.
attack:
	uv run python -m attacks.run_all

demo-vulnerable:
	uv run python -m attacks.run_all --mode vulnerable --save

demo-secure:
	uv run python -m attacks.run_all --mode secure --save

demo-ollama:
	uv run python -m attacks.run_all --ollama
