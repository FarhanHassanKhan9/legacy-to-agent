.PHONY: test up down smoke

test:
	cd services/legacy_dispatch && python -m pytest -q
	cd services/gateway && python -m pytest -q

up:
	docker compose up --build -d

down:
	docker compose down

smoke:
	python scripts/smoke.py --gateway http://localhost:8000 --token $${GATEWAY_API_TOKEN:-dev-token} --bookings 25
