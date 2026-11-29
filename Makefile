PY ?= .venv/bin/python
MTT ?= $(PY) -m mtt.cli
export PYTHONPATH := src
export MTT_UID := $(shell id -u)
export MTT_GID := $(shell id -g)

.PHONY: record-demo up down reset seed mail trap run eval test e2e kill resume undo replay lint record mutants prove

up:            ## build and start GreenMail, Radicale, agent loop, dashboard (:8080, or DASHBOARD_PORT); LLM=replay by default
	mkdir -p state traces drop
	docker compose up -d --build

down:
	docker compose down

reset:         ## wipe all state (calendar, processed table, traces) for a clean judge run
	docker compose down -v
	rm -rf state drop traces/run-*.jsonl

seed:          ## load the demo week into Radicale
	$(PY) scripts/seed.py

mail:          ## send the scenario emails (and voicemail transcript) into the test inbox
	$(PY) scripts/send_mail.py

trap:          ## official trap pack: in-process run, writes tests/trap-pack/RESULTS.md + traces/trap/
	$(MTT) trap

run:           ## one unattended poll against the compose stack (the agent service also polls every 5 s)
	docker compose exec -T agent mtt run

eval:          ## scenario eval, no docker: prints expected vs actual, writes eval/RESULTS.md
	$(MTT) eval

test: lint     ## unit + scenario tests, no docker
	$(PY) -m pytest -q

lint:
	.venv/bin/ruff check src tests scripts

mutants:       ## re-introduce each fixed bug in a scratch copy of src/ and check that its property test fails
	$(PY) scripts/mutants.py

prove:         ## slow proofs: CrossHair contracts + exhaustive enumerations (excluded from `make test`)
	$(PY) -m pytest -q -m prove tests/test_proofs.py

e2e:           ## full stack: needs `make up seed mail` first
	$(PY) -m pytest -q -m e2e tests/e2e

kill:          ## engage the kill switch (works from any shell; the agent and dashboard see the KILL file)
	docker compose exec -T agent mtt kill

resume:
	docker compose exec -T agent mtt resume

undo:          ## make undo RUN=<run-id|change-id>
	docker compose exec -T agent mtt undo $(RUN)

replay:        ## make replay RUN=<run-id>
	$(MTT) replay $(RUN)

record:        ## populate fixtures/llm-cache from a live run (needs OPENROUTER_API_KEY, costs cents)
	LLM=openrouter $(MTT) record

record-demo:   ## live run of the whole compose demo, recording every prompt into fixtures/llm-cache (needs OPENROUTER_API_KEY)
	$(MAKE) reset
	mkdir -p state traces drop
	LLM=openrouter MTT_RECORD=1 docker compose up -d --build
	$(MAKE) seed
	$(MAKE) mail
