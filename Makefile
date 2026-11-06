.PHONY: help up down logs test lint fmt ingest backfill load rebuild

help:
	@echo "up|down|logs        docker compose lifecycle"
	@echo "test|lint|fmt       pytest / ruff check / ruff format"
	@echo "ingest SRC=edgar CIK=... [DATE=...]     run one ingest (SRC=edgar|symbols)"
	@echo "backfill FROM=... TO=... [DATASETS=...] backfill ownership over a date range"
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
	python -m src.cli ingest $(SRC) $(if $(CIK),--cik $(CIK)) $(if $(DATE),--date $(DATE))

backfill:
	python -m src.cli backfill-ownership --start $(FROM) --end $(TO) $(if $(DATASETS),--datasets $(DATASETS))

load:
	python -m src.cli load $(DATASET) --date $(DATE)

rebuild:
	python -m src.cli rebuild-clickhouse
