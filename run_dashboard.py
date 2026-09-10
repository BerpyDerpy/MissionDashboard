#!/usr/bin/env python3
"""
Start the mission control dashboard.

    python3 run_dashboard.py                          simulated flight
    python3 run_dashboard.py --config mission.json    from a config file
    python3 run_dashboard.py --write-example c.json   write a starting config
    python3 run_dashboard.py --replay Flight_055.csv  replay a recorded log

Moving to real radios means editing the "sources" list in the config file. No
code changes, because every input sits behind the same interface.
"""

import argparse
import sys
import time
import webbrowser

from groundstation.build import build_station
from groundstation.config import Config, load_config, write_example
from groundstation.radio_config import unresolved
from groundstation.web.server import serve


def apply_overrides(config, options):
    """Command line flags win over the config file."""
    for name in ["team_id", "log_directory", "host", "port"]:
        value = getattr(options, name)
        if value is not None:
            setattr(config, name, value)

    if options.require_crc:
        config.require_crc = True

    if options.replay:
        config.sources = [
            {"kind": "replay", "link": "LINK1", "path_id": "REPLAY",
             "path": options.replay, "description": "replayed log"}
        ]

    return config.check()


def main():
    parser = argparse.ArgumentParser(description="ARKA mission control dashboard")
    parser.add_argument("--config", help="JSON configuration file")
    parser.add_argument(
        "--write-example",
        metavar="PATH",
        help="write a configuration file with every default filled in, then exit",
    )
    parser.add_argument("--team-id")
    parser.add_argument("--log-directory")
    parser.add_argument("--host")
    parser.add_argument("--port", type=int)
    parser.add_argument("--replay", help="replay a recorded CSV instead")
    parser.add_argument("--require-crc", action="store_true")
    parser.add_argument(
        "--no-auto-start",
        action="store_true",
        help="never send START_TELEM automatically, even on the simulator",
    )
    parser.add_argument("--no-browser", action="store_true")
    options = parser.parse_args()

    if options.write_example:
        print("wrote %s" % write_example(options.write_example))
        return 0

    try:
        config = load_config(options.config) if options.config else Config()
        config = apply_overrides(config, options)
    except (OSError, ValueError) as error:
        print("configuration problem: %s" % error, file=sys.stderr)
        return 2

    station = build_station(config)
    runner, server = serve(station, config=config)

    kinds = {entry.get("kind") for entry in config.sources}
    simulated_only = kinds <= {"simulator", "sim"}

    print("mission control on http://%s:%d/" % (config.host, config.port))
    print("team %s, logs in %s" % (config.team_id, config.log_directory))
    for entry in config.sources:
        print(
            "  %-6s %-6s %s"
            % (entry.get("link", "LINK1"), entry.get("path_id"), entry.get("kind"))
        )

    # A radio still on placeholder settings is worth saying out loud before a
    # flight rather than discovering afterwards.
    missing = unresolved()
    if missing:
        print("radio configuration still unresolved: %s" % ", ".join(missing))
        print("  edit groundstation/radio_config.py when the answers are known")

    # Telemetry is off until commanded, which is correct and leaves a blank
    # screen. On a pure simulator that is unhelpful, so start it here. Against
    # anything real it is never automatic: START_TELEM goes out after jury
    # clearance and not a moment before.
    if simulated_only and not options.no_auto_start:
        time.sleep(0.3)
        with runner.lock:
            station.enable_transmit()
            station.send("START_TELEM")
        print("simulator: uplink armed and telemetry started automatically")
    else:
        print("uplink is INHIBITED. Arm it from the command panel when cleared.")

    print("ctrl-c to stop")
    if not options.no_browser:
        webbrowser.open("http://%s:%d/" % (config.host, config.port))

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nstopping")
    finally:
        runner.stop()
        server.shutdown()
    return 0


if __name__ == "__main__":
    sys.exit(main())
