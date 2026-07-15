.PHONY: help up down logs test lint fmt ingest backfill load rebuild

help:
	@echo "up|down|logs        docker compose lifecycle"
	@echo "test|lint|fmt       pytest / ruff check / ruff format"
	@echo "ingest DATE=YYYY-MM-DD SRC=stooq_eod   run one ingest job"
	@echo "backfill SRC=... FROM=... TO=...        backfill a date range"
	@echo "load DATASET=eod DATE=...               silver -> ClickHouse"
	@echo "rebuild             rebuild ClickHouse entirely from silver"

up:
	docker compose up -d

down:
	docker compose down

logs:
	docker compose logs -f --tail=100

test:
	pytest -q

lint:
	ruff check .

fmt:
	ruff format .

ingest:
	python -m src.cli ingest $(SRC) --date $(DATE)

backfill:
	python -m src.cli ingest $(SRC) --backfill $(FROM) $(TO)

load:
	python -m src.cli load $(DATASET) --date $(DATE)

rebuild:
	python -m src.cli rebuild-clickhouse
