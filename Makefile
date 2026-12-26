# Recipes are single cross-platform commands, so each one also works without make.
.PHONY: install run run-vulnerable lint test demo-vulnerable demo-secure demo-ollama attacks

install:
	uv sync

run: export SECURITY_MODE := secure
run:
	uv run python -m app.main

run-vulnerable: export SECURITY_MODE := vulnerable
run-vulnerable: export HOST := 127.0.0.1
run-vulnerable:
	uv run python -m app.main

lint:
	uv run ruff check .
	uv run ruff format --check .
	uv run mypy app attacks

test:
	uv run pytest

# Both modes, fresh temporary servers and databases.
attacks:
	uv run python -m attacks.run_all

demo-vulnerable:
	uv run python -m attacks.run_all --mode vulnerable --save

demo-secure:
	uv run python -m attacks.run_all --mode secure --save

demo-ollama:
	uv run python -m attacks.run_all --ollama
