"""
The one interface every telemetry input goes through.

The whole point of this file is that the simulator, a replayed CSV and the real
E22 radio are indistinguishable to everything above them. Switching from the
simulator to hardware is a config change because both sit behind TelemetrySource
and both hand back exactly the same thing.

That thing is a RawFrame: the bytes as they arrived, decoded to text, with no
interpretation applied. Sources are deliberately dumb. A source never parses,
never validates and never decides whether a row is good. It reports what
arrived and when it arrived, and packet.decode() is the single place that judges
whether the contents can be trusted. If a radio delivers a line of noise, that
is a RawFrame containing noise, not an exception and not a silent discard.

One TelemetrySource instance represents one PHYSICAL PATH, not a logical link.
Link 1 is carried by two paths, the 868 MHz LoRa and the 2.4 GHz XBee, so it is
two sources. Merging those two into one logical link, and deduplicating the
packets that arrive on both, is the aggregator's job in the next chunk.
"""

import time
from dataclasses import dataclass


@dataclass
class RawFrame:
    """One line of text as it came off a path, plus when we received it.

    received_at is a wall clock time.time() value. It is the ground station's
    own clock, never the rocket's, because staleness has to be measured against
    something the rocket cannot influence. A frozen or lying TIMESTAMP field
    must not be able to make old data look current.
    """

    line: str
    received_at: float
    path_id: str


class TelemetrySource:
    """A route by which raw telemetry rows reach the ground station.

    Subclasses implement poll(). Everything else has a working default.
    """

    def __init__(self, path_id, description=""):
        self.path_id = path_id
        self.description = description or path_id
        self._running = False

    def start(self, now=None):
        """Open the path. Safe to call more than once.

        now exists so tests can drive a source from an injected clock instead of
        sleeping through a two minute flight.
        """
        self._running = True

    def stop(self):
        """Close the path. Safe to call more than once, and safe if never started."""
        self._running = False

    @property
    def is_running(self):
        return self._running

    def poll(self, now=None):
        """Return every RawFrame that has arrived since the last call.

        Non blocking. Returns an empty list when nothing has arrived. Must never
        raise because of bad incoming data.
        """
        raise NotImplementedError

    @property
    def can_transmit(self):
        """True when this path can carry uplink commands as well as downlink."""
        return False

    def send_command(self, text):
        """Send an ASCII telecommand. Returns True if it was accepted for send.

        Returns False on a receive only path, such as a replayed file. Callers
        must check the result rather than assuming a command went out.
        """
        return False

    def __repr__(self):
        return "<%s path_id=%s running=%s>" % (
            type(self).__name__,
            self.path_id,
            self._running,
        )


def now_or_clock(now):
    """Let callers inject a time for deterministic tests, or use the wall clock."""
    return time.time() if now is None else now
