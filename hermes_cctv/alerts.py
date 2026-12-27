"""Decide when something in front of the camera deserves an alert."""
from __future__ import annotations

from dataclasses import dataclass, field

POLICIES = ("always", "schedule", "never")
ALERT_ON = ("motion", "person", "stranger", "none")
ALERT_SEND = ("photo", "clip", "both")


@dataclass
class FaceSummary:
    """Who has been seen."""

    people: list[str] = field(default_factory=list)
    unknown: int = 0


@dataclass
class AlertRules:
    on: str = "motion"
    known: str = "never"
    unknown: str = "always"
    no_face: str = "schedule"
    enabled: bool = True


def allowed(kind: str, mode: str, rules: AlertRules) -> bool:
    """*kind* is motion, person, known or stranger."""
    wanted = {
        "motion": ("motion", "person", "known", "stranger"),
        "person": ("person", "known", "stranger"),
        "stranger": ("stranger",),
        "none": (),
    }[rules.on]
    if not rules.enabled or kind not in wanted:
        return False
    policy = {"stranger": rules.unknown, "known": rules.known}.get(kind, rules.no_face)
    return policy == "always" or (policy == "schedule" and mode == "active")


@dataclass
class Visit:
    """One stretch of activity, from the first movement until it goes quiet."""

    start: float
    active_at: float
    person_at: float | None = None
    people: set[str] = field(default_factory=set)
    unknown: int = 0
    unknown_since: float | None = None
    alerted: str = ""   # the kind already dealt with

    @property
    def kind(self) -> str:
        if self.unknown:
            return "stranger"
        if self.people:
            return "known"
        return "motion" if self.person_at is None else "person"


class VisitTracker:
    """One alert per visit, then quiet for a while.

    Only a stranger can add a second alert to a visit or break the quiet time,
    and strangers have a shorter quiet time of their own.
    """

    IDENTIFY_SECONDS = 4.0   # time to recognise a face before calling it just a person
    STRANGER_SECONDS = 2.0   # an unknown face must last this long, or it was a bad angle
    STRANGER_COOLDOWN = 60.0

    def __init__(self, quiet_seconds: float = 15.0, cooldown_seconds: float = 300.0) -> None:
        self.quiet_seconds = quiet_seconds
        self.cooldown_seconds = cooldown_seconds
        self.visit: Visit | None = None
        self._last_alert: float | None = None
        self._last_stranger: float | None = None

    def quiet_state(self, now: float) -> dict[str, float]:
        """Seconds since the last alerts, to carry the quiet time over a restart."""
        ages = {"alert": self._last_alert, "stranger": self._last_stranger}
        return {k: now - v for k, v in ages.items() if v is not None}

    def restore(self, now: float, ages: dict[str, float]) -> None:
        if "alert" in ages:
            self._last_alert = now - ages["alert"]
        if "stranger" in ages:
            self._last_stranger = now - ages["stranger"]

    def begin(self, now: float) -> Visit:
        self.visit = Visit(now, now)
        return self.visit

    def observe(self, now: float, active: bool, person: bool, faces: FaceSummary) -> bool:
        """Record what is visible. Returns False once the visit is over."""
        visit = self.visit
        if visit is None:
            return False
        if active:
            visit.active_at = now
        if person and visit.person_at is None:
            visit.person_at = now
        visit.people.update(faces.people)
        if not faces.unknown:
            visit.unknown_since = None
        elif visit.unknown_since is None:
            visit.unknown_since = now
        if visit.unknown_since is not None and now - visit.unknown_since >= self.STRANGER_SECONDS:
            visit.unknown = max(visit.unknown, faces.unknown)
        return now - visit.active_at < self.quiet_seconds

    def alert(self, now: float, mode: str, rules: AlertRules, can_identify: bool) -> str | None:
        """The kind of alert to send right now, if any."""
        visit = self.visit
        if visit is None or visit.alerted == "stranger":
            return None
        kind = visit.kind
        if visit.alerted and kind != "stranger":
            return None
        if not allowed(kind, mode, rules):
            return None
        if kind in ("motion", "person") and can_identify:
            since = visit.start if kind == "motion" else visit.person_at
            if now - since < self.IDENTIFY_SECONDS:
                return None
        visit.alerted = kind
        if kind == "stranger":
            last, quiet = self._last_stranger, min(self.STRANGER_COOLDOWN, self.cooldown_seconds)
            self._last_stranger = now if last is None or now - last >= quiet else last
        else:
            last, quiet = self._last_alert, self.cooldown_seconds
        if last is not None and now - last < quiet:
            return None
        self._last_alert = now
        return kind

    def end(self) -> Visit | None:
        visit, self.visit = self.visit, None
        return visit
