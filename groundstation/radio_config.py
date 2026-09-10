"""
Team 055 radio assignment.

These are the values as PRINTED on the official IN-SPACe assignment row. They
are authoritative and must not be recomputed.

The rules document describes the sync word as 0x80 + Team ID and the PAN ID as
0x1000 + Team ID. For team 055 that arithmetic gives 0xB7 and 0x1037, which is
not what the row says. The row says 0xB0 and 0x1030, and those two values agree
with each other, so the row is right and the formula wording is loose.

Anyone who configures a radio by working the sync word out from the formula will
program 0xB7, and that radio will hear nothing at all while appearing perfectly
healthy. Use the constants below.

One further trap for whoever writes the flight software: on an SX126x the 8 bit
sync word 0xB0 goes into the 16 bit register as 0xB404, following Semtech's
0xXY to 0xX4Y4 mapping. Writing 0x00B0 produces the same silent failure.
"""

TEAM_ID = "055"

MAIN = "MAIN"
BACKUP = "BACKUP"

# The competition defines PRESSURE as pascals at a resolution of 1 Pa. Not hPa,
# not kPa. Sea level is about 101325.
PRESSURE_UNIT = "Pa"

# The ground station CSV must carry a header row naming every field. This is an
# explicit competition requirement, not a convention.
GROUND_LOG_HEADER_REQUIRED = True

# 868 MHz LoRa, link 1 path A.
LORA = {
    "path_id": "LORA",
    "description": "868 MHz LoRa",
    "channels": {MAIN: "866.50 MHz", BACKUP: "865.25 MHz"},
    "spreading_factor": "SF9",
    "bandwidth": "125 kHz",
    "coding_rate": "4/5",
    "sync_word": 0xB0,
    "sync_word_sx126x": 0xB404,
}

# 2.4 GHz XBee in 802.15.4 mode, link 1 path B.
XBEE = {
    "path_id": "XBEE",
    "description": "2.4 GHz XBee",
    "channels": {MAIN: "Ch 19 (2445 MHz)", BACKUP: "Ch 12 (2410 MHz)"},
    "pan_id": 0x1030,
}

# ---------------------------------------------------------------------------
# PLACEHOLDERS. Edit these two blocks when the answers are known. Nothing else
# in the codebase needs to change: every consumer reads from here.
# ---------------------------------------------------------------------------

# Link 2, CAN-7USAT secondary telemetry.
#
# UNRESOLVED. The competition assigns team 055 exactly four channels, all of
# them consumed by link 1 (868 main and backup, XBee main and backup). There is
# no fifth channel for a separate CAN-7USAT link, so one of these is true and
# the team has to find out which:
#
#   a) CAN-7USAT shares the 868 channel and is separated only by a different
#      E22 ADDRESS and NETWORK ID. Set frequency to the link 1 value and give
#      it its own address below.
#   b) CAN-7USAT rides the XBee link on the same PAN ID with a different
#      source address.
#   c) CAN-7USAT is registered as its own team and has its own assignment row.
#      In that case fill this in from that row and treat it as fully separate.
#
# Until then the dashboard shows link 2 as NO DATA, which is honest.
CAN7USAT = {
    "path_id": "CAN7U",
    "description": "CAN-7USAT secondary telemetry",
    "frequency": None,          # e.g. "866.50 MHz"
    "channels": {MAIN: None, BACKUP: None},
    "address": None,            # E22 ADDRESS, if sharing a channel with link 1
    "network_id": None,         # E22 NETWORK ID
    "serial_port": None,        # e.g. "/dev/tty.usbserial-A9007UX1"
    "baud": 9600,
    "resolved": False,
}

# Link 3, Ground Control Unit.
#
# UNRESOLVED. overview.txt says only that link 3 is "entirely independent of the
# E22-900T22S telemetry channels" and never names a part. The XBees were ruled
# out, since they are the redundant link 1 path. Fill this in once the GCU radio
# is chosen. The serial reader is transport agnostic, so any module that
# presents a UART will work without code changes.
GCU = {
    "path_id": "GCU",
    "description": "Ground Control Unit link",
    "radio": None,              # e.g. "RFD900x", "E32-433T30D"
    "frequency": None,          # must avoid 433 MHz (ignition), 446 MHz (voice)
    "serial_port": None,        # e.g. "/dev/tty.usbserial-B0011TY2"
    "baud": 57600,
    "resolved": False,
}

RADIOS = {"LORA": LORA, "XBEE": XBEE, "CAN7U": CAN7USAT, "GCU": GCU}


def unresolved():
    """Which radios still need their configuration filled in.

    Surfaced on the dashboard so a placeholder can never quietly be mistaken for
    a real setting on launch day.
    """
    return [
        name
        for name, radio in RADIOS.items()
        if radio.get("resolved") is False
    ]

# Competition rule: transmission must stop 90 minutes after launch detection so
# it cannot interfere with the teams that fly after us.
SHUTOFF_AFTER_LAUNCH_S = 90 * 60

TX_POWER_PAD_DBM = 10
TX_POWER_FLIGHT_DBM = 14


def describe(path_id, channel):
    """One line describing where a radio is currently sitting."""
    radio = RADIOS.get(path_id)
    if radio is None:
        return path_id
    return "%s %s" % (radio["description"], radio["channels"].get(channel, channel))
