-include .env
export DEV_PG_PORT DEV_MINIO_PORT DEV_MINIO_CONSOLE_PORT DEV_NUMBER DEV_FALLBACK_E164
ifdef NGROK_AUTHTOKEN
export NGROK_AUTHTOKEN
endif
voice_host = $$(cd server && uv run python -c 'from urllib.parse import urlsplit; from kahiye.core.settings import load_settings; print(urlsplit(load_settings().voice_base_url or "").hostname or "")')

.PHONY: up down db dev tunnel call lint test ci image gen web web-test web-e2e lighthouse

up:
	docker compose -f compose.dev.yml up -d --wait

down:
	docker compose -f compose.dev.yml down

db:
	docker compose -f compose.dev.yml up -d --wait
	cd server && uv run kahiye bootstrap-db
	cd server && uv run kahiye migrate
	@host="$(voice_host)"; test -n "$$host" || { echo "set KAHIYE_VOICE_BASE_URL in server/.env" >&2; exit 1; }; cd server && uv run kahiye platform-settings allowlist add "$$host" --adr 0001
	@test -n "$(DEV_NUMBER)" || { echo "set DEV_NUMBER in the repository-root .env" >&2; exit 1; }
	cd server && uv run kahiye seed-dev --number "$(DEV_NUMBER)" --fallback-e164 "$(DEV_FALLBACK_E164)"

dev:
	docker compose -f compose.dev.yml up -d --wait
	uv run --project server honcho -e /dev/null -f Procfile.dev start

tunnel:
	@host="$(voice_host)"; test -n "$$host" || { echo "set KAHIYE_VOICE_BASE_URL in server/.env" >&2; exit 1; }; ngrok http 8101 --url "https://$$host"

call: export DEV_API_KEY := $(DEV_API_KEY)
call:
	@test -n "$$DEV_API_KEY" || { echo "set DEV_API_KEY in the repository-root .env" >&2; exit 1; }
	@test -n "$(TO)" || { echo "usage: make call TO=<e164>" >&2; exit 2; }
	@printf 'Authorization: Bearer %s\n' "$$DEV_API_KEY" | curl -sS -H @- -H "Idempotency-Key: $$(uuidgen)" -H 'Content-Type: application/json' -d '{"to": "$(TO)"}' http://127.0.0.1:8000/v1/calls

lint:
	cd server && uv run ruff check . && uv run ruff format --check . && uv run pyright && uv run lint-imports

test:
	cd server && uv run pytest

ci:
	cd server && uv lock --check && uv sync --frozen && uv run --frozen ruff check . && uv run --frozen ruff format --check . && uv run --frozen pyright && uv run --frozen lint-imports && uv run --frozen pytest
	cd server && uv run --frozen kahiye schemas export && git diff --exit-code ../contracts/
	docker build -t kahiye:ci server
	docker run --rm kahiye:ci --help

gen:
	cd server && uv run kahiye schemas export
	yarn --cwd web gen:api

web:
	yarn --cwd web dev

web-test:
	cd web && yarn typecheck && yarn lint && yarn test

web-e2e:
	cd web && yarn e2e

lighthouse:
	cd web && PW_KEEP_STACK=1 yarn e2e && yarn lighthouse; status=$$?; yarn e2e:down; exit $$status

image:
	docker build -t kahiye:dev server
