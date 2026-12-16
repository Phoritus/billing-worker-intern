CHAOS_KILL_RATE ?= 0.04

.PHONY: install provider seed worker report test \
        docker-build docker-provider docker-seed docker-worker docker-report docker-test docker-down

## Local (activate your virtualenv first)

install:
	pip install -e ".[dev]"

provider:          ## run the mock payment provider on :8099 (foreground)
	billing provider

seed:              ## reset the queue and create 200 charge jobs
	billing seed --reset

worker:            ## process the queue until it is empty
	CHAOS_KILL_RATE=$(CHAOS_KILL_RATE) billing run --drain

report:
	billing report

test:
	pytest -q

## Docker

docker-build:
	docker compose build

docker-provider:   ## start the mock provider in the background
	docker compose up -d --wait provider

docker-seed:
	docker compose run --rm worker billing seed --reset

docker-worker:
	docker compose run --rm worker

docker-report:
	docker compose run --rm --no-deps worker billing report

docker-test:
	docker compose run --rm --no-deps worker pytest -q -p no:cacheprovider

docker-down:
	docker compose down -v
