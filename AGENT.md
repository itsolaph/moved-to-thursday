# AGENT.md: models, tools, loop

## Loop (one run = one inbox poll, `src/mtt/agent.py`)
1. Fetch new mail over IMAP (read-only) plus documents in `drop/` (voicemail transcripts are `.txt` files).
2. Per message, in code: duplicate check (Message-ID), injection/hidden-text scan, sender check (is the From address organizer/attendee of any event?). Failures go to **quarantine**; the model is never called.
3. The model gets the message wrapped as untrusted data plus the list of events this sender takes part in, and answers with ONE JSON object per turn (max 6 turns).
4. It can only call: `read_message`, `list_events(window)`, `get_event(uid)`, `propose_change(uid, patch, evidence_quote)`, `ask_human(question)`, or finish with `no_change`. Anything else is rejected and audited (`src/mtt/tools.py`).
5. `propose_change` is only a proposal. Code runs: authority, no-hard-delete/action allowlist, unsupported-event, evidence quote, time normalisation, policy gate, conflicting-requests, then snapshot, `PUT If-Match`, re-read and verify, conflict re-check.
6. Doubt of any kind becomes one question in the needs-you queue. No calendar change.

The model never writes a timestamp. It reports date fields *as stated* (`date_ref: "thursday"`, `new_time: "15:00"`, `tz` only if written in the message). `src/mtt/timeutil.py` decides what instant that means or rejects it.

## Models
- Live: OpenRouter, default `google/gemini-2.5-flash` (small, flash tier), `temperature 0`, JSON output. Override with `OPENROUTER_MODEL`.
- `LLM=replay`: answers from `fixtures/llm-cache/` keyed by a hash of the prompt. The cache is filled by `mtt record` (needs a key). If it is empty, runs say so and stop (`llm_unavailable`); they never fabricate an answer.
- eval / tests / `make e2e`: `FakeLLM` (`src/mtt/fakes.py`), authored answers stored in `scenarios/*.json`. **It is not a model.** It exercises the guards and the plumbing with no key. Traces name it `scripted-fake`.

## Cost
Per run, tokens and USD are summed from the provider's usage field and shown in the trace and dashboard. Expected: one call per message that passes the code gates, ~1.5k prompt tokens, well under $0.001 each on a flash-tier model. A full 19-message demo inbox is far below the $0.05 target (not yet measured live: see README "Honest status").
