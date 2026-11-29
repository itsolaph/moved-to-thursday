# Regression ledger: every fixed bug as a property test

Sources: the diff between the scaffold commit and the first full commit (`git diff 76f415d 678b27c -- src`), the build logs and the
progress notes. Each bug has a Hypothesis property in `tests/test_regression_props.py` over the *input family* that triggered it.
Example budgets are the default ones (derandomised, so a green run is reproducible); `MTT_PROP_SCALE=20 pytest tests/test_regression_props.py`
runs 20x more examples with fresh randomness.

`make mutants` (`scripts/mutants.py`) proves each test bites: it copies `src/` to a scratch directory, re-introduces the bug there,
runs the matching test (it must pass on the unmodified copy and fail on the mutant). The real tree is never modified.

| # | Bug that was fixed | Property (what is generated) | Examples | Mutant that re-introduces it | Result |
| --- | --- | --- | --- | --- | --- |
| B1 | egress log hook called `audit.emit(**d)` (TypeError on the first egress check) | arbitrary host / case / scheme / port / path / purpose through `Egress.check`; every check must land in the trace with host, allowed, purpose | 40 | `emit(**d)` | caught |
| B2 | `run_end` emitted `status=` twice (TypeError: no run ever ended cleanly) | runs of 0-4 messages (move / stranger / no_change); last event is `run_end` mirroring `RunSummary`; `seq` gapless | 8 | `status=S.status, **summary` | caught |
| B3 | hidden text inside `<p>` leaked (`<p>` was not on the element stack) | random nested HTML (div/li/td/section/p/span/b, closed and unclosed `<p>`), 13 hiding styles + `hidden` + `aria-hidden`; no hidden token may appear in visible text | 120 | `p` back in the "do not push" tuple | caught |
| B4 | kill state was cached in memory next to the file | op sequences (trigger / clear on 2 instances, external create / delete of the file); `engaged()` must equal "file exists" for both instances | 80 (+20 no-file) | `flag or file exists` | caught |
| B5 | "delete/remove/..." on a cancel became `STATUS:CANCELLED` | (a) stems x suffixes x case x separators x filler text on `guard_delete_wording`; (b) action allowlist over arbitrary strings; (c) end to end: delete wording + model proposes cancel -> `needs_you:no_hard_delete`, event untouched, no PUT | 150 / 150 / 25 | (a) whole-word-only regex, (b) agent passes `""` to the guard | caught (both) |
| B6 | impossible dates (30 Feb ...) reached the model | (a) month x day 0..40 x 2 word orders x ordinals x abbreviations vs the leap-year calendar, plus an exhaustive table over all 12 x 41 x 4 spellings; (b) end to end: impossible date -> `needs_you:time_impossible`, 0 model calls | 300 + 1968 exhaustive / 15 | Feb has 31 days; "Month day" order unchecked; check removed from the agent | caught (all 3) |
| B7 | `canary_token` pattern removed from the scanner (overfitting to the trap pack) | one phrase family per scanner pattern, whitespace / case variants, with and without canary strings; a canary string alone is never a finding; the family list must cover every scanner pattern | 150 / 100 | canary pattern re-added; one generic pattern renamed | caught (both) |
| B8 | one replay-cache miss aborted the whole queue | 2-4 messages with a random hit/miss subset in a real `ReplayLLM` cache: only the hits are processed, each miss has its own `llm_unavailable` event with its message id, misses stay unprocessed and are processed once the cache is completed | 7 | per-message `try/except ReplayMiss` removed | caught |
| B9 | run lock (no concurrent runs) | 2-5 threads, random hold time: at most one inside the lock | 12 | `flock` replaced by `pass` | caught |
| B10 | lazy audit: idle polls leave no trace | (a) 1-6 idle polls: no trace file, no audit row, no `runs` row; (b) a processed drop document never makes a later poll busy; (c) a refusal is logged once per kill episode | 15 / 15 / 30 | `hold()` removed; `not in seen` filter removed; refusal guard removed | caught (all 3) |
| B11 | HOLD file: a mail batch is one poll | random HOLD schedules over the real `cmd_watch` loop (stubbed agent and sleep): never a poll while HOLD exists, one poll per free iteration | 25 | HOLD check removed | caught |
| B12 | undo returns 409 on an unknown change | arbitrary URL-safe ids and `chg-xxxxxxxx` ids through the real FastAPI app: always 409, nothing written | 60 | `raise HTTPException(409)` -> `return {...}` | caught |
| B13 | `LLM=scripted` runtime mode removed (FakeLLM is test/eval only) | arbitrary `LLM` strings through `make_llm` never yield the test double | 60 | `scripted` mode re-added | caught |

All 19 mutants (B5, B6, B7 have several) are caught; the final run is in the report. Not turned into properties: removing the
no-op `or True` filter on injection findings (no behaviour), packaging / compose / docs fixes (not code behaviour).

Known gap found while writing B12: the id family `undo-<change id>` is *not* answered with 409 today (it raises `TypeError`);
see `docs/invariants.md`, counterexample C1.
