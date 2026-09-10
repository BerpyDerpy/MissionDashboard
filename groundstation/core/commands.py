"""
Telecommands, and honest tracking of whether they actually worked.

Every command is an explicit, confirmable action. Nothing is fire and forget,
and nothing shows a green tick because a button was pressed.

The command set is a table rather than code, because these strings are a
contract between this dashboard and the flight software and both ends have to
agree exactly. Adding or renaming one is a line of data.

Confirmation is the delicate part. Annexure-2 does not define an acknowledgement
message, so there are three possible outcomes and the display must not blur
them:

  EXPLICIT   the flight computer sent back ACK:<NAME> in OPTIONAL_DATA. This is
             the only kind of confirmation that actually proves anything.

  INFERRED   telemetry changed in the way the command should have caused. Good
             evidence, not proof, and labelled as such.

  NONE       nothing can be concluded. CMD,ROCKET_TELEM,OFF is the honest
             example: success looks like packets stopping, and so does a dead
             radio. These commands are marked UNCONFIRMABLE rather than being
             allowed to time out and look like a failure, or worse, being
             assumed to have worked.

The fix for that last category is an explicit ack from the flight software. It
is worth asking the avionics team for one.
"""

import time
from dataclasses import dataclass
from typing import Callable, Optional

PENDING = "PENDING"
ACKED = "ACKED"
TIMEOUT = "TIMEOUT"
FAILED = "FAILED"
UNCONFIRMABLE = "UNCONFIRMABLE"

EXPLICIT = "EXPLICIT"
INFERRED = "INFERRED"

DEFAULT_TIMEOUT_S = 3.0
ACK_KEY_PREFIX = "ACK"


@dataclass
class CommandSpec:
    """One command the operator can issue."""

    key: str
    text: str
    label: str
    link_id: str = "LINK1"
    category: str = "telemetry"
    confirm: bool = True
    danger: bool = False
    description: str = ""
    # Given the ground station, decides whether telemetry now shows the command
    # took effect. None means no inference is possible.
    infer: Optional[Callable] = None
    timeout_s: float = DEFAULT_TIMEOUT_S
    # True when success and a dead link look identical from the ground.
    unconfirmable: bool = False
    # A word the caller must send back to prove the action was intended. The
    # check happens on the server, not in the page, so a stray POST cannot fire
    # anything no matter what the browser does.
    confirm_phrase: str = ""
    # Refused unless the GCU has been armed and the arm has not expired.
    requires_armed: bool = False
    # These strings are a contract with the flight software. Anything marked
    # provisional is a proposal that both ends still have to agree on.
    provisional: bool = False


@dataclass
class CommandRecord:
    spec: CommandSpec
    sent_at: float
    status: str = PENDING
    confirmation: Optional[str] = None
    settled_at: Optional[float] = None
    detail: str = ""

    @property
    def label(self):
        return self.spec.label

    def age(self, now):
        return max(0.0, now - self.sent_at)

    def __str__(self):
        text = "%s %s" % (self.spec.label, self.status)
        if self.confirmation:
            text += " (%s)" % self.confirmation
        return text


def _telemetry_flowing(station, record):
    latest = station.history.latest_received_at
    return latest is not None and latest > record.sent_at


def _altitude_near_zero(station, record):
    packet = station.history.latest
    if packet is None or packet.altitude is None:
        return False
    if station.history.latest_received_at <= record.sent_at:
        return False
    return abs(packet.altitude) < 3.0


def _can7u_present(station, record):
    packet = station.history.latest
    if packet is None:
        return False
    return packet.optional.get("CAN7U") == "ON"


