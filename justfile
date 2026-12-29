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
    just test-guestcache

# Its tests bring a Wagtail site of their own, without django-cast
test-guestcache *ARGS:
    cd packages/wagtail-guestcache && uv run --project ../.. pytest {{ARGS}}

# The same tests on a PostgreSQL server that exists only for them (needs initdb and pg_ctl)
test-postgres *ARGS:
    #!/usr/bin/env bash
    set -euo pipefail
    export LC_ALL=C
    dir=$(mktemp -d /tmp/cast-hosting-pg.XXXXXX)
    trap 'pg_ctl -D "$dir/data" -m immediate stop >/dev/null || true; rm -rf "$dir"' EXIT
    initdb -D "$dir/data" -E UTF8 --auth=trust >/dev/null
    pg_ctl -D "$dir/data" -w -l "$dir/log" -o "-c listen_addresses='' -k $dir -c fsync=off" start >/dev/null
    GUESTCACHE_TEST_PG="$dir:5432" just test-guestcache {{ARGS}}
    SITE_PACKAGE_TEST_PG="$dir" uv run pytest tests/test_site_package.py -k nothing_is_lost

check: lint test

manage *ARGS:
    uv run python manage.py {{ARGS}}

# Serve a local instance on http://localhost:8000 (needs .env, see README.md)
dev:
    uv run python manage.py migrate
    uv run python manage.py runserver
