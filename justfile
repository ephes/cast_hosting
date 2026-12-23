default:
    @just --list

install:
    uv sync

lint:
    uv run ruff check .
    uv run ruff format --check .

format:
    uv run ruff check --fix .
    uv run ruff format .

test *ARGS:
    uv run pytest {{ARGS}}

check: lint test

manage *ARGS:
    uv run python manage.py {{ARGS}}

# Serve a local instance on http://localhost:8000 (needs .env, see README.md)
dev:
    uv run python manage.py migrate
    uv run python manage.py runserver
