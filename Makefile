.PHONY: up down logs reset chat seed-only test ci \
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

test:
	PYTHONPATH=src pytest -q

ci:
	python scripts/ci_validate.py
	$(MAKE) test
