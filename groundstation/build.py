"""
Building a running ground station from a Config.

This is where the promise made in chunk 2 gets cashed in. Every telemetry input
sits behind the same TelemetrySource interface, so moving from the simulator to
real radios is a change to a list in a config file:

    {"kind": "simulator", "link": "LINK1", "path_id": "LORA"}
    {"kind": "serial",    "link": "LINK1", "path_id": "LORA", "port": "/dev/tty..."}

Nothing above this function knows or cares which one it got.
"""

from .config import Config
from .core import LINK1, LINK2, LINK3, GroundStation
from .sources import ReplaySource, SerialTelemetrySource, SimulatedFlight, SimulatedPath

LINKS = {"LINK1": LINK1, "LINK2": LINK2, "LINK3": LINK3}

SIMULATOR_KINDS = ("simulator", "sim")
SERIAL_KINDS = ("serial", "lora_serial", "xbee_serial", "gcu_serial")
REPLAY_KINDS = ("replay",)
SOURCE_KINDS = SIMULATOR_KINDS + SERIAL_KINDS + REPLAY_KINDS


def simulated_only(sources):
    """True when nothing in the sources list can reach real hardware."""
    return all(entry.get("kind") in SIMULATOR_KINDS for entry in sources)


def build_station(config=None, shared_flight=None):
    """Create a GroundStation with every configured source attached."""
    config = (config or Config()).check()
    station = GroundStation(config=config)

    # Simulated paths on the same link share one vehicle, because the two radios
    # of link 1 carry the same packets. Separate links get separate vehicles.
    flights = {}

    for entry in config.sources:
        entry = dict(entry)
        kind = entry.pop("kind")
        link_id = LINKS.get(entry.pop("link", "LINK1"))
        if link_id is None:
            raise ValueError(
                "source '%s' names an unknown link, expected one of %s"
                % (entry.get("path_id"), ", ".join(sorted(LINKS)))
            )

        source = _build_source(kind, entry, config, link_id, flights, shared_flight)
        station.add_source(source, link_id, entry.get("description", ""))

    return station


def _build_source(kind, entry, config, link_id, flights, shared_flight):
    path_id = entry.pop("path_id")
    description = entry.pop("description", "")

    if kind in SIMULATOR_KINDS:
        if shared_flight is not None:
            flight = shared_flight
        else:
            if link_id not in flights:
                flights[link_id] = SimulatedFlight(
                    team_id=config.team_id,
                    seed=entry.pop("flight_seed", 5),
                    pad_hold_s=entry.pop("pad_hold_s", 12.0),
                    require_start_telem=entry.pop("require_start_telem", True),
                    auto_launch=entry.pop("auto_launch", True),
                )
            flight = flights[link_id]
        return SimulatedPath(
            flight, path_id, description, seed=entry.pop("seed", 11)
        )

    if kind in SERIAL_KINDS:
        if "port" not in entry:
            raise ValueError(
                "serial source '%s' has no 'port'. Give it the device path, "
                "for example /dev/tty.usbserial-A9007UX1" % path_id
            )
        return SerialTelemetrySource(
            entry.pop("port"),
            baud=entry.pop("baud", 9600),
            path_id=path_id,
            description=description,
            reconnect_delay=entry.pop("reconnect_delay_s", 2.0),
        )

    if kind in REPLAY_KINDS:
        if "path" not in entry:
            raise ValueError("replay source '%s' has no 'path'" % path_id)
        return ReplaySource(
            entry.pop("path"),
            path_id=path_id,
            speed=entry.pop("speed", 1.0),
            loop=entry.pop("loop", False),
        )

    raise ValueError(
        "unknown source kind '%s'. Expected one of: %s"
        % (kind, ", ".join(SOURCE_KINDS))
    )
