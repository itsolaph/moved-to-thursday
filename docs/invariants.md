# Implicit invariants: stated, then proved, property-tested or broken

Labels (no other word is used for evidence):

- **proved (CrossHair)**: CrossHair reported "Confirmed over all paths" for the contract in `tests/proof_contracts.py`, inside the stated bounds.
- **proved (exhaustive)**: every input of a finite domain was enumerated against an independent oracle (`tests/test_proofs.py`, `make prove`).
- **property-tested (N)**: Hypothesis, N examples at the default budget, deterministic (`tests/test_invariants.py`; `MTT_PROP_SCALE=20` runs 20x more with fresh randomness).
- **argued**: reasoning only, no tool ran it.
- **COUNTEREXAMPLE**: the invariant is false for some input; a repro is given.

Each property test has a mutant that breaks the invariant and is caught by it (`make mutants`, ids I1-I13; see the table at the end).

## Invariants that hold

| # | Invariant | Where enforced | Evidence | Result |
| --- | --- | --- | --- | --- |
| I1 | No path deletes an event: a cancel keeps exactly one VEVENT with the same UID, organizer, attendees, summary and sets only `STATUS:CANCELLED`; only GET/PUT/REPORT reach the calendar | `calendar_store.py` (interface has no delete), `events.py:rewrite_ics`, `changes.py` | property-tested (60 + 14); exhaustive static scan of every `.request(...)` verb and `.delete(` call in `src/mtt` (verbs = {GET, PUT}) | holds |
| I2 | At most `max_changes` writes per run | `guards.py:guard_policy` (`policy.change_cap`), `agent.py:_handle_proposal` | proved (exhaustive): cap 0..11 x changes-so-far 0..15 on `guard_policy`; property-tested (8): n <= 7 requests, cap <= 4, applied == min(n, cap) and PUTs == applied | holds |
| I3 | Every applied change has a snapshot in `history` taken before the PUT, an If-Match PUT, a verified re-read, `changes` row, and `ics_after`/`etag_after` equal to the stored object; one PUT per `write_attempt` event (also across a 412 retry) | `changes.py:apply_change` | property-tested (10) incl. injected 412s | holds |
| I4 | `undo(apply(x))` restores the event: all properties equal except SEQUENCE (+2), DTSTAMP, LAST-MODIFIED | `changes.py:undo_change` | property-tested (25): 6 zones + UTC + floating, move and cancel | holds for ids that name an applied change; **C1** for undo ids |
| I5 | Duplicate delivery is idempotent: the same Message-ID, delivered k times in one poll or again in later polls, writes once and later polls are idle | `db.py` processed table, `agent.py:_process`, `_collect` | property-tested (20) | holds with a Message-ID; **C2** without one |
| I6 | No write outside the allowed hours (event time zone) or closer than `min_lead_hours` to now (old and new start) | `guards.py:guard_policy`, re-checked on the fresh event in `agent.py` `plan` | proved (exhaustive): every (start, end) hour pair 0..23 x all 1440 minutes; lead 0..5 h x offsets -300..600 min; property-tested (60) end to end | holds for moves; **C3** for cancels after a concurrent edit |
| I7 | A resolved local time round-trips: wall clock preserved, one UTC instant, strictly in the future; a DST gap is `impossible`, an overlap `ambiguous`, never silently shifted; survives the ICS write/read | `timeutil.py:resolve_new_start` | proved (exhaustive): all 599 zones in `zoneinfo` x every offset change 2026-11-28..2027-12-31 (+/- 1 day) x 96 quarter-hours = 108,864 local times, against an independent oracle (set of UTC instants that read back as that local time); property-tested (40 + exhaustive 6-zone sweep in the default suite) | holds |
| I8 | Only the organizer or an attendee of the event changes it; the sender is the `From` address (never display name, Reply-To, Sender); a stranger costs no model call | `guards.py:guard_authority`, `messages.py:parse_email`, `agent.py:_visible_events` | proved (exhaustive): all 40 strings of length <= 3 on {a, B, space} for sender, x lower-cased organizer/attendee; CrossHair: no counterexample in 60 s, **not confirmed**; property-tested (15 end to end, 120 for the From address) | holds |
| I9 | The mailbox is only read: EXAMINE, UID SEARCH, UID FETCH BODY.PEEK; never STORE/EXPUNGE/COPY/APPEND, never sets \Seen | `mailbox.py:ImapReader` | property-tested (40) against a recording IMAP double that fails on any other verb; existing static test | holds |
| I10 | No outbound send path: no SMTP/socket/requests/urllib import anywhere; `httpx` only in `llm.py`, `caldav` only in `calendar_store.py`, `imaplib` only in `mailbox.py`; an LLM call to a host off the allowlist is refused before any network object is created | `egress.py`, `llm.py` | exhaustive static scan of all modules in `src/mtt`; property-tested (40) | holds (does not cover third-party libraries' internals: argued) |
| I11 | An accepted evidence quote is a verbatim (NFKC, whitespace-normalised) substring of the message's *new* text, >= 6 characters; text that exists only in quoted history is never evidence | `guards.py:guard_evidence_quote`, `messages.py:split_quoted` | property-tested (300 + 20) | holds; see W1 |
| I12 | After the kill switch engages, no further write: with the kill at the j-th model answer exactly j-1 changes are applied | `kill.py`, checks in `agent.py` and `changes.py` | property-tested (10) | holds (the checks are redundant by design, so removing one layer is not detected; the no-op `check()` mutant is) |
| I13 | Audit rows can be appended but never updated or deleted | `db.py` triggers | property-tested (60) for UPDATE / DELETE | holds for UPDATE and DELETE; **C7** for INSERT OR REPLACE |
| I14 | Conflicting requests: a later organizer message wins, anyone else is asked; unsupported events are never changed | `guards.py:guard_conflicting_requests`, `guard_unsupported` | proved (CrossHair): both contracts "Confirmed over all paths" | holds |
| I15 | The action allowlist is exactly {move, cancel} | `guards.py:guard_no_hard_delete` | proved (exhaustive): all 4,681 strings of length <= 4 on an 8-character alphabet plus every delete/move/cancel word form; CrossHair not confirmed | holds |

## Counterexamples (invariants that are violated)

Each was found by a probe or a fuzz run; each is fixed in its own commit ("Fix C<n>: ...") together with the test that catches it, and
only because the fix leaves the behaviour oracle unchanged. Repros are in the commit tests (`tests/test_counterexamples.py`).

| # | Violated invariant | Minimal repro | Effect |
| --- | --- | --- | --- |
| C1 | undo never crashes and refuses what it cannot undo | `undo_change(cal, db, audit, "undo-" + <applied change id>, now)` (the CLI explicitly accepts `undo-` ids) | `TypeError` (dashboard: HTTP 500 instead of 409) |
| C2 | idempotent delivery / idle polls leave no trace (I5) | an email without a `Message-ID` header: the mailbox cannot match it against the processed table, so every poll re-queues it | a `duplicate` event and a new trace file on every 5 s poll, forever |
| C3 | no change closer than the lead time (I6) | a cancel whose first PUT gets a 412 because someone moved the event to 30 minutes from now: the retry re-reads the event but only moves are re-checked against policy | an event starting in 30 min is cancelled |
| C4 | a written event has end > start; malformed model output never stops a run | model patch `{"action": "move", ..., "duration_minutes": -30}` writes DTEND before DTSTART (and verification passes); `"abc"`, NaN or 10**15 raise `ValueError` / `OverflowError` out of `run_once` | inverted event in the calendar; one bad model answer aborts the queue |
| C5 | a malformed calendar object cannot stop the agent | an event whose TZID is not an IANA name (e.g. a Windows zone name) | `ZoneInfoNotFoundError` out of `run_once` on every poll for every sender who is an attendee: the queue is wedged |
| C6 | a malformed message cannot stop the agent | `From: 0@` (also `From: x<`): the stdlib address parser raises `IndexError` | any unauthenticated sender can wedge the queue with one email |
| C7 | audit is append-only (I13) | `INSERT OR REPLACE INTO audit(id, ...) VALUES (1, ...)`: SQLite does not fire DELETE triggers for REPLACE unless recursive triggers are on | an audit row can be overwritten by anyone with SQL access (the agent code never issues it) |

## Weaknesses that are not fixed (and why)

- **W1, evidence quote vs. patch.** The time-word check for a move uses substrings (`"am"` is inside `"name"`), and the quote is not tied to the
  patch fields: the model can quote one time and propose another. Safety does not depend on it (authority, policy and the time
  normaliser decide; the quote is an audit aid), and a word-boundary rewrite would change which quotes pass (e.g. `Thursday's`), which is a
  behaviour change. Not changed. Argued, not tested.
- **W2, attendees may move and cancel.** "Only the organizer moves" is *not* an invariant of this system: the specified behaviour lets an
  attendee move or cancel (SAFETY.md). The invariant enforced is organizer-or-attendee (I8).
- **W3, floating-time events.** A move of a floating (no TZID, no Z) event only verifies when the message states UTC; otherwise the
  re-read does not match, the write is restored and a question is queued. Fail-safe, so not a violation, but such moves rarely succeed.
- **W4, visible text after an unclosed hidden `<p>`.** `html_split` treats a `<p>` that follows an unclosed hidden `<p>` as hidden. This errs
  on the side of quarantine (a false positive, never a leak).
- **Not examined:** event durations across DST (wall-clock arithmetic), the CalDAV adapter against a real server (needs docker), prompt
  injection by an authorised sender beyond the scanner (SAFETY.md already says so).

## Mutants for the invariant tests

`make mutants` re-introduces a violation of each invariant in a scratch copy of `src/` and requires the matching test to fail:

| id | Mutant | caught by |
| --- | --- | --- |
| I1 | a cancel deletes the UID instead of setting STATUS | `test_i1_rewrite_ics_never_drops_or_duplicates_the_event` |
| I2 | change cap off by one | `test_i2_a_run_never_applies_more_than_max_changes` |
| I3 | history keeps the pre-write ICS as `ics_after` | `test_i3_every_applied_change_has_snapshot_verified_write_and_history` |
| I4 | undo restores the post-change ICS | `test_i4_undo_restores_everything_except_sequence_and_stamps` |
| I5 | processed-message check removed | `test_i5_a_message_delivered_many_times_is_applied_once` |
| I6a/b | lead time / allowed hours not enforced | `test_i6_an_applied_change_respects_lead_time_and_allowed_hours`, `test_i6_guard_policy_matches_integer_arithmetic_for_every_minute_of_the_day` |
| I7 | DST gap/overlap check removed | `test_i7_every_quarter_hour_around_every_dst_transition_is_classified_correctly` |
| I8a/b | authority accepts everyone / sender taken from Reply-To | `test_i8_an_event_is_only_changed_for_its_organizer_or_an_attendee`, `test_i8_the_sender_is_the_from_address_never_the_display_name_or_reply_to` |
| I9a/b | IMAP opened read-write / fetch without PEEK | `test_i9_the_imap_reader_only_examines_and_peeks` |
| I10 | LLM call skips the egress check | `test_i10_the_llm_call_is_refused_by_egress_before_any_network_object_exists` |
| I11 | quote not searched in the message | `test_i11_an_accepted_quote_is_a_verbatim_substring_of_the_new_message_text` |
| I12 | kill check is a no-op | `test_i12_nothing_is_written_after_the_kill_switch_engages` |
| I13 | audit UPDATE trigger disabled | `test_i13_audit_rows_can_be_appended_but_never_changed_or_removed` |