def build_command_table():
    """Every command the operator can issue.

    The first seven are quoted verbatim from the flight software overview and
    are settled. Everything marked provisional is a proposed wire format that
    the avionics team still has to agree to, because both ends must match
    exactly. They follow the same CMD,NAME,ARG shape as the settled ones rather
    than inventing a second convention.
    """
    return {
        spec.key: spec
        for spec in [
            # ------------------------------------------------ settled, in spec
            CommandSpec(
                key="START_TELEM",
                text="CMD,START_TELEM\r\n",
                label="Start telemetry",
                description=(
                    "Begins downlink and onboard SD logging, and opens the "
                    "ground CSV. Issued after jury clearance."
                ),
                infer=_telemetry_flowing,
            ),
            CommandSpec(
                key="ZERO_BARO",
                text="CMD,ZERO_BARO\r\n",
                label="Zero barometer",
                category="calibration",
                description="Sets the current altitude as the zero reference.",
                infer=_altitude_near_zero,
            ),
            CommandSpec(
                key="ZERO_ACCEL",
                text="CMD,ZERO_ACCEL\r\n",
                label="Zero accelerometer",
                category="calibration",
                description="Calibrates accelerometer offsets on the pad.",
            ),
            CommandSpec(
                key="ROCKET_TELEM_ON",
                text="CMD,ROCKET_TELEM,ON\r\n",
                label="Rocket telemetry ON",
                infer=_telemetry_flowing,
            ),
            CommandSpec(
                key="ROCKET_TELEM_OFF",
                text="CMD,ROCKET_TELEM,OFF\r\n",
                label="Rocket telemetry OFF",
                danger=True,
                description=(
                    "Cannot be confirmed from the ground: a successful stop and "
                    "a failed link look the same."
                ),
                unconfirmable=True,
            ),
            CommandSpec(
                key="CAN7U_TELEM_ON",
                text="CMD,CAN7U_TELEM,ON\r\n",
                label="CAN-7USAT telemetry ON",
                link_id="LINK2",
                infer=_can7u_present,
            ),
            CommandSpec(
                key="CAN7U_TELEM_OFF",
                text="CMD,CAN7U_TELEM,OFF\r\n",
                label="CAN-7USAT telemetry OFF",
                link_id="LINK2",
                danger=True,
                unconfirmable=True,
            ),
            # ------------------------------- per radio control, rules mandated
            # The competition requires each link to be silenced independently so
            # mission control can stop one that is interfering with another
            # team. ROCKET_TELEM cannot express this: it is per payload, not per
            # radio, and cannot say "silence the LoRa but keep the XBee".
            CommandSpec(
                key="LORA_TELEM_ON",
                text="CMD,LORA_TELEM,ON\r\n",
                label="868 LoRa ON",
                category="radio",
                provisional=True,
            ),
            CommandSpec(
                key="LORA_TELEM_OFF",
                text="CMD,LORA_TELEM,OFF\r\n",
                label="868 LoRa OFF",
                category="radio",
                danger=True,
                unconfirmable=True,
                provisional=True,
            ),
            CommandSpec(
                key="XBEE_TELEM_ON",
                text="CMD,XBEE_TELEM,ON\r\n",
                label="2.4 XBee ON",
                category="radio",
                provisional=True,
            ),
            CommandSpec(
                key="XBEE_TELEM_OFF",
                text="CMD,XBEE_TELEM,OFF\r\n",
                label="2.4 XBee OFF",
                category="radio",
                danger=True,
                unconfirmable=True,
                provisional=True,
            ),
            # ------------------------------------------------ channel changes
            # Main by default. Moving to backup is only ever done on mission
            # control's call, so it is a deliberate confirmed action and never
            # something the software decides on its own.
            CommandSpec(
                key="LORA_CH_MAIN",
                text="CMD,LORA_CH,MAIN\r\n",
                label="LoRa to MAIN",
                category="radio",
                provisional=True,
            ),
            CommandSpec(
                key="LORA_CH_BACKUP",
                text="CMD,LORA_CH,BACKUP\r\n",
                label="LoRa to BACKUP",
                category="radio",
                danger=True,
                confirm_phrase="BACKUP",
                unconfirmable=True,
                provisional=True,
                description=(
                    "Both ends must move together. The ground radio has to be "
                    "retuned by hand as well."
                ),
            ),
            CommandSpec(
                key="XBEE_CH_MAIN",
                text="CMD,XBEE_CH,MAIN\r\n",
                label="XBee to MAIN",
                category="radio",
                provisional=True,
            ),
            CommandSpec(
                key="XBEE_CH_BACKUP",
                text="CMD,XBEE_CH,BACKUP\r\n",
                label="XBee to BACKUP",
                category="radio",
                danger=True,
                confirm_phrase="BACKUP",
                unconfirmable=True,
                provisional=True,
            ),
            # -------------------------------------------- simulation, Section F
            CommandSpec(
                key="SIM_ENABLE",
                text="CMD,SIM,ENABLE\r\n",
                label="SIM enable",
                category="simulation",
                description="Arms simulation mode. Does not start it.",
                provisional=True,
            ),
            CommandSpec(
                key="SIM_ACTIVATE",
                text="CMD,SIM,ACTIVATE\r\n",
                label="SIM activate",
                category="simulation",
                danger=True,
                confirm_phrase="SIM",
                description=(
                    "The flight computer stops trusting its pressure sensor and "
                    "uses values fed from the ground."
                ),
                provisional=True,
            ),
            CommandSpec(
                key="SIM_DISABLE",
                text="CMD,SIM,DISABLE\r\n",
                label="SIM disable",
                category="simulation",
                description="Returns the flight computer to its real sensor.",
                provisional=True,
            ),
            # ------------------------------------------------- launch, link 3
            CommandSpec(
                key="GCU_ARM",
                text="CMD,GCU,ARM\r\n",
                label="ARM launch control",
                link_id="LINK3",
                category="launch",
                danger=True,
                confirm_phrase="ARM",
                description="Arms the ignition circuit. Expires by itself.",
                unconfirmable=True,
                provisional=True,
            ),
            CommandSpec(
                key="GCU_DISARM",
                text="CMD,GCU,DISARM\r\n",
                label="DISARM",
                link_id="LINK3",
                category="launch",
                unconfirmable=True,
                provisional=True,
            ),
            CommandSpec(
                key="GCU_FIRE",
                text="CMD,GCU,FIRE\r\n",
                label="FIRE",
                link_id="LINK3",
                category="launch",
                danger=True,
                confirm_phrase="FIRE",
                requires_armed=True,
                description="Ignition. Refused unless armed within the last two minutes.",
                unconfirmable=True,
                provisional=True,
            ),
        ]
    }


