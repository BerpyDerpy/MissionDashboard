"""
The ground station. Everything wired together behind one poll().

This is the object the UI will read from in the next chunk. It owns the sources,
the link monitor, the aggregators, the state mirror, the history, the log and
the command tracker, and it exposes a single snapshot() that describes the whole
world at a given instant.

poll() is deliberately defensive. A source that throws is recorded as a fault
and the other sources are still serviced, because one misbehaving radio driver
must not be able to take the display down with it.
"""

import time

from ..radio_config import BACKUP, MAIN, SHUTOFF_AFTER_LAUNCH_S
from .aggregator import DUPLICATE, REJECTED, LinkAggregator
from .commands import FAILED, CommandRecord, CommandTracker, simp_command
from .history import History
from .link_monitor import LinkMonitor
from .logger import GroundLogger
from .mission_state import MissionState
from .simulation import SimulationMode

ASCENT_STATE = 3

LINK1 = "LINK1"
LINK2 = "LINK2"
LINK3 = "LINK3"

LINK_NAMES = {
    LINK1: "Link 1 Rocket telemetry",
    LINK2: "Link 2 CAN-7USAT",
    LINK3: "Link 3 GCU",
}


class GroundStation:
    def __init__(
        self,
        config=None,
        team_id=None,
        log_directory=None,
        require_crc=None,
        stale_after=None,
        history_capacity=None,
        transmit_inhibited=None,
    ):
        """Settings come from a Config, and any of them can still be overridden.

        None means "not specified", so passing require_crc=False explicitly is
        different from leaving it out.
        """
        from ..config import Config

        config = config if config is not None else Config()
        self.config = config

        def pick(given, name):
            return getattr(config, name) if given is None else given

        self.team_id = pick(team_id, "team_id")
        self.stale_after = pick(stale_after, "stale_after_s")
        self.lost_after = config.lost_after_s
        log_directory = pick(log_directory, "log_directory")
        require_crc = pick(require_crc, "require_crc")
        transmit_inhibited = pick(transmit_inhibited, "transmit_inhibited")
        history_capacity = pick(history_capacity, "history_capacity")

        # Transmitting outside our assigned slot is a disqualifying offence, so
        # the uplink starts inhibited and has to be deliberately armed. Default
        # safe, not default convenient.
        self.transmit_inhibited = transmit_inhibited

        self.simulation = SimulationMode(config.sim_pressure_rate_hz)
        # Every radio starts on its MAIN channel, per the competition rules.
        self.channels = {"LORA": MAIN, "XBEE": MAIN}
        self.gcu_armed_at = None
        self.launch_detected_at = None
        self.arm_expiry_s = config.arm_expiry_s

        self.monitor = LinkMonitor()
        for link_id, name in LINK_NAMES.items():
            self.monitor.add_link(link_id, name)

        self.aggregators = {
            link_id: LinkAggregator(
                link_id,
                expected_team_id=self.team_id,
                require_crc=require_crc,
                dedup_window=config.dedup_window,
            )
            for link_id in LINK_NAMES
        }

        self.history = History(history_capacity)
        self.mission = MissionState()
        self.logger = GroundLogger(log_directory, self.team_id)
        self.commands = CommandTracker(self, timeout_s=config.command_timeout_s)

        self.sources = {}
        self._source_links = {}
        self.source_faults = []
        self.started_at = None

    # ----------------------------------------------------------------- wiring

    def add_source(self, source, link_id=LINK1, description=""):
        """Register one physical path against one logical link."""
        if link_id not in self.monitor.links:
            raise KeyError("no such link: %s" % link_id)
        self.sources[source.path_id] = source
        self._source_links[source.path_id] = link_id
        self.monitor.add_path(
            link_id,
            source.path_id,
            description or source.description,
            stale_after=self.stale_after,
            lost_after=self.lost_after,
        )
        return source

    def apply_settings(self, config):
        """Take the live tunable values from a Config without rebuilding.

        Identity, logging, history size and the sources are deliberately not
        touched. Changing any of those means a new station, because a running
        logger renamed halfway through a flight is two half logs, not one.
        """
        self.config = config
        self.stale_after = config.stale_after_s
        self.lost_after = config.lost_after_s
        for link in self.monitor.links.values():
            for path in link.paths:
                path.stale_after = config.stale_after_s
                path.lost_after = config.lost_after_s
        for aggregator in self.aggregators.values():
            aggregator.require_crc = config.require_crc
            aggregator.dedup_window = config.dedup_window
        for spec in self.commands.table.values():
            spec.timeout_s = config.command_timeout_s
        self.arm_expiry_s = config.arm_expiry_s
        self.simulation.set_rate(config.sim_pressure_rate_hz)

    def start(self, now=None):
        now = time.time() if now is None else now
        self.started_at = now
        for source in self.sources.values():
            source.start(now=now)

    def stop(self):
        for source in self.sources.values():
            source.stop()
        self.logger.close()

    # ------------------------------------------------------------------- loop

    def poll(self, now=None):
        """Service every source once. Returns the results that were accepted."""
        now = time.time() if now is None else now
        accepted = []

        for path_id, source in self.sources.items():
            try:
                frames = source.poll(now=now)
            except Exception as error:
                # A broken driver loses its own data, not the whole display.
                self.source_faults.append((now, path_id, str(error)))
                continue

            for frame in frames:
                result = self._handle(frame, path_id, now)
                if result is not None:
                    accepted.append(result)

        self.send_simulated_pressure(now)
        self.commands.tick(now)
        return accepted

    def _handle(self, frame, path_id, now):
        link_id = self._source_links[path_id]
        health = self.monitor.path(path_id)
        health.record_frame(frame.received_at)

        result = self.aggregators[link_id].ingest(frame)

        if result.outcome == REJECTED:
            health.record_result(usable=False)
            self.logger.log_rejected(
                frame.line, result.decoded.reasons(), path_id, frame.received_at
            )
            return None

        health.record_result(
            usable=True,
            suspect=result.suspect,
            duplicate=result.outcome == DUPLICATE,
            at=frame.received_at,
        )

        if result.outcome == DUPLICATE:
            return None

        packet = result.packet

        if result.restart:
            self.logger.log_event(
                "FSW_RESTART",
                "packet count went backwards, flight computer likely reset",
                frame.received_at,
            )

        if result.gap is not None:
            self.logger.log_gap(result.gap[0], result.gap[1], frame.received_at)

        # Only link 1 carries the rocket. Link 2 is the CAN-7USAT payload and
        # link 3 is the ground control unit, and neither of them owns the
        # rocket's FSW_STATE. Letting their packets drive the state mirror makes
        # the displayed state flip between two different vehicles, and worse,
        # lets traffic on another link keep the rocket's state looking freshly
        # confirmed long after link 1 has died.
        if link_id == LINK1:
            transition = self.mission.observe(packet, frame.received_at)
            if transition is not None:
                self.logger.log_event(
                    "STATE_REGRESSION" if transition.regression else "STATE",
                    str(transition),
                    frame.received_at,
                )
                # The 90 minute transmission deadline runs from launch, so it
                # starts the moment the vehicle is first seen in ASCENT.
                if (
                    transition.to_code == ASCENT_STATE
                    and self.launch_detected_at is None
                ):
                    self.launch_detected_at = frame.received_at
                    self.logger.log_event(
                        "LAUNCH",
                        "launch detected, transmitters must be silent within %d minutes"
                        % (SHUTOFF_AFTER_LAUNCH_S // 60),
                        frame.received_at,
                    )

            self.history.append(packet, frame.received_at)
            self.logger.log_packet(
                frame.line, packet, path_id, result.severity, frame.received_at
            )

        self.commands.observe_ack(packet, frame.received_at)
        return result

    # --------------------------------------------------------------- commands

    # ---------------------------------------------------------- transmit gate

    def enable_transmit(self, now=None):
        """Arm the uplink. Done when our slot is called, not before."""
        self.transmit_inhibited = False
        self.logger.log_event("TX_ARMED", "uplink armed by operator", now)
        return True

    def inhibit_transmit(self, now=None):
        self.transmit_inhibited = True
        self.gcu_armed_at = None
        self.logger.log_event("TX_INHIBITED", "uplink inhibited by operator", now)
        return True

    def gcu_armed(self, now):
        """True only while a recent arm is still valid."""
        if self.gcu_armed_at is None:
            return False
        return (now - self.gcu_armed_at) <= self.arm_expiry_s

    def arm_remaining(self, now):
        if not self.gcu_armed(now):
            return None
        return self.arm_expiry_s - (now - self.gcu_armed_at)

    # --------------------------------------------------------------- commands

    def _refuse(self, spec, now, reason):
        record = CommandRecord(spec=spec, sent_at=now, status=FAILED, settled_at=now)
        record.detail = reason
        self.commands.history.append(record)
        self.logger.log_command(spec.text, "REFUSED " + reason, now)
        return record

    def send(self, key, confirm=None, now=None):
        """Issue a command, after every interlock has been satisfied.

        The interlocks live here rather than in the page, because a stray or
        replayed HTTP request must not be able to fire anything regardless of
        what the browser does or does not do.
        """
        now = time.time() if now is None else now
        spec = self.commands.spec(key)

        if self.transmit_inhibited:
            return self._refuse(spec, now, "uplink is inhibited, arm it first")

        if spec.confirm_phrase and confirm != spec.confirm_phrase:
            return self._refuse(
                spec, now, "confirmation '%s' required" % spec.confirm_phrase
            )

        if spec.requires_armed and not self.gcu_armed(now):
            reason = (
                "arm expired, re-arm before firing"
                if self.gcu_armed_at is not None
                else "not armed"
            )
            return self._refuse(spec, now, reason)

        source = self._transmitter_for(spec.link_id)
        record = self.commands.send(key, source, now=now)

        if record.status != FAILED:
            self._apply_side_effects(key, now)

        self.logger.log_command(spec.text, record.status, now)
        return record

    def _apply_side_effects(self, key, now):
        """Ground side state that follows a command actually going out."""
        # The ground CSV is created only once telemetry has been commanded on
        # following jury clearance, never at power up.
        if key == "START_TELEM":
            self.logger.arm(now)

        elif key == "GCU_ARM":
            self.gcu_armed_at = now
        elif key in ("GCU_DISARM", "GCU_FIRE"):
            # Firing consumes the arm. A second shot needs a second arm.
            self.gcu_armed_at = None

        elif key == "SIM_ENABLE":
            self.simulation.enable()
        elif key == "SIM_ACTIVATE":
            self.simulation.activate(now)
        elif key == "SIM_DISABLE":
            self.simulation.disable()

        elif key.endswith("_CH_MAIN"):
            self.channels[key.split("_")[0]] = MAIN
        elif key.endswith("_CH_BACKUP"):
            self.channels[key.split("_")[0]] = BACKUP

    def send_simulated_pressure(self, now):
        """Feed one pressure value to a flight computer in simulation mode."""
        if self.transmit_inhibited:
            return None
        value = self.simulation.due(now)
        if value is None:
            return None

        source = self._transmitter_for(LINK1)
        if source is None or not source.can_transmit:
            return None
        try:
            source.send_command(simp_command(value))
        except Exception as error:
            self.source_faults.append((now, "SIMP", str(error)))
            return None
        return value

    def _transmitter_for(self, link_id):
        for path_id, source in self.sources.items():
            if self._source_links[path_id] == link_id and source.can_transmit:
                return source
        return None

    # --------------------------------------------------------------- reporting

    def snapshot(self, now=None):
        now = time.time() if now is None else now
        packet = self.history.latest
        received_at = self.history.latest_received_at
        age = None if received_at is None else max(0.0, now - received_at)

        return {
            "now": now,
            "team_id": self.team_id,
            "links": self.monitor.snapshot(now),
            "aggregators": {
                k: a.snapshot() for k, a in self.aggregators.items()
            },
            "mission": self.mission.snapshot(now, self.stale_after),
            "telemetry": {
                "packet": packet,
                "age": age,
                # The single most important flag on the whole display. When this
                # is False every value on screen is history, not the present.
                "current": age is not None and age <= self.stale_after,
                "lost": age is not None and age > self.lost_after,
                "packets": len(self.history),
                "max_altitude": self.history.max_altitude,
            },
            "log": self.logger.snapshot(),
            "commands": self.commands.snapshot(),
            "source_faults": len(self.source_faults),
            "control": {
                "transmit_inhibited": self.transmit_inhibited,
                "armed": self.gcu_armed(now),
                "arm_remaining": self.arm_remaining(now),
                "channels": dict(self.channels),
                "simulation": self.simulation.snapshot(),
            },
            "shutoff": self.shutoff(now),
            "rejects": self.recent_rejects(),
        }

    def shutoff(self, now):
        """Countdown to the mandated end of transmission."""
        if self.launch_detected_at is None:
            return {"armed": False, "remaining": None, "expired": False}
        remaining = SHUTOFF_AFTER_LAUNCH_S - (now - self.launch_detected_at)
        return {
            "armed": True,
            "remaining": remaining,
            "expired": remaining <= 0,
        }

    def recent_rejects(self, limit=12):
        """The most recent malformed rows, newest first, with their reasons.

        Kept so a bad packet can be looked at rather than merely counted. A
        rejection nobody can inspect is a rejection nobody can diagnose.
        """
        collected = []
        for link_id, aggregator in self.aggregators.items():
            for frame, decoded in aggregator.recent_rejects:
                collected.append(
                    {
                        "link_id": link_id,
                        "path_id": frame.path_id,
                        "received_at": frame.received_at,
                        "raw": frame.line[:240],
                        "reasons": decoded.reasons(),
                    }
                )
        collected.sort(key=lambda item: item["received_at"], reverse=True)
        return collected[:limit]
