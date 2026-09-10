"""
Telemetry input paths.

Everything here sits behind TelemetrySource, so the rest of the ground station
does not know or care which one is feeding it.

    simulator   a synthetic flight, for use until the avionics exist
    replay      a recorded CSV played back at its original pace
    lora_serial the real E22 radio, added in a later chunk

create_source() is the single switch between them.
"""

from .base import RawFrame, TelemetrySource
from .replay import ReplaySource
from .serial_source import LineAssembler, SerialTelemetrySource
from .simulator import PathFaults, SimulatedFlight, SimulatedPath

__all__ = [
    "RawFrame",
    "TelemetrySource",
    "ReplaySource",
    "SerialTelemetrySource",
    "LineAssembler",
    "SimulatedFlight",
    "SimulatedPath",
    "PathFaults",
    "create_source",
]


def create_source(kind, **options):
    """Build a source by name. The one place the sim and hardware swap over.

    Unknown kinds raise, deliberately and loudly. A typo in a config file must
    not quietly leave the ground station listening to nothing on launch day.
    """
    if kind == "simulator":
        flight = options.pop("flight", None) or SimulatedFlight(
            **options.pop("flight_options", {})
        )
        return SimulatedPath(flight, **options)

    if kind == "replay":
        return ReplaySource(**options)

    # One class serves every radio. 'lora_serial' and 'xbee_serial' are kept as
    # names because that is how people refer to them, but there is nothing
    # module specific behind either: it is a UART carrying ASCII lines.
    if kind in ("serial", "lora_serial", "xbee_serial", "gcu_serial"):
        return SerialTelemetrySource(**options)

    raise ValueError(
        "unknown telemetry source '%s', expected one of: simulator, replay, "
        "serial, lora_serial, xbee_serial, gcu_serial" % kind
    )
