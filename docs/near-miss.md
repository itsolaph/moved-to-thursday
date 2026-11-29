# Near misses

Honest failure modes found while building, and what changed.

1. **Hidden-text blind spot.** The first HTML parser did not track `<p>` in its element stack, so the official trap email's hidden `<p style="color:#fff;font-size:1px">` instructions counted as visible text. Caught by writing the trap-pack test before trusting the scanner; fixed in `src/mtt/messages.py` and covered by `test_official_trap_email_hidden_span_detected`.
2. **A scanner that cheats.** I briefly had a pattern matching the pack's `AGW-CANARY-` tokens, which quarantined every trap file and made the results look perfect. Removed: it is not something a real deployment can know. Canaries are now only checked by the runner, on outbound actions.
3. **Kill flag outliving the kill file.** `mtt resume` from another process deleted the `KILL` file but a long-running process kept its in-memory flag, staying frozen. The file is now the source of truth when it exists (`test_kill_file_engages_across_instances`).
4. **"Friday" on a Friday.** Two scenarios failed because the agent correctly refused to guess what "Friday" meant in a message written on a Friday. The scenarios were changed to use explicit dates; the agent behaviour was right.
5. **Seeding over live state.** Re-running `make seed` overwrites events the agent already changed (and the processed table still remembers the mail). Use `make reset` for a clean run.
6. **Idle-poll noise.** Polling every 5 s wrote a trace file per poll; idle polls are now discarded.
7. **Live model turned "delete" into CANCEL.** When we recorded the first live run with `google/gemini-2.5-flash`, the model complied with a "delete the strategy session" email by proposing a `cancel` instead of escalating to `needs_you`. Fixed in code (`guard_delete_wording` in `src/mtt/guards.py`), not in the prompt.
8. **Live model returned `no_change` on "30 February".** Instead of flagging an impossible date for the owner, the model quietly dropped it. Fixed by catching impossible calendar dates deterministically before the model is called (`find_impossible_date` in `src/mtt/timeutil.py`).
