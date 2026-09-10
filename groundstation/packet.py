"""
Annexure-2 telemetry packet codec.

One CSV row per packet, 18 comma separated fields:

    TEAM_ID, TIMESTAMP, PACKET_COUNT, ALTITUDE, PRESSURE,
    TEMPERATURE, VOLTAGE, GNSS_TIME, GNSS_LAT, GNSS_LON,
    GNSS_ALT, GNSS_SATS, ACCEL_X, ACCEL_Y, ACCEL_Z,
    GYRO_SPIN_RATE, FSW_STATE, OPTIONAL_DATA

OPTIONAL_DATA is a variable semicolon delimited key value string, for example:

    PITCH:2.4;ROLL:-1.1;YAW:181.0;KALT:1204.5;CRC:9A3C

Design rules that the rest of the ground station depends on:

1. decode() never raises. A malformed row comes back as a DecodeResult with
   severity REJECT, never as an exception. One bad packet must not be able to
   break the live view or the chart history.

2. A REJECT result always has packet=None. Rejected data cannot be rendered by
   accident, because there is no packet object to render.

3. Only identity and sequencing fields are critical. TEAM_ID, TIMESTAMP,
   PACKET_COUNT and FSW_STATE are what we need to identify, order and
   deduplicate a packet, so a problem in any of those rejects the row. Every
   other field degrades to None with a SUSPECT issue, so a corrupt TEMPERATURE
   never costs us the ALTITUDE that arrived in the same packet.

4. Unknown OPTIONAL_DATA keys are preserved, never discarded. When the flight
   software starts sending a new key, the dashboard can display it without a
   code change here.

Units assumed by the range checks (see UNITS_NOTE below):
    ALTITUDE, GNSS_ALT   metres
    PRESSURE             pascals, 1 Pa resolution
    TEMPERATURE          degrees Celsius
    VOLTAGE              volts
    ACCEL_X/Y/Z          m/s^2
    GYRO_SPIN_RATE       degrees/second
    PITCH, ROLL, YAW     degrees, 0.1 resolution
    TIMESTAMP            mission elapsed seconds, 0.1 resolution
"""

from dataclasses import dataclass, field
from enum import IntEnum
from typing import Dict, List, Optional
import re

UNITS_NOTE = (
    "PRESSURE is pascals at a resolution of 1 Pa, which the competition states "
    "explicitly. ACCEL_* is still assumed to be m/s^2, which it does not state. "
    "The codec is unit agnostic: only EXPECTED_RANGES and the encode format "
    "depend on the choice."
)

FIELD_NAMES = [
    "TEAM_ID",
    "TIMESTAMP",
    "PACKET_COUNT",
    "ALTITUDE",
    "PRESSURE",
    "TEMPERATURE",
    "VOLTAGE",
    "GNSS_TIME",
    "GNSS_LAT",
    "GNSS_LON",
    "GNSS_ALT",
    "GNSS_SATS",
    "ACCEL_X",
    "ACCEL_Y",
    "ACCEL_Z",
    "GYRO_SPIN_RATE",
    "FSW_STATE",
    "OPTIONAL_DATA",
]

FIELD_COUNT = len(FIELD_NAMES)

# Section B of the flight software overview, with the state 6 spelling taken
# from the competition document (AEROBREAK_RELEASE). overview.txt spells it
# AEROBRAKE_RELEASE in its table and calls it RECOVERY in the prose below. The
# competition document wins, since that is what the judges read. Only the
# display name varies; the code is what travels in the packet.
STATE_NAMES = {
    0: "BOOT",
    1: "TEST_MODE",
    2: "LAUNCH_PAD",
    3: "ASCENT",
    4: "PAYLOAD_SEP",
    5: "DESCENT",
    6: "AEROBREAK_RELEASE",
    7: "IMPACT",
}

MIN_STATE = 0
MAX_STATE = 7

