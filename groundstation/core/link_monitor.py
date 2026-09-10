"""
Link and path health.

Two ideas here that the display depends on.

First, LINK STATUS AND DATA STATUS ARE DIFFERENT THINGS. A radio can be
delivering frames steadily while every one of them is corrupt. The RF link is
up and the telemetry is dead, and an operator needs to be able to tell those
apart, because the fixes are completely different. So a path reports both:
link status from the last frame of any kind, data status from the last frame
that actually decoded.

Second, STATUS IS ALWAYS COMPUTED FROM now, never cached. Nothing in here holds
a status that was true a moment ago. If the whole process stalls for ten
seconds, the first status read afterwards reports LOST, because it is derived
from the current clock rather than from whenever the last update happened.
Cached status is how old data ends up looking current.

Thresholds are the ones signed off for a 10 Hz link: 1.0 s to go stale, which
is ten missed packets, and 3.0 s to be declared lost.
"""

from collections import deque

STALE_AFTER_S = 1.0
LOST_AFTER_S = 3.0
RATE_WINDOW_S = 5.0

NO_DATA = "NO_DATA"
NOMINAL = "NOMINAL"
STALE = "STALE"
LOST = "LOST"
DISABLED = "DISABLED"

# Lower is healthier. Used to roll several paths up into one link status.
STATUS_RANK = {
    NOMINAL: 0,
    STALE: 1,
    LOST: 2,
    NO_DATA: 3,
    DISABLED: 4,
}


class PathHealth:
    """One physical radio path, for example the 868 LoRa or the 2.4 GHz XBee."""

    def __init__(
        self,
        path_id,
        description="",
        stale_after=STALE_AFTER_S,
        lost_after=LOST_AFTER_S,
    ):
        self.path_id = path_id
        self.description = description or path_id
        self.stale_after = stale_after
        self.lost_after = lost_after

        # A path that is deliberately switched off is DISABLED, which is a
        # different thing from a path that should be working and is not.
        self.enabled = True

        self.last_frame_at = None
        self.last_valid_at = None

        self.frames = 0
        self.accepted = 0
        self.suspect = 0
        self.rejected = 0
        self.duplicates = 0

        self._recent_valid = deque()

    def record_frame(self, at):
        """A line arrived on this path, good or bad."""
        self.frames += 1
        if self.last_frame_at is None or at > self.last_frame_at:
            self.last_frame_at = at

    def record_result(self, usable, suspect=False, duplicate=False, at=None):
        """The outcome of decoding a line that arrived on this path."""
        if not usable:
            self.rejected += 1
            return

        if duplicate:
            self.duplicates += 1
        else:
            self.accepted += 1
        if suspect:
            self.suspect += 1

        # A duplicate still proves the path is delivering good data, so it
        # counts towards data freshness and towards the rate.
        if at is not None:
            if self.last_valid_at is None or at > self.last_valid_at:
                self.last_valid_at = at
            self._recent_valid.append(at)

    def age(self, now):
        """Seconds since any frame arrived, or None if none ever has."""
        if self.last_frame_at is None:
            return None
        return max(0.0, now - self.last_frame_at)

    def data_age(self, now):
        """Seconds since a frame that decoded, or None if none ever has."""
        if self.last_valid_at is None:
            return None
        return max(0.0, now - self.last_valid_at)

    def _classify(self, age):
        if age is None:
            return NO_DATA
        if age <= self.stale_after:
            return NOMINAL
        if age <= self.lost_after:
            return STALE
        return LOST

    def status(self, now):
        """Is the radio delivering anything at all."""
        if not self.enabled:
            return DISABLED
        return self._classify(self.age(now))

    def data_status(self, now):
        """Is the radio delivering anything we can trust."""
        if not self.enabled:
            return DISABLED
        return self._classify(self.data_age(now))

    def rate(self, now, window=RATE_WINDOW_S):
        """Good packets per second over the recent window."""
        cutoff = now - window
        while self._recent_valid and self._recent_valid[0] < cutoff:
            self._recent_valid.popleft()
        return len(self._recent_valid) / window

    def snapshot(self, now):
        return {
            "path_id": self.path_id,
            "description": self.description,
            "enabled": self.enabled,
            "status": self.status(now),
            "data_status": self.data_status(now),
            "age": self.age(now),
            "data_age": self.data_age(now),
            "rate": round(self.rate(now), 1),
            "frames": self.frames,
            "accepted": self.accepted,
            "suspect": self.suspect,
            "rejected": self.rejected,
            "duplicates": self.duplicates,
        }


class LinkHealth:
    """One logical link, carried by one or more physical paths.

    Link 1 has two paths because the same telemetry goes out over both the
    868 MHz LoRa and the 2.4 GHz XBee. The link is healthy when any one path is
    healthy, but the paths stay individually visible: an operator who cannot see
    that the LoRa died is one failure away from going blind without warning.
    """

    def __init__(self, link_id, name, paths=None):
        self.link_id = link_id
        self.name = name
        self.paths = list(paths or [])

    def add_path(self, path):
        self.paths.append(path)
        return path

    def _rollup(self, now, attribute):
        if not self.paths:
            return NO_DATA
        statuses = [getattr(p, attribute)(now) for p in self.paths]
        live = [s for s in statuses if s != DISABLED]
        if not live:
            return DISABLED
        return min(live, key=lambda s: STATUS_RANK[s])

    def status(self, now):
        return self._rollup(now, "status")

    def data_status(self, now):
        return self._rollup(now, "data_status")

    @property
    def redundant(self):
        return len([p for p in self.paths if p.enabled]) > 1

    def carrying_alone(self, now):
        """The only path still delivering, when redundancy has been lost.

        Returns None when there is no redundancy to lose or when more than one
        path is still healthy.
        """
        healthy = [
            p for p in self.paths if p.enabled and p.data_status(now) == NOMINAL
        ]
        if len(self.paths) > 1 and len(healthy) == 1:
            return healthy[0].path_id
        return None

    def snapshot(self, now):
        return {
            "link_id": self.link_id,
            "name": self.name,
            "status": self.status(now),
            "data_status": self.data_status(now),
            "redundant": self.redundant,
            "carrying_alone": self.carrying_alone(now),
            "paths": [p.snapshot(now) for p in self.paths],
        }


class LinkMonitor:
    """All three links. Each is reported entirely on its own."""

    def __init__(self):
        self.links = {}
        self._paths = {}

    def add_link(self, link_id, name):
        link = LinkHealth(link_id, name)
        self.links[link_id] = link
        return link

    def add_path(self, link_id, path_id, description="", **options):
        if link_id not in self.links:
            raise KeyError("no such link: %s" % link_id)
        path = PathHealth(path_id, description, **options)
        self.links[link_id].add_path(path)
        self._paths[path_id] = path
        return path

    def path(self, path_id):
        return self._paths.get(path_id)

    def link_of(self, path_id):
        for link in self.links.values():
            for path in link.paths:
                if path.path_id == path_id:
                    return link
        return None

    def snapshot(self, now):
        """Every link, independently. Never a single combined health figure."""
        return {link_id: link.snapshot(now) for link_id, link in self.links.items()}
