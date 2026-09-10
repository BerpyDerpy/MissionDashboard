"""
Bounded chart history.

Only accepted packets get in here. A rejected row never reaches this class at
all, which is the structural reason a malformed packet cannot corrupt the
charts: there is no code path from a REJECT result to the history buffer.

A field that failed to parse arrives as None. Nones are kept rather than
dropped, so the packet count and the series stay aligned, and series() filters
them out at read time. A chart drawn from a series with a hole in it shows a
gap, which is the truth, rather than a straight line across the missing region,
which is a lie.
"""

from collections import deque

# 10 Hz for ten minutes. A competition flight is about two minutes, so this
# holds the whole thing several times over with room for a long pad hold.
DEFAULT_CAPACITY = 6000

CHART_FIELDS = [
    "altitude",
    "pressure",
    "temperature",
    "voltage",
    "gnss_alt",
    "gnss_sats",
    "accel_x",
    "accel_y",
    "accel_z",
    "gyro_spin_rate",
    "pitch",
    "roll",
    "yaw",
]


class History:
    def __init__(self, capacity=DEFAULT_CAPACITY):
        self.capacity = capacity
        self.entries = deque(maxlen=capacity)
        self.max_altitude = None
        self.max_altitude_at = None
        self.total_accepted = 0

    def append(self, packet, received_at):
        self.entries.append((received_at, packet))
        self.total_accepted += 1

        if packet.altitude is not None:
            if self.max_altitude is None or packet.altitude > self.max_altitude:
                self.max_altitude = packet.altitude
                self.max_altitude_at = packet.timestamp

    @property
    def latest(self):
        if not self.entries:
            return None
        return self.entries[-1][1]

    @property
    def latest_received_at(self):
        if not self.entries:
            return None
        return self.entries[-1][0]

    def __len__(self):
        return len(self.entries)

    def series(self, field_name, since=None):
        """Return [(packet_timestamp, value)] for one field, Nones removed.

        since filters on the packet's own TIMESTAMP, for zooming a chart.
        """
        points = []
        for _, packet in self.entries:
            value = getattr(packet, field_name, None)
            if value is None:
                continue
            if since is not None and packet.timestamp < since:
                continue
            points.append((packet.timestamp, value))
        return points

    def recent(self, count):
        """The last count packets, newest last."""
        if count <= 0:
            return []
        return [packet for _, packet in list(self.entries)[-count:]]

    def clear(self):
        self.entries.clear()
        self.max_altitude = None
        self.max_altitude_at = None
        self.total_accepted = 0