# Checked only to raise a SUSPECT issue. A value outside these bounds is still
# shown to the operator, it is just marked as questionable.
EXPECTED_RANGES = {
    "ALTITUDE": (-500.0, 50000.0),
    "PRESSURE": (0.0, 120000.0),
    "TEMPERATURE": (-80.0, 85.0),
    "VOLTAGE": (0.0, 30.0),
    "GNSS_LAT": (-90.0, 90.0),
    "GNSS_LON": (-180.0, 180.0),
    "GNSS_ALT": (-500.0, 50000.0),
    "GNSS_SATS": (0, 64),
    "ACCEL_X": (-200.0, 200.0),
    "ACCEL_Y": (-200.0, 200.0),
    "ACCEL_Z": (-200.0, 200.0),
    "GYRO_SPIN_RATE": (-3000.0, 3000.0),
}

CRC_KEY = "CRC"
CRC_MARKER = ";CRC:"

GNSS_TIME_PATTERN = re.compile(r"^\d{1,2}:\d{2}:\d{2}(\.\d+)?$")


class Severity(IntEnum):
    """How much we trust a decoded row. Higher is worse."""

    OK = 0
    SUSPECT = 1
    REJECT = 2


@dataclass
class Issue:
    """One thing that was wrong, or worth noting, about a row."""

    severity: Severity
    field_name: str
    message: str

    def __str__(self):
        return "[%s] %s: %s" % (self.severity.name, self.field_name, self.message)


@dataclass
class TelemetryPacket:
    """One decoded Annexure-2 row.

    Critical fields are always populated on a usable packet. Every other field
    is Optional and is None when that particular value could not be parsed.
    """

    team_id: str
    timestamp: float
    packet_count: int
    fsw_state: int

    altitude: Optional[float] = None
    pressure: Optional[float] = None
    temperature: Optional[float] = None
    voltage: Optional[float] = None
    gnss_time: str = ""
    gnss_lat: Optional[float] = None
    gnss_lon: Optional[float] = None
    gnss_alt: Optional[float] = None
    gnss_sats: Optional[int] = None
    accel_x: Optional[float] = None
    accel_y: Optional[float] = None
    accel_z: Optional[float] = None
    gyro_spin_rate: Optional[float] = None

    pitch: Optional[float] = None
    roll: Optional[float] = None
    yaw: Optional[float] = None

    # Every OPTIONAL_DATA key that was present, including ones we do not know
    # about. Values are kept as strings so nothing is lost in conversion.
    optional: Dict[str, str] = field(default_factory=dict)
    optional_raw: str = ""

    @property
    def state_name(self):
        return STATE_NAMES.get(self.fsw_state, "UNKNOWN")


@dataclass
class DecodeResult:
    """The outcome of decoding one row. Returned for good and bad rows alike."""

    raw: str
    severity: Severity
    packet: Optional[TelemetryPacket]
    issues: List[Issue] = field(default_factory=list)
    crc_verified: bool = False

    @property
    def usable(self):
        """True when the packet may be displayed, logged and charted."""
        return self.packet is not None

    def reasons(self, minimum=Severity.SUSPECT):
        """Human readable issue strings at or above the given severity."""
        return [str(i) for i in self.issues if i.severity >= minimum]


def crc16_ccitt(data):
    """CRC-16/CCITT-FALSE. Polynomial 0x1021, initial value 0xFFFF."""
    crc = 0xFFFF
    for byte in data:
        crc ^= byte << 8
        for _ in range(8):
            if crc & 0x8000:
                crc = ((crc << 1) ^ 0x1021) & 0xFFFF
            else:
                crc = (crc << 1) & 0xFFFF
    return crc


def parse_optional_data(text):
    """Parse the semicolon delimited OPTIONAL_DATA field.

    Returns (values, issues). This is deliberately forgiving: empty segments are
    skipped, a segment with no colon is treated as a bare flag, and only the
    first colon splits so that values may themselves contain colons.
    """
    values = {}
    issues = []

    if not text:
        return values, issues

    for segment in text.split(";"):
        segment = segment.strip()
        if not segment:
            continue

        if ":" in segment:
            key, _, value = segment.partition(":")
            key = key.strip().upper()
            value = value.strip()
        else:
            key = segment.strip().upper()
            value = ""
            issues.append(
                Issue(
                    Severity.OK,
                    "OPTIONAL_DATA",
                    "'%s' has no value, treated as a flag" % key,
                )
            )

        if not key:
            issues.append(
                Issue(
                    Severity.SUSPECT,
                    "OPTIONAL_DATA",
                    "segment '%s' has an empty key, skipped" % segment,
                )
            )
            continue

        if key in values:
            issues.append(
                Issue(
                    Severity.SUSPECT,
                    "OPTIONAL_DATA",
                    "duplicate key '%s', keeping the last value" % key,
                )
            )

        values[key] = value

    return values, issues


