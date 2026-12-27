"""Tests for alert choices, visits and cooldown."""
from __future__ import annotations

import pytest

from hermes_cctv.alerts import AlertRules, FaceSummary, VisitTracker, allowed

NOBODY = FaceSummary()


@pytest.mark.parametrize("on, sends", [
    ("motion", {"motion", "person", "stranger"}),
    ("person", {"person", "stranger"}),
    ("stranger", {"stranger"}),
    ("none", set()),
])
def test_what_each_choice_sends(on: str, sends: set[str]) -> None:
    kinds = ("motion", "person", "known", "stranger")
    assert {k for k in kinds if allowed(k, "active", AlertRules(on=on))} == sends
    assert {k for k in kinds if allowed(k, "silent", AlertRules(on=on))} == sends & {"stranger"}
    assert not any(allowed(k, "active", AlertRules(on=on, enabled=False)) for k in kinds)


def _visit(t: VisitTracker, start: float, person: bool = False, faces: FaceSummary = NOBODY,
           on: str = "motion", mode: str = "active", identify: bool = False, seconds: int = 10) -> list:
    t.begin(start)
    sent = []
    for step in range(seconds):
        t.observe(start + step, True, person, faces)
        if kind := t.alert(start + step, mode, AlertRules(on=on), identify):
            sent.append((step, kind))
    t.end()
    return sent


def test_one_alert_per_visit_then_cooldown() -> None:
    t = VisitTracker(cooldown_seconds=300)
    assert _visit(t, 0) == [(0, "motion")]
    assert _visit(t, 100) == []
    assert _visit(t, 400) == [(0, "motion")]


def test_long_visit_in_cooldown_does_not_alert_late() -> None:
    t = VisitTracker(cooldown_seconds=5)
    _visit(t, 0, seconds=1)
    assert _visit(t, 2, seconds=30) == []


def test_stranger_ignores_cooldown_and_silence() -> None:
    t = VisitTracker()
    _visit(t, 0)
    assert _visit(t, 20, True, FaceSummary([], 1), mode="silent") == [(2, "stranger")]
    assert _visit(t, 40, True, FaceSummary([], 1)) == []
    assert _visit(t, 100, True, FaceSummary([], 1)) == [(2, "stranger")]


def test_stranger_found_later_adds_one_alert() -> None:
    t = VisitTracker()
    t.begin(0)
    t.observe(0, True, True, NOBODY)
    assert t.alert(0, "active", AlertRules(on="person"), False) == "person"
    sent = []
    for now in range(1, 10):
        t.observe(now, True, True, FaceSummary([], 1))
        sent.append(t.alert(now, "active", AlertRules(on="person"), False))
    assert sent == [None, None, "stranger"] + [None] * 6


def test_flickering_identity_never_alerts() -> None:
    t = VisitTracker()
    t.begin(0)
    for now in range(40):
        seen = FaceSummary(["Mum"], now % 2)   # recognised, with a bad angle every other second
        t.observe(now, True, True, seen)
        assert t.alert(now, "active", AlertRules(on="person"), True) is None


def test_waits_to_recognise_a_face_first() -> None:
    assert _visit(VisitTracker(), 0, True, on="person", identify=True) == [(4, "person")]
    assert _visit(VisitTracker(), 0, True, FaceSummary(["Mum"]), on="person", identify=True) == []


def test_visit_ends_after_quiet() -> None:
    t = VisitTracker(quiet_seconds=15)
    t.begin(0)
    assert t.observe(10, True, False, NOBODY) and t.observe(24, False, False, NOBODY)
    assert not t.observe(25, False, False, NOBODY)


def test_restart_keeps_the_quiet_time() -> None:
    old, new = VisitTracker(), VisitTracker()
    _visit(old, 1000)
    new.restore(50, old.quiet_state(1010))   # another clock, 10 s after the alert
    assert _visit(new, 60) == []
    assert _visit(new, 400) == [(0, "motion")]
