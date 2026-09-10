"""
The ground station's mirror of FSW_STATE.

This mirrors, it does not decide. The flight computer owns the state machine and
the dashboard shows what the packets say. There is no ground side inference of
state from altitude or timing, because a ground station that disagrees with the
vehicle about what the vehicle is doing is worse than useless.

Two kinds of oddity are worth telling apart:

  A SKIPPED state is normal. If the link drops for four seconds during ascent
  the ground may never see PAYLOAD_SEP at all. That is expected and is recorded
  as information, not as a fault.

  A REGRESSION is not normal. The flight state machine only moves forward, so
  seeing a lower state than the one already reached means either a flight
  computer reset or a corrupt packet that slipped through validation. That is
  recorded as an anomaly and is meant to be visible on the display.
"""

from dataclasses import dataclass, field
from typing import List, Optional

from ..packet import STATE_NAMES

UNKNOWN = None


@dataclass
class StateTransition:
    from_code: Optional[int]
    to_code: int
    at: float
    packet_timestamp: float
    packet_count: int
    skipped: List[int] = field(default_factory=list)
    regression: bool = False

    @property
    def from_name(self):
        if self.from_code is None:
            return "NONE"
        return STATE_NAMES.get(self.from_code, "UNKNOWN")

    @property
    def to_name(self):
        return STATE_NAMES.get(self.to_code, "UNKNOWN")

    def __str__(self):
        text = "%s -> %s" % (self.from_name, self.to_name)
        if self.regression:
            text += " (REGRESSION)"
        elif self.skipped:
            names = ", ".join(STATE_NAMES.get(s, "?") for s in self.skipped)
            text += " (skipped %s, link loss likely)" % names
        return text


class MissionState:
    def __init__(self):
        self.current = UNKNOWN
        self.since = None
        self.last_confirmed_at = None
        self.last_packet_timestamp = None
        self.transitions = []
        self.anomalies = []
        self.highest_reached = None

    @property
    def name(self):
        if self.current is None:
            return "NO DATA"
        return STATE_NAMES.get(self.current, "UNKNOWN")

    def observe(self, packet, received_at):
        """Take the state from a packet. Returns a StateTransition or None."""
        self.last_confirmed_at = received_at
        self.last_packet_timestamp = packet.timestamp

        code = packet.fsw_state
        if code == self.current:
            return None

        previous = self.current
        regression = previous is not None and code < previous

        skipped = []
        if previous is not None and code > previous + 1:
            skipped = list(range(previous + 1, code))

        transition = StateTransition(
            from_code=previous,
            to_code=code,
            at=received_at,
            packet_timestamp=packet.timestamp,
            packet_count=packet.packet_count,
            skipped=skipped,
            regression=regression,
        )

        self.current = code
        self.since = received_at
        if self.highest_reached is None or code > self.highest_reached:
            self.highest_reached = code

        self.transitions.append(transition)
        if regression:
            self.anomalies.append(transition)

        return transition

    def age(self, now):
        """Seconds since a packet last confirmed the state."""
        if self.last_confirmed_at is None:
            return None
        return max(0.0, now - self.last_confirmed_at)

    def time_in_state(self, now):
        if self.since is None:
            return None
        return max(0.0, now - self.since)

    def is_confirmed(self, now, stale_after=1.0):
        """False when the displayed state is older than the staleness limit.

        The display must never show a state as current on the strength of a
        packet from ten seconds ago.
        """
        age = self.age(now)
        return age is not None and age <= stale_after

    def snapshot(self, now, stale_after=1.0):
        return {
            "code": self.current,
            "name": self.name,
            "age": self.age(now),
            "time_in_state": self.time_in_state(now),
            "confirmed": self.is_confirmed(now, stale_after),
            "highest_reached": self.highest_reached,
            "transitions": [str(t) for t in self.transitions],
            "anomalies": [str(t) for t in self.anomalies],
        }