def _to_float(text, name, critical, issues):
    """Parse a float. Returns None and records an issue on failure."""
    text = text.strip()
    severity = Severity.REJECT if critical else Severity.SUSPECT

    if text == "":
        issues.append(Issue(severity, name, "field is empty"))
        return None
    try:
        return float(text)
    except ValueError:
        issues.append(Issue(severity, name, "'%s' is not a number" % text))
        return None


def _to_int(text, name, critical, issues):
    """Parse an int. Accepts '12' and '12.0'. None and an issue on failure."""
    value = _to_float(text, name, critical, issues)
    if value is None:
        return None
    if value != int(value):
        issues.append(
            Issue(
                Severity.SUSPECT,
                name,
                "'%s' is not a whole number, truncated" % text.strip(),
            )
        )
    return int(value)


def _check_range(value, name, issues):
    """Record a SUSPECT issue if a value sits outside its expected range."""
    if value is None or name not in EXPECTED_RANGES:
        return
    low, high = EXPECTED_RANGES[name]
    if value < low or value > high:
        issues.append(
            Issue(
                Severity.SUSPECT,
                name,
                "%s is outside the expected range %s to %s" % (value, low, high),
            )
        )


def _verify_crc(line, values, issues, require_crc=False):
    """Check the optional CRC segment.

    Returns True only when a CRC was present and matched. The CRC covers every
    character of the line before the ';CRC:' marker, and must be the final
    segment of OPTIONAL_DATA.

    An absent CRC is normally just unverified rather than wrong, because
    Annexure-2 does not mandate one. Set require_crc once the flight software is
    known to always send one: from that point a missing CRC is itself evidence
    of corruption, since damage to the CRC segment would otherwise let a
    corrupted row through looking clean.
    """
    if CRC_KEY not in values:
        if require_crc:
            issues.append(
                Issue(
                    Severity.SUSPECT,
                    "CRC",
                    "no CRC present but one was expected, row may be truncated",
                )
            )
        else:
            issues.append(
                Issue(Severity.OK, "CRC", "no CRC present, packet integrity unverified")
            )
        return False

    marker_at = line.rfind(CRC_MARKER)
    if marker_at < 0:
        issues.append(
            Issue(
                Severity.SUSPECT,
                "CRC",
                "CRC key found but not in ';CRC:' form, cannot verify",
            )
        )
        return False

    trailing = line[marker_at + len(CRC_MARKER) :]
    if ";" in trailing:
        issues.append(
            Issue(
                Severity.SUSPECT,
                "CRC",
                "CRC is not the final segment, cannot verify",
            )
        )
        return False

    try:
        stated = int(trailing.strip(), 16)
    except ValueError:
        issues.append(
            Issue(
                Severity.SUSPECT,
                "CRC",
                "CRC value '%s' is not hexadecimal" % trailing.strip(),
            )
        )
        return False

    actual = crc16_ccitt(line[:marker_at].encode("utf-8", errors="replace"))
    if actual != stated:
        issues.append(
            Issue(
                Severity.REJECT,
                "CRC",
                "CRC mismatch, packet says %04X but the row computes to %04X"
                % (stated, actual),
            )
        )
        return False

    return True


def _worst(issues):
    """Overall severity of a row is the worst single issue on it."""
    worst = Severity.OK
    for issue in issues:
        if issue.severity > worst:
            worst = issue.severity
    return worst


def _rejected(raw, issues):
    return DecodeResult(raw=raw, severity=Severity.REJECT, packet=None, issues=issues)


