"""CrossHair contracts over the real guard functions (PEP 316 docstring conditions). Run by tests/test_proofs.py (`make prove`).

Inputs are bounded in the pre-conditions (short strings, ASCII) so that the symbolic search can terminate; a contract that CrossHair
confirms is proved for every input inside those bounds. A contract that is not confirmed within the time limit is NOT a proof.
"""
from __future__ import annotations

from types import SimpleNamespace

from mtt.guards import guard_authority, guard_conflicting_requests, guard_no_hard_delete, guard_unsupported


def authority_contract(sender: str, organizer: str, attendee: str) -> bool:
    """
    pre: len(sender) <= 3 and len(organizer) <= 3 and len(attendee) <= 3
    pre: all(c in "aB " for c in sender + organizer + attendee)
    pre: organizer == organizer.lower() and attendee == attendee.lower()
    post: __return__ == (sender.strip().lower() == organizer or sender.strip().lower() == attendee) if sender else not __return__
    """
    return guard_authority(sender, SimpleNamespace(organizer=organizer, attendees=[attendee])).ok


def allowlist_contract(action: str) -> bool:
    """
    pre: len(action) <= 6 and all(c in 'moveCNL ' for c in action)
    post: (not __return__) or action.strip().lower() in ("move", "cancel")
    """
    return guard_no_hard_delete({"action": action}).ok


def conflict_contract(prior: str | None, sender: str, organizer: str) -> bool:
    """
    pre: len(sender) <= 3 and len(organizer) <= 3
    post: __return__ == (prior is None or sender == organizer)
    """
    return guard_conflicting_requests(None if prior is None else {"message_id": prior}, sender, SimpleNamespace(organizer=organizer)).ok


def unsupported_contract(reason: str | None) -> bool:
    """
    post: __return__ == (not reason)
    """
    return guard_unsupported(SimpleNamespace(unsupported=reason)).ok
