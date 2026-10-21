"""
What the dashboard's settings drawer may change, and when the change lands.

Every setting is one of three kinds, and the page shows which beside each field,
because a setting that looks applied and is not is worse than no setting at all:

  LIVE      takes effect on the running station the moment it is saved.
  RESTART   needs the station rebuilt: identity, logging, history size and
            which radios exist. Saved straight away, applied on restart.
  FIXED     not editable from a browser. The listening address cannot sensibly
            be changed by the page being served from it, and the uplink's power
            up state stays inhibited whatever anybody clicks.

Changes are checked twice before they are accepted: once by Config.validate,
and once by building a throwaway station from them, which is the only check
that catches a sources list the real build would refuse.
"""

import glob
import math
import os

from .build import REPLAY_KINDS, SERIAL_KINDS, build_station
from .config import DEFAULT_SIM_SOURCES, Config, config_to_dict
from .radio_config import (
    BACKUP,
    CAN7USAT,
    GCU,
    LORA,
    MAIN,
    TX_POWER_FLIGHT_DBM,
    TX_POWER_PAD_DBM,
    XBEE,
    unresolved,
)
from .sources.replay import looks_like_header

LIVE = (
    "stale_after_s",
    "lost_after_s",
    "require_crc",
    "dedup_window",
    "command_timeout_s",
    "arm_expiry_s",
    "sim_pressure_rate_hz",
    "vehicle_mass_kg",
    "thrust_window_s",
    "poll_hz",
    "push_hz",
    "chart_every",
    "max_chart_points",
)
RESTART = ("team_id", "log_directory", "history_capacity", "sources")
FIXED = ("host", "port", "transmit_inhibited")

DEFAULT_SETTINGS_FILE = "mission.json"

TYPE_WORDS = {
    bool: "on or off",
    int: "a whole number",
    float: "a number",
    str: "text",
    list: "a list of sources",
}


class SettingsError(ValueError):
    def __init__(self, problems):
        super().__init__("; ".join(problems))
        self.problems = list(problems)


# ---------------------------------------------------------------- changing


def _coerce(name, value, current):
    """Accept a value only if it is the same kind of thing as the current one."""
    kind = type(current)
    if kind is bool:
        if isinstance(value, bool):
            return value
    elif kind is int:
        if isinstance(value, int) and not isinstance(value, bool):
            return value
        if isinstance(value, float) and value.is_integer():
            return int(value)
    elif kind is float:
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            if math.isfinite(value):
                return float(value)
    elif kind is str:
        if isinstance(value, str):
            return value.strip()
    elif kind is list:
        if isinstance(value, list) and all(isinstance(e, dict) for e in value):
            return [dict(entry) for entry in value]
    raise ValueError(
        "%s must be %s, not %r" % (name, TYPE_WORDS.get(kind, kind.__name__), value)
    )


def _check_sources(sources):
    """The mistakes a build would accept and a launch field would not."""
    problems = []
    for entry in sources:
        name = entry.get("path_id") or "a source"
        kind = entry.get("kind")
        if kind in SERIAL_KINDS and not str(entry.get("port") or "").strip():
            problems.append("%s has no serial port chosen" % name)
        if kind in REPLAY_KINDS:
            path = str(entry.get("path") or "").strip()
            if not path:
                problems.append("%s has no replay file chosen" % name)
            elif not os.path.isfile(path):
                problems.append("%s: replay file %s does not exist" % (name, path))
    return problems


def merge(config, changes):
    """A new Config with the changes applied, or SettingsError saying why not.

    The original is never modified, so a refused change leaves nothing behind.
    """
    if not isinstance(changes, dict):
        raise SettingsError(["expected an object of settings"])

    values = config_to_dict(config)
    problems = []
    for name, value in changes.items():
        if name not in values:
            problems.append("unknown setting '%s'" % name)
        elif name in FIXED:
            problems.append("%s cannot be changed from the dashboard" % name)
        else:
            try:
                values[name] = _coerce(name, value, values[name])
            except ValueError as error:
                problems.append(str(error))
    if problems:
        raise SettingsError(problems)

    candidate = Config(**values)
    problems = candidate.validate() + _check_sources(candidate.sources)
    if not problems:
        try:
            build_station(candidate)
        except (ValueError, KeyError, TypeError) as error:
            problems.append(str(error))
    if problems:
        raise SettingsError(problems)
    return candidate


def differing(first, second, names):
    return [name for name in names if getattr(first, name) != getattr(second, name)]


def with_live_values(running, saved, names):
    """The running config, with the named live values taken from saved."""
    values = config_to_dict(running)
    for name in names:
        values[name] = getattr(saved, name)
    return Config(**values)


# ------------------------------------------------------------- reference


def _hex(value, digits):
    return None if value is None else "0x%0*X" % (digits, value)


