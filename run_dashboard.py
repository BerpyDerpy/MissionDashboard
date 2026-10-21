#!/usr/bin/env python3
"""
Start the mission control dashboard.

    python3 run_dashboard.py                          simulated flight
    python3 run_dashboard.py --config mission.json    from a config file
    python3 run_dashboard.py --write-example c.json   write a starting config
    python3 run_dashboard.py --replay Flight_055.csv  replay a recorded log

Moving to real radios means editing the "sources" list in the config file, or
the Links tab of the dashboard's settings. No code changes, because every input
sits behind the same interface.

Settings changed on the dashboard are saved to the --config file, or to
mission.json when none is given, and that file is loaded on the next start.
"""

import argparse
import copy
import os
import sys
import webbrowser

from groundstation.build import build_station, simulated_only
from groundstation.config import Config, load_config, write_example
from groundstation.radio_config import unresolved
from groundstation.settings import DEFAULT_SETTINGS_FILE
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


def auto_starter(enabled):
    """Telemetry is off until commanded, which is correct and leaves a blank
    screen. On a pure simulator that is unhelpful, so start it. Against anything
    real it is never automatic: START_TELEM goes out after jury clearance and
    not a moment before. Runs again after every restart from the dashboard.
    """
    def start(station, config):
        if enabled and simulated_only(config.sources):
            station.enable_transmit()
            station.send("START_TELEM")
            return True
        return False

    return start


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

    settings_path = options.config or DEFAULT_SETTINGS_FILE
    try:
        if os.path.exists(settings_path):
            config = load_config(settings_path)
        elif options.config:
            raise OSError("%s does not exist" % options.config)
        else:
            config = Config()
        # What the file says, before this run's flags. The dashboard shows and
        # saves these, so a one-off --replay never becomes the new default.
        saved = copy.deepcopy(config)
        config = apply_overrides(config, options)
    except (OSError, ValueError) as error:
        print("configuration problem: %s" % error, file=sys.stderr)
        return 2

    station = build_station(config)
    runner, server = serve(
        station,
        config=config,
        factory=build_station,
        on_start=auto_starter(not options.no_auto_start),
        settings_path=settings_path,
        saved_config=saved,
    )

    print("mission control on http://%s:%d/" % (config.host, config.port))
    print("team %s, logs in %s" % (config.team_id, config.log_directory))
    print("settings %s %s" % (
        "loaded from" if os.path.exists(settings_path) else "will be saved to",
        settings_path,
    ))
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

    if simulated_only(config.sources) and not options.no_auto_start:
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
