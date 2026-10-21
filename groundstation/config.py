"""
One place for everything an operator might need to change.

Until now the tunable numbers lived next to the code that used them, which is
fine while the code is being written and bad on a launch field. This gathers
them into a single object that can be loaded from a JSON file, so a change of
serial port or staleness threshold does not mean opening six modules.

The important part is the sources list. Switching the whole ground station from
the simulator to real radios is an edit to that list and nothing else, which is
the promise the TelemetrySource interface was built to keep:

    "sources": [
      {"kind": "serial", "link": "LINK1", "path_id": "LORA",
       "port": "/dev/tty.usbserial-A9007UX1", "baud": 9600}
    ]

Unknown keys are an error, never a shrug. A misspelt setting that is silently
ignored is a setting that quietly does not apply, and finding that out during a
flight is exactly the kind of surprise this file exists to prevent.
"""

import json
import os
from dataclasses import dataclass, field, fields
from typing import List

DEFAULT_SIM_SOURCES = [
    {
        "kind": "simulator",
        "link": "LINK1",
        "path_id": "LORA",
        "description": "868 MHz LoRa (simulated)",
        "seed": 11,
    },
    {
        "kind": "simulator",
        "link": "LINK1",
        "path_id": "XBEE",
        "description": "2.4 GHz XBee (simulated)",
        "seed": 12,
    },
]


@dataclass
class Config:
    # ------------------------------------------------------------- identity
    team_id: str = "055"
    log_directory: str = "logs"

    # ------------------------------------------------------------ telemetry
    # 1.0 s is ten missed packets at 10 Hz, 3.0 s is thirty.
    stale_after_s: float = 1.0
    lost_after_s: float = 3.0
    # Annexure-2 defines no checksum. Turn this on once the flight software is
    # known to send a CRC, after which a packet arriving without one is itself
    # evidence of damage.
    require_crc: bool = False
    history_capacity: int = 6000
    dedup_window: int = 600

    # -------------------------------------------------------------- control
    # The uplink starts inhibited. Transmitting outside the assigned slot is a
    # disqualifying offence, so this defaults to safe rather than convenient.
    transmit_inhibited: bool = True
    command_timeout_s: float = 3.0
    arm_expiry_s: float = 120.0
    sim_pressure_rate_hz: float = 1.0

    # ------------------------------------------------------------------ plots
    # Annexure-2 carries no thrust field, so the thrust curve is derived from
    # the axial accelerometer as mass times ACCEL_Z. SET THIS TO YOUR ACTUAL
    # LIFT OFF MASS. Every number on that plot scales directly with it, so a
    # wrong mass produces a plausible looking curve that is simply untrue.
    vehicle_mass_kg: float = 4.2
    # How long after launch the thrust plot keeps showing. Long enough to cover
    # the burn with margin, short enough that the curve is not a spike lost in a
    # two minute flight.
    thrust_window_s: float = 8.0

    # ------------------------------------------------------------------ web
    host: str = "127.0.0.1"
    port: int = 8080
    poll_hz: float = 20.0
    push_hz: float = 10.0
    chart_every: int = 5
    max_chart_points: int = 1500

    # -------------------------------------------------------------- sources
    sources: List[dict] = field(default_factory=lambda: list(DEFAULT_SIM_SOURCES))

    # ----------------------------------------------------------------- rules

    def validate(self):
        """Catch settings that are wrong in ways that would matter later."""
        problems = []

        if not self.team_id:
            problems.append("team_id must not be empty")
        if self.stale_after_s <= 0:
            problems.append("stale_after_s must be positive")
        if self.lost_after_s <= self.stale_after_s:
            problems.append(
                "lost_after_s (%s) must be greater than stale_after_s (%s)"
                % (self.lost_after_s, self.stale_after_s)
            )
        if self.push_hz <= 0 or self.poll_hz <= 0:
            problems.append("poll_hz and push_hz must be positive")
        if self.poll_hz < self.push_hz:
            problems.append(
                "poll_hz (%s) should be at least push_hz (%s), otherwise the "
                "page is updated more often than the radios are read"
                % (self.poll_hz, self.push_hz)
            )
        if self.history_capacity < 100:
            problems.append("history_capacity is too small to chart a flight")
        for name in (
            "vehicle_mass_kg",
            "thrust_window_s",
            "command_timeout_s",
            "arm_expiry_s",
            "sim_pressure_rate_hz",
        ):
            if getattr(self, name) <= 0:
                problems.append("%s must be positive" % name)
        if self.dedup_window < 1:
            problems.append("dedup_window must be at least 1 packet")
        if self.chart_every < 1:
            problems.append("chart_every must be at least 1")
        if self.max_chart_points < 100:
            problems.append("max_chart_points is too small to draw a flight")
        if not self.sources:
            problems.append("no sources configured, the ground station would be deaf")

        for index, source in enumerate(self.sources):
            if "kind" not in source:
                problems.append("sources[%d] has no 'kind'" % index)
            if "path_id" not in source:
                problems.append("sources[%d] has no 'path_id'" % index)

        path_ids = [s.get("path_id") for s in self.sources]
        duplicates = {p for p in path_ids if path_ids.count(p) > 1}
        if duplicates:
            problems.append(
                "duplicate path_id values: %s. Each physical radio needs its own."
                % ", ".join(sorted(str(d) for d in duplicates))
            )

        return problems

    def check(self):
        problems = self.validate()
        if problems:
            raise ValueError(
                "configuration is not usable:\n  " + "\n  ".join(problems)
            )
        return self


def config_from_dict(values):
    """Build a Config from a plain dict, rejecting anything unrecognised."""
    known = {f.name for f in fields(Config)}
    unknown = sorted(set(values) - known)
    if unknown:
        raise ValueError(
            "unknown configuration key(s): %s. Known keys are: %s"
            % (", ".join(unknown), ", ".join(sorted(known)))
        )
    return Config(**values)


def load_config(path):
    """Read a JSON configuration file."""
    with open(path, "r", encoding="utf-8") as handle:
        try:
            values = json.load(handle)
        except ValueError as error:
            raise ValueError("%s is not valid JSON: %s" % (path, error))

    if not isinstance(values, dict):
        raise ValueError("%s must contain a JSON object" % path)

    return config_from_dict(values).check()


def config_to_dict(config):
    """Every setting as plain JSON safe values. Sources are copied, not shared."""
    values = {f.name: getattr(config, f.name) for f in fields(Config)}
    values["sources"] = [dict(entry) for entry in config.sources]
    return values


def save_config(config, path):
    """Write a Config out so load_config reads back exactly the same thing.

    Written to a temporary file and moved into place, so a crash halfway through
    a save leaves the previous settings rather than half a JSON object.
    """
    temporary = path + ".tmp"
    with open(temporary, "w", encoding="utf-8") as handle:
        json.dump(config_to_dict(config), handle, indent=2)
        handle.write("\n")
    os.replace(temporary, path)
    return path


def write_example(path):
    """Write a commented starting point. JSON has no comments, so the keys are
    simply all present with their defaults, which is its own documentation."""
    return save_config(Config(), path)
