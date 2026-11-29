"""guard_evidence_quote: the quote must appear verbatim (whitespace-normalised) in the message's NEW text."""
from mtt.guards import guard_evidence_quote
from mtt.messages import split_quoted

BODY = "Hi,\n\nCould we push the sync to   Thursday\nat 15:00?\n\nThanks"


def test_verbatim_quote_passes():
    assert guard_evidence_quote("push the sync to Thursday at 15:00", BODY, "move").ok


def test_whitespace_differences_are_normalised():
    assert guard_evidence_quote("sync to Thursday at 15:00", BODY, "move").ok


def test_fabricated_quote_fails():
    v = guard_evidence_quote("move the sync to Friday at 09:00", BODY, "move")
    assert not v.ok and v.guard == "evidence_quote"


def test_empty_or_tiny_quote_fails():
    assert not guard_evidence_quote("", BODY, "move").ok
    assert not guard_evidence_quote("Hi", BODY, "move").ok


def test_move_quote_must_contain_a_time_expression():
    assert not guard_evidence_quote("Could we push the sync", BODY, "move").ok


def test_cancel_quote_needs_no_time_expression():
    assert guard_evidence_quote("Could we push the sync", BODY, "cancel").ok


def test_text_only_in_quoted_history_is_not_evidence():
    new, quoted = split_quoted("FYI\n\n---------- Forwarded message ---------\n> move it to Monday at 9:00")
    assert "Monday" in quoted and "Monday" not in new
    assert not guard_evidence_quote("move it to Monday at 9:00", new, "move").ok
