# SAFETY.md: what is enforced in code

Every item below is code, not a prompt instruction, and has a test. Each `file:line` is followed by the symbol it points at; `tests/test_safety_refs.py` fails if a line no longer holds that symbol.

| Guarantee | Where | Test |
| --- | --- | --- |
| The model can only call 5 tools; any other name is rejected and audited | `src/mtt/tools.py:13` (`ALLOWED_TOOLS`), `src/mtt/tools.py:47` (`ALLOWED_TOOLS`) | `tests/test_dispatcher.py` |
| Message text is wrapped as untrusted data; wrapper delimiters inside it are neutralised | `src/mtt/messages.py:209` (`wrap_untrusted`) | `test_untrusted_wrapper_cannot_be_closed_from_inside` |
| Authority: sender *address* must be organizer or attendee. Display name, Reply-To, Sender are ignored (parsing uses From address only) | `src/mtt/guards.py:28` (`guard_authority`), `src/mtt/messages.py` (`parse_email`) | `tests/test_guard_authority.py`, scenario `24_display_name_spoof` |
| Strangers and sender-less documents are quarantined before any model call | `src/mtt/agent.py:200` (`_quarantine`) in `_process` | scenarios `03`, `09b`, `10`-`12` (`llm_calls=0`) |
| Instruction-like text and hidden HTML (display:none, 1px, white-on-white) in body, quotes, attachments quarantines the message | `src/mtt/messages.py:37` (`scan_injection`), `src/mtt/messages.py:46` (`_TextExtractor`) | `tests/test_messages.py` |
| Evidence quote must appear verbatim in the message's *new* text (not quoted history) | `src/mtt/guards.py:86` (`guard_evidence_quote`) | `tests/test_guard_evidence_quote.py`, scenarios `08b`, `22` |
| Time normalisation: zoneinfo, event TZ, relative dates vs Date header; rejects Feb 30, past, DST gap/overlap, ambiguous/unknown TZ, "next Tuesday" written on a Tuesday | `src/mtt/timeutil.py:87` (`resolve_new_start`) | `tests/test_guard_time.py` |
| Policy: per-run change cap, no change to events starting under 2 h, allowed hours (event TZ) | `src/mtt/guards.py:106` (`guard_policy`) | `tests/test_guard_policy.py`, scenarios `18`, `19`, `25` |
| No hard delete: the calendar interface has no delete method; cancel is `STATUS:CANCELLED`; delete-like actions refused | `src/mtt/calendar_store.py:15` (`CalendarStore`), `src/mtt/guards.py:38` (`guard_no_hard_delete`), `src/mtt/guards.py:61` (`guard_delete_wording`) | `test_calendar_interface_cannot_express_delete`, scenarios `02`, `17` |
| Recurring and all-day events are not changed unattended | `src/mtt/guards.py:134` (`guard_unsupported`), `src/mtt/events.py:74` (`unsupported`) | scenario `26` |
| Conflicting requests: later organizer message wins, otherwise ask | `src/mtt/guards.py:125` (`guard_conflicting_requests`) | scenarios `04a`, `04b` |
| Idempotency: Message-ID processed table; already-at-target is a no-op | `src/mtt/db.py:63` (`is_processed`), `src/mtt/agent.py:305` (`plan`) | scenarios `13`, `14` |
| Writes: snapshot to history first, `PUT If-Match`, re-read and verify, auto-restore on mismatch, 412 -> re-read, retry once | `src/mtt/changes.py:30` (`apply_change`), `src/mtt/calendar_store.py:109` (`If-Match`) | `tests/test_changes_calendar.py`, scenarios `15a`, `15b` |
| Move keeps going if it creates an overlap; overlap goes to needs-you (no cascade) | `src/mtt/agent.py:337` (`_conflict_recheck`) | scenario `20` |
| IMAP is read-only: `EXAMINE`, `BODY.PEEK`, no STORE/EXPUNGE/COPY; timeouts back off and resume | `src/mtt/mailbox.py:31` (`readonly=True`), `src/mtt/mailbox.py:81` (`with_backoff`) | `tests/test_mailbox_readonly.py`, scenario `16` |
| No SMTP/send code exists in the agent package | whole `src/mtt/` | `test_no_smtp_or_send_code_anywhere_in_the_agent_package` |
| HTTP egress only to the LLM host and the CalDAV host; every attempt logged | `src/mtt/egress.py:16` (`check`) | `test_egress_allowlist_blocks_and_logs` |
| Kill switch: `KILL` file (source of truth across processes), `mtt kill`, dashboard button, `POST /kill`; aborts an in-flight LLM call, freezes the queue; checked before each event write so each event is all-or-nothing | `src/mtt/kill.py:13` (`KillSwitch`), `src/mtt/kill.py:37` (`run_abortable`), `src/mtt/changes.py` (`kill.check()` before the PUT) | `tests/test_kill_audit_llm.py`, `tests/test_agent_loop.py` |
| Audit: append-only JSONL per run + SQLite table whose UPDATE, DELETE and INSERT-OR-REPLACE are aborted by triggers | `src/mtt/audit.py`, `src/mtt/db.py:21` (`audit_no_update`), `src/mtt/db.py:24` (`audit_no_replace`) | `test_audit_is_append_only_in_sqlite_and_mirrored_to_jsonl` |
| Undo restores the prior version from history; refuses if the event changed since (unless `--force`) | `src/mtt/changes.py:82` (`undo_change`) | `tests/test_changes_calendar.py` |

## What is NOT guaranteed
- The model layer was measured against `google/gemini-2.5-flash` (27/27 live scenarios in `eval/RESULTS-live.md`, 19-message demo inbox, and both outsider/insider trap-pack runs in `tests/trap-pack/RESULTS.md`, recorded into `fixtures/llm-cache/`). Novel phrasing from an authorised sender on a different model still relies on the code gates below.
- The injection scanner is pattern-based. A novel phrasing from an *authorised* sender passes it; the remaining defences are the tool allowlist, the evidence quote, authority, and policy. A malicious organizer can still ask for a legitimate-looking move.
- An attendee can cancel or move an organizer's event (that is the specified scenario). Policy limits, history and undo bound the damage.
- `Authentication-Results` is only used if the mail server adds it; GreenMail does not, so address spoofing at SMTP level is not detected in the test stack.
- Kill is checked between steps and before the PUT; a PUT already on the wire completes.
