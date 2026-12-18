.PHONY: install test lint eval demo serve data docker

PROVIDER ?= offline

install:
	pip install -e ".[dev]"

data:
	python data/generate.py

test:
	pytest -q

lint:
	ruff check .

eval:
	python evals/run_evals.py --provider $(PROVIDER) --gate --baseline evals/baseline_offline.json

demo:
	python -m onboard_agent.cli demo --provider $(PROVIDER)

serve:
	uvicorn onboard_agent.api:app --reload --port 8000

docker:
	docker compose up --build
