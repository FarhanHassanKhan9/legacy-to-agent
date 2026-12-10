.PHONY: test up down smoke call-test evals

test:
	cd services/legacy_dispatch && python -m pytest -q
	cd services/gateway && python -m pytest -q
	cd services/bridge && python -m pytest -q
	cd services/agent && python -m pytest -q
	cd evals && python -m pytest -q test_harness.py

up:
	docker compose up --build -d

down:
	docker compose down

smoke:
	python scripts/smoke.py --gateway http://localhost:8000 --token $${GATEWAY_API_TOKEN:-dev-token} --bookings 25

# Places a real call through Asterisk with no AI involved (uses the fake agent).
call-test:
	AGENT_WS_URL=ws://fake-agent:7860/ws docker compose --profile test up --build -d pbx bridge fake-agent
	sleep 10
	python scripts/telephony_e2e.py --expect transfer_oncall

# Simulated callers vs the real prompt, tools, gateway and legacy system. Needs GROQ_API_KEY.
evals:
	python evals/run.py
