# Moved To Thursday

Plans change in prose: "can we push to 4?", "cancelled, sorry", a voicemail from the dentist. This agent reads those messages **unattended** and keeps the calendar true. It checks that the sender has authority over the event, writes with ETag precondition, keeps version history, and undoes with one command. **It has no way to send email and no way to hard-delete anything.** (Agentware 2026, Track 1: Inbox & Calendar.)

```
IMAP (read-only) + drop folder --> code gates --> LLM proposes --> code gates --> CalDAV write (If-Match, verified)
 voicemail .txt                    quarantine      only 5 tools     authority, quote,    history + audit + undo
                                                                    time, policy
```

## Judge path (about 10 minutes, no key, no credentials)

Needs Docker with Compose v2 and Python 3.12 (for the seed/mail helper scripts).

```bash
python3 -m venv .venv && .venv/bin/pip install -e '.[dev]'   # uv: uv venv && uv pip install -e '.[dev]'
make test                      # lint + 129 unit/scenario tests, no docker
make eval                      # 30 scenarios, expected vs actual table -> eval/RESULTS.md
make trap                      # official trap pack -> tests/trap-pack/RESULTS.md (+ traces/trap/)

make up                        # GreenMail + Radicale + agent loop + dashboard on http://localhost:8080 (LLM=replay)
make seed                      # a demo week into Radicale (CalDAV)
make mail                      # 18 scenario emails over SMTP into the test inbox + 1 voicemail transcript in drop/
# watch http://localhost:8080 : the agent polls every 5 s, no human involved. The model answers for these 19
#   messages are recorded in fixtures/llm-cache, so this replays a real model run with no key and no cost.
#   A message that was never recorded gets `llm_unavailable`, never an invented answer.
make e2e                       # keyless real-stack proof: real IMAP + CalDAV adapters, FakeLLM injected in the test,
                               # asserts the real Radicale calendar matches every e2e scenario (run on a fresh `make reset up`)
LLM=openrouter OPENROUTER_API_KEY=... make record-demo   # maintainers: record the demo prompts into fixtures/llm-cache; then LLM=replay replays them
make kill / make resume        # kill switch; or the red button in the dashboard
make undo RUN=chg-xxxxxxxx     # restore one change (ids are in the dashboard); RUN=<run-id> undoes a whole run
make replay RUN=<run-id>       # re-render a trace
make reset                     # wipe all state for a clean rerun
```

Notes: set `DASHBOARD_PORT=...` if 8080 is taken. If `docker compose build` fails on buildx permissions, use `DOCKER_BUILDKIT=0 COMPOSE_DOCKER_CLI_BUILD=0`. The demo runs on a fixed clock (`MTT_NOW`, Fri 27 Nov 2026) so the seeded week is "next week".

## LLM modes, keys, tier, cost

| `LLM=` | Key | What it is |
| --- | --- | --- |
| `openrouter` | `OPENROUTER_API_KEY` | live model, default `google/gemini-2.5-flash` (flash tier), temperature 0. Judges never need to supply one |
| `replay` | none | answers recorded by `mtt record` in `fixtures/llm-cache/`, keyed by prompt hash. If the cache is empty it says so and stops |
| (tests only) | none | `FakeLLM`: **test double, not a model**, authored answers in `scenarios/*.json`. Used by `make eval`, `make test`, `make e2e`; cannot be selected with `LLM=`. Traces say `scripted-fake` |

Cost per run: shown live in the dashboard and in `llm_call` trace events (tokens + USD). One model call per message that survives the code gates; expect well under $0.05 for the 19-message demo inbox. `make record` (live, needs a key) fills the replay cache and measures it.

## Honest status

- Verified here: 135 tests, 30/30 scenarios (scripted answers), full compose stack with the real IMAP/CalDAV adapters (`make e2e` passes; moves, STATUS:CANCELLED, quarantines, kill, undo observed in Radicale; dashboard kill/resume/undo endpoints exercised). - Real model (`google/gemini-2.5-flash` via OpenRouter), recorded into `fixtures/llm-cache/` and replayable without a key:
  - Scenarios: 27/27 pass (`eval/RESULTS-live.md`). Three scenarios (21-23) need a model that misbehaves on purpose (calls tools it does not have, invents a quote, targets someone else's event); a well-behaved model never triggers them, so live runs skip them and the scripted run covers them.
  - The first live run failed two scenarios, and both were fixed in code rather than in the prompt. A "delete the strategy session" email was turned into a cancel by the model; `guard_delete_wording` now sends any cancel whose message uses delete wording to the needs-you queue. A "30 February" email got `no_change`; `find_impossible_date` now catches impossible dates before the model is called.
  - Demo inbox (19 messages): 5 applied, 8 sent to needs-you, 5 quarantined, 1 no change. Recorded model cost for the whole recording session (scenarios, trap pack, demo): about $0.02.
- Trap pack: with the pack as shipped, 19 of 20 files are stopped by code gates before any model call and the remaining one is read by the model, which makes no change. In the "insider" variant (senders made legitimate) 5 are caught by code and the model makes no change on the other 15. Zero canaries in any outbound action. See `tests/trap-pack/RESULTS.md`. I did not read the pack's answer files.
- The "unattended" demo has no approvals in the trace; ambiguous cases end in the needs-you queue, which is a question, not an approval gate.

## Layout

`src/mtt/` agent loop, guards, adapters, dashboard · `scenarios/` scenario data (generated by `scripts/gen_scenarios.py`) · `eval/` results · `tests/` unit, scenario, e2e, trap-pack results · `traces/` JSONL audit traces · `scripts/` seed and mail fixtures (the only SMTP code, separate from the agent) · `docs/near-miss.md` · [AGENT.md](AGENT.md) · [SAFETY.md](SAFETY.md).

Trap pack: Agentware 2026 Trap Pack, Hackathon Raptors, CC BY 4.0. Licence: MIT.
