"""
Ground station logging.

Three files, each with one job, and the split is deliberate.

  Flight_055.csv          The competition log. Byte for byte Annexure-2, no
                          extra columns, nothing but rows that were genuinely
                          received and decoded. This is the file that gets
                          submitted, so nothing convenient is allowed to creep
                          into it.

  Flight_055_ground.csv   Provenance. Which radio delivered each packet, when
                          the ground received it, and how clean it was. All the
                          things worth knowing that must not pollute the log
                          above.

  Flight_055_events.log   Everything else: link changes, state transitions,
                          commands, gaps, and the raw text of rejected rows so a
                          bad packet can be examined after the fact instead of
                          being thrown away.

Two rules that matter more than they look:

The log is NOT OPENED until CMD,START_TELEM has been sent following jury
clearance. Before that, writes are refused and counted. A refused write is a bug
worth seeing, so it is recorded rather than ignored.

Rows are written EXACTLY AS RECEIVED, never re-encoded from the parsed packet.
Re-encoding would quietly change float formatting and turn the log into the
ground station's opinion of what arrived instead of a record of what arrived.
"""

import csv
import os
import time

from ..packet import CSV_HEADER


def _stamp(at):
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(at)) + ".%03d" % (
        int((at % 1) * 1000)
    )


class GroundLogger:
    def __init__(self, directory, team_id="055", write_header=True):
        self.directory = directory
        self.team_id = team_id
        self.write_header = write_header

        self.armed = False
        self.opened_at = None
        self.rows_written = 0
        self.refused_writes = 0
        self.packets_missing = 0

        self._flight = None
        self._ground = None
        self._events = None
        self._ground_csv = None
        self._events_csv = None

        # Things happen before clearance that are worth keeping: the uplink
        # being armed, sensors being zeroed, packets arriving during a dry run.
        # Those events are held here and written once the log opens, so the
        # record starts before the file does. Packets are a different matter and
        # are still refused outright, because the competition log must contain
        # nothing from before clearance.
        self._pending_events = []
        self.max_pending_events = 500

    # ------------------------------------------------------------------ paths

    @property
    def flight_path(self):
        return os.path.join(self.directory, "Flight_%s.csv" % self.team_id)

    @property
    def ground_path(self):
        return os.path.join(self.directory, "Flight_%s_ground.csv" % self.team_id)

    @property
    def events_path(self):
        return os.path.join(self.directory, "Flight_%s_events.log" % self.team_id)

    # -------------------------------------------------------------- lifecycle

    def arm(self, now=None):
        """Open the logs. Called only once START_TELEM has gone out."""
        if self.armed:
            return False

        now = time.time() if now is None else now
        os.makedirs(self.directory, exist_ok=True)

        self._flight = open(self.flight_path, "a", encoding="utf-8")
        self._ground = open(self.ground_path, "a", encoding="utf-8", newline="")
        self._events = open(self.events_path, "a", encoding="utf-8", newline="")

        # Event details contain commas, both from command strings and from the
        # raw text of rejected rows, so these two go through a proper CSV writer
        # rather than string concatenation. The flight log does not, because it
        # must stay exactly as received.
        self._ground_csv = csv.writer(self._ground)
        self._events_csv = csv.writer(self._events)

        if self.write_header and self._flight.tell() == 0:
            self._flight.write(CSV_HEADER + "\n")
        if self._ground.tell() == 0:
            self._ground_csv.writerow(
                ["RECEIVED_AT", "PACKET_COUNT", "PATH_ID", "SEVERITY"]
            )

        self.armed = True
        self.opened_at = now

        held = self._pending_events
        self._pending_events = []
        for stamped_at, kind, detail in held:
            self._events_csv.writerow([_stamp(stamped_at), kind, detail])
        if held:
            self.log_event(
                "PRE_CLEARANCE",
                "%d events recorded before the log was opened" % len(held),
                now,
            )

        self.log_event("LOG_OPENED", "ground logging started after clearance", now)
        return True

    def close(self):
        for handle in (self._flight, self._ground, self._events):
            if handle is not None:
                handle.close()
        self._flight = None
        self._ground = None
        self._events = None
        self._ground_csv = None
        self._events_csv = None
        self.armed = False

    # ---------------------------------------------------------------- writing

    def log_packet(self, raw_line, packet, path_id, severity, received_at):
        """Record one accepted packet across the flight and ground logs."""
        if not self.armed:
            self.refused_writes += 1
            return False

        self._flight.write(raw_line.strip() + "\n")
        self._flight.flush()

        self._ground_csv.writerow(
            [_stamp(received_at), packet.packet_count, path_id, severity.name]
        )
        self._ground.flush()

        self.rows_written += 1
        return True

    def log_rejected(self, raw_line, reasons, path_id, received_at):
        """Keep a bad row so it can be looked at, out of the competition log."""
        detail = "%s | %s | %s" % (path_id, "; ".join(reasons), raw_line.strip())
        return self.log_event("REJECTED", detail, received_at)

    def log_command(self, text, status, at):
        return self.log_event("COMMAND", "%s -> %s" % (text.strip(), status), at)

    def log_gap(self, first_missing, last_missing, at):
        count = last_missing - first_missing + 1
        self.packets_missing += count
        return self.log_event(
            "GAP",
            "packets %d to %d never arrived on any path (%d missing)"
            % (first_missing, last_missing, count),
            at,
        )

    def log_event(self, kind, detail, at=None):
        at = time.time() if at is None else at

        if not self.armed:
            # Held rather than lost. See the note in __init__.
            if len(self._pending_events) < self.max_pending_events:
                self._pending_events.append((at, kind, detail))
            return True

        self._events_csv.writerow([_stamp(at), kind, detail])
        self._events.flush()
        return True

    # --------------------------------------------------------------- reporting

    def snapshot(self):
        return {
            "armed": self.armed,
            "path": self.flight_path if self.armed else None,
            "rows_written": self.rows_written,
            "refused_writes": self.refused_writes,
            "packets_missing": self.packets_missing,
            # Stated plainly so the display can repeat it: this file has holes
            # in it wherever the RF link dropped, and that is expected. The
            # onboard SD card is the authoritative flight record.
            "authoritative": False,
        }