def simp_command(pressure):
    """One pressure value for a flight computer in simulation mode."""
    return "CMD,SIMP,%.2f\r\n" % pressure


class CommandTracker:
    """Sends commands and follows what happened to them."""

    def __init__(self, station, table=None, timeout_s=None):
        self.station = station
        self.table = table if table is not None else build_command_table()
        if timeout_s is not None:
            for spec in self.table.values():
                spec.timeout_s = timeout_s
        self.history = []
        self.pending = []

    def spec(self, key):
        if key not in self.table:
            raise KeyError("unknown command '%s'" % key)
        return self.table[key]

    def send(self, key, source, now=None):
        """Transmit a command. Returns the record, whatever the outcome.

        A source that cannot transmit produces a FAILED record rather than a
        silent no-op, so a command that never left the ground is visible.
        """
        now = time.time() if now is None else now
        spec = self.spec(key)
        record = CommandRecord(spec=spec, sent_at=now)
        self.history.append(record)

        if source is None or not source.can_transmit:
            record.status = FAILED
            record.settled_at = now
            record.detail = "no transmitting path available for %s" % spec.link_id
            return record

        try:
            sent = source.send_command(spec.text)
        except Exception as error:
            record.status = FAILED
            record.settled_at = now
            record.detail = "send failed: %s" % error
            return record

        if not sent:
            record.status = FAILED
            record.settled_at = now
            record.detail = "the path refused the command"
            return record

        if spec.unconfirmable:
            record.status = UNCONFIRMABLE
            record.settled_at = now
            record.detail = "sent, but success cannot be verified from the ground"
            return record

        self.pending.append(record)
        return record

    def observe_ack(self, packet, now):
        """Look for an explicit ACK:<NAME> key in a packet's OPTIONAL_DATA."""
        if not packet.optional:
            return
        acked = packet.optional.get(ACK_KEY_PREFIX)
        if not acked:
            return
        name = acked.strip().upper()
        for record in list(self.pending):
            if record.spec.key == name or record.spec.text.strip().endswith(name):
                record.status = ACKED
                record.confirmation = EXPLICIT
                record.settled_at = now
                self.pending.remove(record)

    def tick(self, now):
        """Advance pending commands to acked or timed out."""
        for record in list(self.pending):
            if record.spec.infer is not None:
                try:
                    confirmed = record.spec.infer(self.station, record)
                except Exception:
                    confirmed = False
                if confirmed:
                    record.status = ACKED
                    record.confirmation = INFERRED
                    record.settled_at = now
                    record.detail = "telemetry changed as expected"
                    self.pending.remove(record)
                    continue

            if record.age(now) > record.spec.timeout_s:
                record.status = TIMEOUT
                record.settled_at = now
                if record.spec.infer is None:
                    record.detail = "no acknowledgement defined for this command"
                else:
                    record.detail = "telemetry did not change within %.1f s" % (
                        record.spec.timeout_s
                    )
                self.pending.remove(record)

    def snapshot(self, limit=12):
        return [
            {
                "key": r.spec.key,
                "label": r.spec.label,
                "status": r.status,
                "confirmation": r.confirmation,
                "sent_at": r.sent_at,
                "detail": r.detail,
            }
            for r in self.history[-limit:]
        ]
