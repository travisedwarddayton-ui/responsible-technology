.PHONY: up down logs reset chat seed-only test docker-test ci \
        allinone allinone-up allinone-down allinone-logs

# ─── Multi-container legacy stack (vm-postgres / vm-falkordb / vm-service) ─

up:
	docker compose up -d --build
	@echo ""
	@echo "→ open http://localhost:8000/"
	@echo "→ tail logs:  make logs"

down:
	docker compose down

reset:
	docker compose down -v
	docker compose up -d --build

logs:
	docker compose logs -f service init

chat:
	@open http://localhost:8000/ 2>/dev/null || xdg-open http://localhost:8000/ 2>/dev/null || echo "open http://localhost:8000/"

seed-only:
	docker compose up init

# ─── Single-container deliverable (swats/virtual-marker) ──────────────────

allinone:
	docker compose -f docker-compose.allinone.yml up -d --build
	@echo ""
	@echo "→ open http://localhost:8001/"
	@echo "→ tail logs:  make allinone-logs"

allinone-up:
	docker compose -f docker-compose.allinone.yml up -d

allinone-down:
	docker compose -f docker-compose.allinone.yml down

allinone-logs:
	docker logs -f virtual-marker

# ─── Tests ────────────────────────────────────────────────────────────────

# Host-side fast tests — for pure-python units that don't need the DB.
test:
	PYTHONPATH=src pytest -q tests/test_dsl.py tests/test_merkle.py tests/test_vault.py

# Full suite — runs *inside* the live single-container against the real
# Postgres + FalkorDB + LangGraph. Installs pytest into the venv on first
# run (idempotent, ~5MB, one-time). The decisions tests are state-touching;
# fixtures roll back. Trust contract = red build if any assertion fails.
docker-test:
	@docker exec virtual-marker /opt/venv/bin/python -c "import pytest" 2>/dev/null \
		|| docker exec virtual-marker /opt/venv/bin/pip install -q pytest pytest-asyncio httpx
	docker exec -e VM_DECISIONS_REPLAY_ENABLED=1 virtual-marker \
		/opt/venv/bin/python -m pytest /app/tests/ -v --tb=short

ci:
	python scripts/ci_validate.py
	$(MAKE) docker-test
