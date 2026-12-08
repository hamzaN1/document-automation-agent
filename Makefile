.PHONY: install dev test lint format dataset eval-baseline eval-llm docker

install:
	pip install -e ".[dev,sheets]"

dev:
	docflow serve --reload

test:
	pytest -q

lint:
	ruff check . && ruff format --check .

format:
	ruff check --fix . && ruff format .

dataset:
	python -m evals.synth --n 60

eval-baseline: dataset
	python -m evals.run_eval --extractor baseline

eval-llm: dataset
	python -m evals.run_eval --extractor openai

docker:
	docker compose up --build
