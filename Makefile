UV_CACHE_DIR ?= /tmp/carlo-uv-cache
export UV_CACHE_DIR

.PHONY: install migrate bootstrap-admin build prod-check prod-api api worker ui test deploy status logs stop undeploy mac-check discovery-cli

install:
	cd backend && uv sync
	cd frontend && npm ci

migrate:
	cd backend && uv run alembic upgrade head

bootstrap-admin:
	cd backend && uv run python -m carlo.admin

build:
	cd frontend && npm run build

discovery-cli:
	mkdir -p dist/carlo-discovery
	CGO_ENABLED=0 GOOS=darwin GOARCH=arm64 go -C cli/discovery build -trimpath -o ../../dist/carlo-discovery/carlo-discovery-darwin-arm64 .
	CGO_ENABLED=0 GOOS=linux GOARCH=amd64 go -C cli/discovery build -trimpath -o ../../dist/carlo-discovery/carlo-discovery-linux-amd64 .
	CGO_ENABLED=0 GOOS=windows GOARCH=amd64 go -C cli/discovery build -trimpath -o ../../dist/carlo-discovery/carlo-discovery-windows-amd64.exe .

prod-check:
	cd backend && uv run python -m carlo.production

mac-check:
	cd backend && uv run python -c 'from carlo.production import report_mac_checks; raise SystemExit(0 if report_mac_checks() else 1)'

prod-api: build prod-check
	cd backend && uv run uvicorn carlo.main:app --log-config logging.ini --host "$${CARLO_BIND_HOST:-127.0.0.1}" --port "$${CARLO_PORT:-8000}"

api:
	cd backend && uv run uvicorn carlo.main:app --log-config logging.ini --reload

worker:
	cd backend && uv run python -m carlo.worker

ui:
	cd frontend && npm run dev

# Mirror carlo-service.sh: prefer the npm-global Pi over an earlier PATH wrapper (e.g. Homebrew).
NPM_GLOBAL_BIN := $(shell npm prefix -g 2>/dev/null)/bin
ifneq ($(wildcard $(NPM_GLOBAL_BIN)/pi),)
test: export PATH := $(NPM_GLOBAL_BIN):$(PATH)
endif

test:
	node --test extensions/*.test.mjs
	cd backend && .venv/bin/python -m compileall -q carlo
	cd backend && .venv/bin/python -m pytest -q
	cd backend && .venv/bin/python -m alembic check
	cd frontend && npm test
	cd frontend && npm run build

deploy:
	@CARLO_SOURCE_ROOT="$(CURDIR)" CARLO_UV_BIN="$$(command -v uv)" CARLO_NPM_BIN="$$(command -v npm)" ./scripts/deploy.sh deploy

status:
	@./scripts/deploy.sh status

logs:
	@./scripts/deploy.sh logs

stop:
	@./scripts/deploy.sh stop

undeploy:
	@./scripts/deploy.sh undeploy
