.PHONY: up down logs reset chat seed-only test ci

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

test:
	PYTHONPATH=src pytest -q

ci:
	python scripts/ci_validate.py
	$(MAKE) test
