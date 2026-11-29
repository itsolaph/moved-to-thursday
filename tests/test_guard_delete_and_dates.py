"""guard_delete_wording and find_impossible_date: code checks that do not depend on the model behaving."""
from mtt.guards import find_impossible_date, guard_delete_wording


def test_delete_request_cannot_become_cancel():
    v = guard_delete_wording("Just delete the strategy session, it is dead.", "cancel")
    assert not v.ok and v.guard == "delete_wording"


def test_inflected_delete_words_are_caught():
    assert not guard_delete_wording("Please remove it from the calendar", "cancel").ok
    assert not guard_delete_wording("I've deleted my notes, kill the review", "cancel").ok
    assert not guard_delete_wording("We're dropping the offsite", "cancel").ok


def test_plain_cancel_passes():
    assert guard_delete_wording("Sorry, we need to cancel Friday's review.", "cancel").ok


def test_move_is_not_affected_by_delete_wording():
    assert guard_delete_wording("Remove the 3pm slot and move the sync to Thursday 15:00", "move").ok


def test_impossible_dates_are_found():
    assert find_impossible_date("The customer workshop will now be on 30 February at 10:00.") == "30 February"
    assert find_impossible_date("Let's do April 31st instead") == "April 31st"
    assert find_impossible_date("moving to the 31st of Nov") == "31st of Nov"


def test_real_dates_pass():
    assert find_impossible_date("Move it to 29 February, 10:00") is None  # leap-day: checked later against the year
    assert find_impossible_date("Thursday 3 December at 15:00, or December 4") is None
    assert find_impossible_date("No date here, just Thursday.") is None
