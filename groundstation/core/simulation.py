"""
Flight computer simulation mode, from Section F of the overview.

This is a completely different thing from the ground station's own simulator,
and confusing the two would be an expensive mistake:

  The SIMULATOR in groundstation/sources pretends to be a rocket, so the
  dashboard can be developed before the avionics exist. It never touches real
  hardware.

  SIMULATION MODE, here, is a real command sequence sent to a real flight
  computer. It tells the onboard software to ignore its own pressure sensor and
  use pressure values that the ground station feeds it from a CSV, so a whole
  flight profile can be flown on the bench. Every other sensor keeps reading
  normally.

The sequence the rules define is ENABLE, then ACTIVATE, then a stream of SIMP
values, then DISABLE. ENABLE alone does nothing: it arms the mode so that a
single stray ACTIVATE cannot put a live vehicle into simulation.
"""

OFF = "OFF"
ENABLED = "ENABLED"
ACTIVE = "ACTIVE"

DEFAULT_RATE_HZ = 1.0


def read_pressure_profile(path):
    """Read pressure values from a CSV.

    Deliberately forgiving about shape. The competition supplies these files and
    they turn up as one value per line, as a single column with a header, or as
    a wide row. Anything that is not a number is skipped rather than fatal.
    """
    values = []
    with open(path, "r", encoding="utf-8", errors="replace") as handle:
        for line in handle:
            for cell in line.replace(";", ",").split(","):
                cell = cell.strip()
                if not cell:
                    continue
                try:
                    values.append(float(cell))
                except ValueError:
                    # A header or a stray label. Not an error.
                    continue
    return values


class SimulationMode:
    """Tracks the flight computer's simulation state and feeds it pressure."""

    def __init__(self, rate_hz=DEFAULT_RATE_HZ):
        self.state = OFF
        self.rate_hz = rate_hz
        self.interval = 1.0 / rate_hz
        self.profile = []
        self.profile_name = ""
        self.index = 0
        self.sent = 0
        self._next_send_at = None

    def set_rate(self, rate_hz):
        """Change the feed rate. Takes effect from the next value sent."""
        self.rate_hz = rate_hz
        self.interval = 1.0 / rate_hz

    # ------------------------------------------------------------------ state

    def enable(self):
        """Arm simulation mode. Does not start it."""
        self.state = ENABLED
        return True

    def activate(self, now):
        """Start feeding pressure. Refused unless ENABLE came first."""
        if self.state != ENABLED:
            return False
        if not self.profile:
            return False
        self.state = ACTIVE
        self.index = 0
        self._next_send_at = now
        return True

    def disable(self):
        self.state = OFF
        self._next_send_at = None
        return True

    @property
    def active(self):
        return self.state == ACTIVE

    @property
    def finished(self):
        return self.active and self.index >= len(self.profile)

    # --------------------------------------------------------------- profile

    def load(self, path):
        self.profile = read_pressure_profile(path)
        self.profile_name = path
        self.index = 0
        return len(self.profile)

    # ------------------------------------------------------------------ ticks

    def due(self, now):
        """The next pressure value to send, or None if nothing is due yet."""
        if not self.active or self._next_send_at is None:
            return None
        if now < self._next_send_at:
            return None
        if self.index >= len(self.profile):
            return None

        value = self.profile[self.index]
        self.index += 1
        self.sent += 1
        self._next_send_at += self.interval
        return value

    def snapshot(self):
        return {
            "state": self.state,
            "profile": self.profile_name,
            "points": len(self.profile),
            "index": self.index,
            "sent": self.sent,
            "finished": self.finished,
        }