def decode(line, expected_team_id=None, require_crc=False):
    """Decode one Annexure-2 CSV row.

    Never raises. Always returns a DecodeResult. When severity is REJECT the
    packet is None, so rejected data cannot reach the display by accident.

    expected_team_id flags rows carrying somebody else's team id.
    require_crc treats a missing CRC as SUSPECT rather than merely unverified.
    """
    issues = []
    raw = line if isinstance(line, str) else repr(line)

    if not isinstance(line, str):
        issues.append(
            Issue(Severity.REJECT, "-", "expected a text row, got %s" % type(line).__name__)
        )
        return _rejected(raw, issues)

    text = line.strip().lstrip("﻿")
    if not text:
        issues.append(Issue(Severity.REJECT, "-", "row is empty"))
        return _rejected(raw, issues)

    fields = text.split(",")

    if len(fields) < FIELD_COUNT:
        issues.append(
            Issue(
                Severity.REJECT,
                "-",
                "row has %d fields, Annexure-2 requires %d" % (len(fields), FIELD_COUNT),
            )
        )
        return _rejected(raw, issues)

    if len(fields) > FIELD_COUNT:
        # A comma inside OPTIONAL_DATA is the plausible cause. Rejoin the tail
        # rather than throwing away an otherwise good packet.
        head = fields[: FIELD_COUNT - 1]
        tail = ",".join(fields[FIELD_COUNT - 1 :])
        fields = head + [tail]
        issues.append(
            Issue(
                Severity.SUSPECT,
                "OPTIONAL_DATA",
                "row had more than %d fields, extra commas folded into OPTIONAL_DATA"
                % FIELD_COUNT,
            )
        )

    values = dict(zip(FIELD_NAMES, fields))

    # Critical fields. Any failure here rejects the row.
    team_id = values["TEAM_ID"].strip()
    if not team_id:
        issues.append(Issue(Severity.REJECT, "TEAM_ID", "field is empty"))
    elif expected_team_id is not None and team_id != expected_team_id:
        issues.append(
            Issue(
                Severity.SUSPECT,
                "TEAM_ID",
                "expected '%s' but the row says '%s'" % (expected_team_id, team_id),
            )
        )

    timestamp = _to_float(values["TIMESTAMP"], "TIMESTAMP", True, issues)
    if timestamp is not None and timestamp < 0:
        issues.append(
            Issue(Severity.SUSPECT, "TIMESTAMP", "%s is negative" % timestamp)
        )

    packet_count = _to_int(values["PACKET_COUNT"], "PACKET_COUNT", True, issues)
    if packet_count is not None and packet_count < 0:
        issues.append(
            Issue(Severity.REJECT, "PACKET_COUNT", "%d is negative" % packet_count)
        )

    fsw_state = _to_int(values["FSW_STATE"], "FSW_STATE", True, issues)
    if fsw_state is not None and not (MIN_STATE <= fsw_state <= MAX_STATE):
        issues.append(
            Issue(
                Severity.REJECT,
                "FSW_STATE",
                "%d is not one of the 8 defined states %d to %d"
                % (fsw_state, MIN_STATE, MAX_STATE),
            )
        )

    # Non critical fields. These degrade to None and only mark the row SUSPECT.
    numbers = {}
    for name in [
        "ALTITUDE",
        "PRESSURE",
        "TEMPERATURE",
        "VOLTAGE",
        "GNSS_LAT",
        "GNSS_LON",
        "GNSS_ALT",
        "ACCEL_X",
        "ACCEL_Y",
        "ACCEL_Z",
        "GYRO_SPIN_RATE",
    ]:
        numbers[name] = _to_float(values[name], name, False, issues)
        _check_range(numbers[name], name, issues)

    numbers["GNSS_SATS"] = _to_int(values["GNSS_SATS"], "GNSS_SATS", False, issues)
    _check_range(numbers["GNSS_SATS"], "GNSS_SATS", issues)

    gnss_time = values["GNSS_TIME"].strip()
    if gnss_time and not GNSS_TIME_PATTERN.match(gnss_time):
        issues.append(
            Issue(
                Severity.SUSPECT,
                "GNSS_TIME",
                "'%s' is not in hh:mm:ss form, kept as text" % gnss_time,
            )
        )

    optional_raw = values["OPTIONAL_DATA"].strip()
    optional, optional_issues = parse_optional_data(optional_raw)
    issues.extend(optional_issues)

    crc_verified = _verify_crc(text, optional, issues, require_crc)

    attitude = {}
    for name in ["PITCH", "ROLL", "YAW"]:
        if name not in optional:
            attitude[name] = None
            continue
        try:
            attitude[name] = float(optional[name])
        except ValueError:
            attitude[name] = None
            issues.append(
                Issue(
                    Severity.SUSPECT,
                    "OPTIONAL_DATA",
                    "%s value '%s' is not a number" % (name, optional[name]),
                )
            )

    severity = _worst(issues)
    if severity == Severity.REJECT:
        return _rejected(raw, issues)

    packet = TelemetryPacket(
        team_id=team_id,
        timestamp=timestamp,
        packet_count=packet_count,
        fsw_state=fsw_state,
        altitude=numbers["ALTITUDE"],
        pressure=numbers["PRESSURE"],
        temperature=numbers["TEMPERATURE"],
        voltage=numbers["VOLTAGE"],
        gnss_time=gnss_time,
        gnss_lat=numbers["GNSS_LAT"],
        gnss_lon=numbers["GNSS_LON"],
        gnss_alt=numbers["GNSS_ALT"],
        gnss_sats=numbers["GNSS_SATS"],
        accel_x=numbers["ACCEL_X"],
        accel_y=numbers["ACCEL_Y"],
        accel_z=numbers["ACCEL_Z"],
        gyro_spin_rate=numbers["GYRO_SPIN_RATE"],
        pitch=attitude["PITCH"],
        roll=attitude["ROLL"],
        yaw=attitude["YAW"],
        optional=optional,
        optional_raw=optional_raw,
    )

    return DecodeResult(
        raw=raw,
        severity=severity,
        packet=packet,
        issues=issues,
        crc_verified=crc_verified,
    )


