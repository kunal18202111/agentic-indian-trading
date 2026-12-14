.PHONY: setup test backend frontend backtest paper up down migrate

setup:
	python3 scripts/setup.py

test:
	cd backend && ../.venv/bin/python -m pytest -q

backend:
	cd backend && ../.venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port 8000

frontend:
	cd frontend && npm run dev

backtest:
	.venv/bin/python scripts/backtest.py --store

paper:
	.venv/bin/python scripts/paper_trade.py

migrate:
	cd backend && ../.venv/bin/python -m alembic upgrade head

up:
	docker compose -f infrastructure/docker-compose.yml up -d --build

down:
	docker compose -f infrastructure/docker-compose.yml down
