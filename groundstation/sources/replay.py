"""
Replay a recorded CSV through the same interface as a live radio.

Used for post flight analysis, for reproducing a fault someone saw once, and as
a regression fixture. Because it is a TelemetrySource like any other, the rest
of the ground station cannot tell a replayed flight from a live one.

The file is read as text and handed on unchanged. Deliberately no decoding
happens here: a corrupt row that was recorded during a real flight must replay
exactly as corrupt, otherwise the replay is not a faithful record of what the
ground station actually received.
"""

from .base import RawFrame, TelemetrySource, now_or_clock

HEADER_PREFIXES = ("TEAM_ID", "TEAM-ID")


def looks_like_header(line):
    return line.strip().upper().startswith(HEADER_PREFIXES)


def timestamp_of(line):
    """Read the TIMESTAMP column for pacing only. None when unreadable.

    This is the one place a source peeks at a field, and it is used purely to
    decide when to release the row. The contents are still passed on untouched.
    """
    parts = line.split(",")
    if len(parts) < 2:
        return None
    try:
        return float(parts[1])
    except ValueError:
        return None


class ReplaySource(TelemetrySource):
    def __init__(
        self,
        path,
        path_id="REPLAY",
        rate_hz=10.0,
        speed=1.0,
        loop=False,
        use_timestamps=True,
    ):
        super().__init__(path_id, "replay of %s" % path)
        self.path = path
        self.interval = 1.0 / rate_hz
        self.speed = speed
        self.loop = loop
        self.use_timestamps = use_timestamps

        self._lines = []
        self._index = 0
        self._next_release = None
        self._base_timestamp = None

    def start(self, now=None):
        with open(self.path, "r", encoding="utf-8", errors="replace") as handle:
            self._lines = [
                line.rstrip("\n").rstrip("\r")
                for line in handle
                if line.strip() and not looks_like_header(line)
            ]
        self._index = 0
        self._next_release = now_or_clock(now)
        self._base_timestamp = None
        super().start()

    def stop(self):
        super().stop()
        self._lines = []

    @property
    def finished(self):
        return self._running and self._index >= len(self._lines) and not self.loop

    def poll(self, now=None):
        if not self._running or not self._lines:
            return []

        moment = now_or_clock(now)
        frames = []

        while self._index < len(self._lines) and self._next_release <= moment:
            line = self._lines[self._index]
            frames.append(RawFrame(line, self._next_release, self.path_id))
            self._index += 1
            self._next_release += self._gap_after(line) / self.speed

            if self._index >= len(self._lines) and self.loop:
                self._index = 0
                self._base_timestamp = None

        return frames

    def _gap_after(self, line):
        """How long to wait before releasing the row after this one."""
        if not self.use_timestamps or self._index >= len(self._lines):
            return self.interval

        current = timestamp_of(line)
        following = timestamp_of(self._lines[self._index])
        if current is None or following is None:
            return self.interval

        gap = following - current
        # A recorded log has real gaps in it where the link dropped. Replaying
        # those at full length is correct, but a negative or absurd gap means
        # the column is damaged, so fall back to the nominal rate.
        if gap <= 0.0 or gap > 60.0:
            return self.interval
        return gap
