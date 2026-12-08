# Local development without Docker for the app processes.
# Needs: uv, Node 20+, and a Postgres reachable at $(DATABASE_URL) (`make pg` starts one in Docker).

DATABASE_URL ?= postgresql://ctxhub:ctxhub@localhost:5432/ctxhub
export DATABASE_URL

# ANTHROPIC_API_KEY etc. from .env, if present
-include .env
export

.PHONY: help install pg hub playground deepagent web test lint build up down

help:
	@echo "make install     install Python (uv) and web (npm) dependencies"
	@echo "make pg          start Postgres 16 in Docker on :5432 (user/password/db: ctxhub)"
	@echo "make hub         hub API on :8000"
	@echo "make playground  playground agent on :8001 (seeds the demo agent)"
	@echo "make deepagent   Deep Agent playground (LangChain deepagents) on :8002"
	@echo "make web         web UI on :5173 (proxies /api → :8000, /agent → :8001, /deepagent → :8002)"
	@echo "make test        Python test suites (server, SDK, playground, deep agent)"
	@echo "make lint        ruff + TypeScript type check"
	@echo "make up / down   whole stack with docker compose on :8080"

install:
	uv sync
	cd web && npm ci

pg:
	docker run -d --name ctxhub-postgres -p 5432:5432 \
		-e POSTGRES_USER=ctxhub -e POSTGRES_PASSWORD=ctxhub -e POSTGRES_DB=ctxhub postgres:16-alpine

hub:
	CTXHUB_PUBLIC_URL=http://localhost:5173 uv run ctxhub-server --port 8000

playground:
	CTXHUB_API_URL=http://localhost:8000 PLAYGROUND_PUBLIC_URL=http://localhost:8001 \
		uv run ctxhub-playground --port 8001

deepagent:
	CTXHUB_API_URL=http://localhost:8000 DEEPAGENT_PUBLIC_URL=http://localhost:8002 \
		uv run ctxhub-deepagent --port 8002

web:
	cd web && npm run dev

test:
	uv run pytest

lint:
	uv run ruff check .
	cd web && npm run typecheck

build:
	cd web && npm run build

up:
	docker compose up --build

down:
	docker compose down
