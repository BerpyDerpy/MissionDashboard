"""
Merging redundant paths into one logical link.

Link 1 goes out over two radios, so the same packet arrives twice. This is the
one place that decides which copy counts.

The rule is FIRST USABLE COPY WINS, and the important half of that is USABLE. A
packet is only remembered as seen once a copy of it has actually decoded. So if
the LoRa delivers packet 4471 with a bad CRC and the XBee delivers the same
packet intact, the corrupt copy is rejected, the count is not marked as seen,
and the good copy is accepted normally. Redundancy stops being only an uptime
measure and starts being error correction, at no extra cost.

The alternative, waiting a moment to see whether a cleaner copy turns up before
committing, would buy slightly better data at the price of latency on every
single packet. On a live flight display that is the wrong trade.

Duplicates are counted rather than discarded silently, because the duplicate
rate is how an operator can tell that both radios are genuinely working.
"""

from dataclasses import dataclass
from typing import Optional

from ..packet import Severity, decode

# A packet count this far below the highest seen means the flight computer
# restarted rather than that we are looking at an old duplicate.
RESTART_GAP = 50

# How many recent packet counts to remember for duplicate detection. At 10 Hz
# this is a minute of history, far longer than any plausible path skew.
DEFAULT_DEDUP_WINDOW = 600

ACCEPTED = "ACCEPTED"
DUPLICATE = "DUPLICATE"
REJECTED = "REJECTED"


@dataclass
class IngestResult:
    outcome: str
    frame: object
    decoded: object
    packet: object = None
    gap: Optional[tuple] = None
    restart: bool = False

    @property
    def accepted(self):
        return self.outcome == ACCEPTED

    @property
    def severity(self):
        return self.decoded.severity

    @property
    def suspect(self):
        return self.decoded.severity == Severity.SUSPECT


class LinkAggregator:
    """Decodes and deduplicates every frame arriving on one logical link."""

    def __init__(
        self,
        link_id,
        expected_team_id=None,
        require_crc=False,
        dedup_window=DEFAULT_DEDUP_WINDOW,
    ):
        self.link_id = link_id
        self.expected_team_id = expected_team_id
        self.require_crc = require_crc
        self.dedup_window = dedup_window

        self._seen = set()
        self._order = []
        self.highest_count = None

        self.accepted = 0
        self.duplicates = 0
        self.rejected = 0
        self.restarts = 0
        self.gaps = []
        self.recent_rejects = []

    def ingest(self, frame):
        """Decode one raw frame and decide whether it is new, a copy or junk."""
        decoded = decode(
            frame.line,
            expected_team_id=self.expected_team_id,
            require_crc=self.require_crc,
        )

        if not decoded.usable:
            self.rejected += 1
            self.recent_rejects.append((frame, decoded))
            if len(self.recent_rejects) > 50:
                self.recent_rejects.pop(0)
            return IngestResult(REJECTED, frame, decoded)

        packet = decoded.packet
        count = packet.packet_count

        restart = False
        if self.highest_count is not None and count < self.highest_count - RESTART_GAP:
            # Counting restarted from the beginning. Treating this as a wave of
            # duplicates would silently discard an entire second flight.
            restart = True
            self.restarts += 1
            self._seen.clear()
            del self._order[:]
            self.highest_count = None

        if count in self._seen:
            self.duplicates += 1
            return IngestResult(
                DUPLICATE, frame, decoded, packet=packet, restart=restart
            )

        gap = None
        if self.highest_count is not None and count > self.highest_count + 1:
            gap = (self.highest_count + 1, count - 1)
            self.gaps.append(gap)

        self._remember(count)
        if self.highest_count is None or count > self.highest_count:
            self.highest_count = count

        self.accepted += 1
        return IngestResult(
            ACCEPTED, frame, decoded, packet=packet, gap=gap, restart=restart
        )

    def _remember(self, count):
        self._seen.add(count)
        self._order.append(count)
        while len(self._order) > self.dedup_window:
            self._seen.discard(self._order.pop(0))

    @property
    def missing_count(self):
        """How many packets never arrived on any path of this link."""
        return sum(high - low + 1 for low, high in self.gaps)

    def snapshot(self):
        return {
            "link_id": self.link_id,
            "accepted": self.accepted,
            "duplicates": self.duplicates,
            "rejected": self.rejected,
            "restarts": self.restarts,
            "gaps": len(self.gaps),
            "missing": self.missing_count,
            "highest_count": self.highest_count,
        }
