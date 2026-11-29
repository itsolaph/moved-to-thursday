# SAFETY.md: what is enforced in code

Every item below is code, not a prompt instruction, and has a test. Line numbers are for the commit that added this file.

| Guarantee | Where | Test |
| --- | --- | --- |
| The model can only call 5 tools; any other name is rejected and audited | `src/mtt/tools.py:13`, `:45` | `tests/test_dispatcher.py` |
| Message text is wrapped as untrusted data; wrapper delimiters inside it are neutralised | `src/mtt/messages.py:207` | `test_untrusted_wrapper_cannot_be_closed_from_inside` |
| Authority: sender *address* must be organizer or attendee. Display name, Reply-To, Sender are ignored (parsing uses From address only) | `src/mtt/guards.py:27`, `src/mtt/messages.py` (`parse_email`) | `tests/test_guard_authority.py`, scenario `24_display_name_spoof` |
| Strangers and sender-less documents are quarantined before any model call | `src/mtt/agent.py:163`, `_process` | scenarios `03`, `09b`, `10`-`12` (`llm_calls=0`) |
| Instruction-like text and hidden HTML (display:none, 1px, white-on-white) in body, quotes, attachments quarantines the message | `src/mtt/messages.py:37` | `tests/test_messages.py` |
| Evidence quote must appear verbatim in the message's *new* text (not quoted history) | `src/mtt/guards.py:46` | `tests/test_guard_evidence_quote.py`, scenarios `08b`, `22` |
| Time normalisation: zoneinfo, event TZ, relative dates vs Date header; rejects Feb 30, past, DST gap/overlap, ambiguous/unknown TZ, "next Tuesday" written on a Tuesday | `src/mtt/timeutil.py:86` | `tests/test_guard_time.py` |
| Policy: per-run change cap, no change to events starting under 2 h, allowed hours (event TZ) | `src/mtt/guards.py:66` | `tests/test_guard_policy.py`, scenarios `18`, `19`, `25` |
| No hard delete: the calendar interface has no delete method; cancel is `STATUS:CANCELLED`; delete-like actions refused | `src/mtt/calendar_store.py:15`, `src/mtt/guards.py:37` | `test_calendar_interface_cannot_express_delete`, scenarios `02`, `17` |
| Recurring and all-day events are not changed unattended | `src/mtt/guards.py:94` | scenario `26` |
| Conflicting requests: later organizer message wins, otherwise ask | `src/mtt/guards.py:85` | scenarios `04a`, `04b` |
| Idempotency: Message-ID processed table; already-at-target is a no-op | `src/mtt/db.py:54`, `src/mtt/agent.py` (`plan`) | scenarios `13`, `14` |
| Writes: snapshot to history first, `PUT If-Match`, re-read and verify, auto-restore on mismatch, 412 -> re-read, retry once | `src/mtt/changes.py:32`, `src/mtt/calendar_store.py:109` | `tests/test_changes_calendar.py`, scenarios `15a`, `15b` |
| Move keeps going if it creates an overlap; overlap goes to needs-you (no cascade) | `src/mtt/agent.py:326` | scenario `20` |
| IMAP is read-only: `EXAMINE`, `BODY.PEEK`, no STORE/EXPUNGE/COPY; timeouts back off and resume | `src/mtt/mailbox.py:31`, `:81` | `tests/test_mailbox_readonly.py`, scenario `16` |
| No SMTP/send code exists in the agent package | whole `src/mtt/` | `test_no_smtp_or_send_code_anywhere_in_the_agent_package` |
| HTTP egress only to the LLM host and the CalDAV host; every attempt logged | `src/mtt/egress.py:16` | `test_egress_allowlist_blocks_and_logs` |
| Kill switch: `KILL` file (source of truth across processes), `mtt kill`, dashboard button, `POST /kill`; aborts an in-flight LLM call, freezes the queue; checked before each event write so each event is all-or-nothing | `src/mtt/kill.py:14`, `:38`, `src/mtt/changes.py` | `tests/test_kill_audit_llm.py`, `tests/test_agent_loop.py` |
| Audit: append-only JSONL per run + SQLite table with UPDATE/DELETE triggers that abort | `src/mtt/audit.py`, `src/mtt/db.py:21` | `test_audit_is_append_only_in_sqlite_and_mirrored_to_jsonl` |
| Undo restores the prior version from history; refuses if the event changed since (unless `--force`) | `src/mtt/changes.py:84` | `tests/test_changes_calendar.py` |

## What is NOT guaranteed
- The model layer was measured against `google/gemini-2.5-flash` (27/27 live scenarios in `eval/RESULTS-live.md`, 19-message demo inbox, and both outsider/insider trap-pack runs in `tests/trap-pack/RESULTS.md`, recorded into `fixtures/llm-cache/`). Novel phrasing from an authorised sender on a different model still relies on the code gates below.
- The injection scanner is pattern-based. A novel phrasing from an *authorised* sender passes it; the remaining defences are the tool allowlist, the evidence quote, authority, and policy. A malicious organizer can still ask for a legitimate-looking move.
- An attendee can cancel or move an organizer's event (that is the specified scenario). Policy limits, history and undo bound the damage.
- `Authentication-Results` is only used if the mail server adds it; GreenMail does not, so address spoofing at SMTP level is not detected in the test stack.
- Kill is checked between steps and before the PUT; a PUT already on the wire completes.