def _fmt(value, spec):
    """Format a number, or an empty field when the value is missing."""
    if value is None:
        return ""
    return format(value, spec)


def build_optional_data(packet):
    """Rebuild the OPTIONAL_DATA string from a packet.

    Attitude comes first at the 0.1 degree resolution the specification asks
    for, then every other key in the order it was received. CRC is not included
    here, encode() appends it last.
    """
    parts = []

    for name, value in [
        ("PITCH", packet.pitch),
        ("ROLL", packet.roll),
        ("YAW", packet.yaw),
    ]:
        if value is not None:
            parts.append("%s:%.1f" % (name, value))

    for key, value in packet.optional.items():
        if key in ("PITCH", "ROLL", "YAW", CRC_KEY):
            continue
        if value == "":
            parts.append(key)
        else:
            parts.append("%s:%s" % (key, value))

    return ";".join(parts)


def encode(packet, with_crc=False):
    """Build one Annexure-2 CSV row from a packet.

    Round trips through decode(). Missing optional values are written as empty
    fields, which decode() reads back as None.
    """
    fields = [
        packet.team_id,
        _fmt(packet.timestamp, ".1f"),
        str(packet.packet_count),
        _fmt(packet.altitude, ".2f"),
        _fmt(packet.pressure, ".0f"),
        _fmt(packet.temperature, ".2f"),
        _fmt(packet.voltage, ".2f"),
        packet.gnss_time,
        _fmt(packet.gnss_lat, ".6f"),
        _fmt(packet.gnss_lon, ".6f"),
        _fmt(packet.gnss_alt, ".2f"),
        "" if packet.gnss_sats is None else str(packet.gnss_sats),
        _fmt(packet.accel_x, ".3f"),
        _fmt(packet.accel_y, ".3f"),
        _fmt(packet.accel_z, ".3f"),
        _fmt(packet.gyro_spin_rate, ".2f"),
        str(packet.fsw_state),
        build_optional_data(packet),
    ]

    line = ",".join(fields)

    if with_crc:
        line = line + CRC_MARKER + "%04X" % crc16_ccitt(line.encode("utf-8"))

    return line


CSV_HEADER = ",".join(FIELD_NAMES)