def radio_reference():
    """The assigned radio settings, for reading only.

    These come from the official assignment row and are not editable here on
    purpose: see radio_config.py for why recomputing them is a silent failure.
    """
    def channels(radio):
        return [
            ["Main channel", radio["channels"].get(MAIN)],
            ["Backup channel", radio["channels"].get(BACKUP)],
        ]

    return {
        "radios": [
            {
                "path_id": LORA["path_id"],
                "name": LORA["description"],
                "rows": channels(LORA) + [
                    ["Spreading factor", LORA["spreading_factor"]],
                    ["Bandwidth", LORA["bandwidth"]],
                    ["Coding rate", LORA["coding_rate"]],
                    ["Sync word", _hex(LORA["sync_word"], 2)],
                    ["SX126x register", _hex(LORA["sync_word_sx126x"], 4)],
                ],
            },
            {
                "path_id": XBEE["path_id"],
                "name": XBEE["description"],
                "rows": channels(XBEE) + [["PAN ID", _hex(XBEE["pan_id"], 4)]],
            },
            {
                "path_id": CAN7USAT["path_id"],
                "name": CAN7USAT["description"],
                "rows": channels(CAN7USAT),
            },
            {
                "path_id": GCU["path_id"],
                "name": GCU["description"],
                "rows": [["Radio", GCU["radio"]], ["Frequency", GCU["frequency"]]],
            },
        ],
        "tx_power_dbm": {"pad": TX_POWER_PAD_DBM, "flight": TX_POWER_FLIGHT_DBM},
        "unresolved": unresolved(),
    }


# ------------------------------------------------------------------ files

SERIAL_PATTERNS = (
    "/dev/cu.usb*",
    "/dev/tty.usb*",
    "/dev/cu.SLAB*",
    "/dev/tty.SLAB*",
    "/dev/cu.wchusbserial*",
    "/dev/tty.wchusbserial*",
    "/dev/ttyUSB*",
    "/dev/ttyACM*",
)
# Always present on a Mac and never a radio.
SERIAL_IGNORED = ("Bluetooth-Incoming-Port", "debug-console")

SKIP_DIRECTORIES = {
    ".git", ".venv", "venv", "env", "__pycache__", "node_modules",
    ".pytest_cache", "build", "dist", ".idea", ".vscode",
}
MAX_DEPTH = 3
MAX_FILES = 200


def serial_ports():
    """Serial devices that could be a radio, with a description when known."""
    found = {}
    try:
        from serial.tools import list_ports

        for port in list_ports.comports():
            found[port.device] = port.description or ""
    except Exception:
        # pyserial is optional. The globs below still find USB adapters.
        pass
    for pattern in SERIAL_PATTERNS:
        for device in glob.glob(pattern):
            found.setdefault(device, "")

    return [
        {"path": device, "description": "" if found[device] == "n/a" else found[device]}
        for device in sorted(found)
        if not any(word in device for word in SERIAL_IGNORED)
    ]


def _classify(path):
    """flight_log for anything a replay can use, csv for anything else."""
    name = os.path.basename(path)
    if name.startswith("Flight_"):
        return "flight_log"
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as handle:
            first = handle.readline()
    except OSError:
        return "csv"
    return "flight_log" if looks_like_header(first) else "csv"


def data_files(roots):
    """CSV files under the given folders: replay logs and pressure profiles.

    The ground logs (_ground.csv) are left out. They describe which radio
    delivered each packet and are neither replayable nor a pressure profile.
    """
    seen = set()
    files = []
    here = os.getcwd()

    for root in roots:
        if not root or not os.path.isdir(root):
            continue
        base_depth = os.path.abspath(root).rstrip(os.sep).count(os.sep)
        for folder, directories, names in os.walk(root):
            depth = os.path.abspath(folder).count(os.sep) - base_depth
            directories[:] = [
                d for d in sorted(directories)
                if d not in SKIP_DIRECTORIES and not d.startswith(".")
                and depth < MAX_DEPTH
            ]
            for name in sorted(names):
                if not name.lower().endswith(".csv") or name.endswith("_ground.csv"):
                    continue
                full = os.path.join(folder, name)
                real = os.path.realpath(full)
                if real in seen:
                    continue
                seen.add(real)
                try:
                    stat = os.stat(full)
                except OSError:
                    continue
                shown = os.path.relpath(full, here)
                if shown.startswith(".."):
                    shown = os.path.abspath(full)
                files.append(
                    {
                        "path": shown,
                        "kind": _classify(full),
                        "size": stat.st_size,
                        "modified": stat.st_mtime,
                    }
                )
                if len(files) >= MAX_FILES:
                    return files

    files.sort(key=lambda entry: entry["modified"], reverse=True)
    return files


def discover(config):
    """Everything on this machine the settings page might want to point at."""
    return {
        "root": os.getcwd(),
        "serial_ports": serial_ports(),
        "data_files": data_files([os.getcwd(), config.log_directory]),
    }


def describe(running, saved, settings_path):
    """What the settings page needs to draw itself."""
    return {
        "values": config_to_dict(saved),
        "defaults": config_to_dict(Config()),
        "default_sim_sources": [dict(entry) for entry in DEFAULT_SIM_SOURCES],
        "live": list(LIVE),
        "restart": list(RESTART),
        "fixed": list(FIXED),
        "pending_restart": differing(running, saved, RESTART),
        "settings_file": settings_path,
        "address": "%s:%d" % (running.host, running.port),
        "reference": radio_reference(),
    }
