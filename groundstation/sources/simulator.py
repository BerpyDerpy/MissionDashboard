"""
A simulated rocket, so the whole ground station can be exercised before the
avionics exist.

Two objects here, and the split matters:

  SimulatedFlight   the rocket itself. Integrates the physics at 10 Hz and
                    produces one truth packet per tick.

  SimulatedPath     one radio path listening to that rocket. Several paths can
                    share one flight, each with its own faults.

They are separate because Link 1 is carried by two radios, the 868 LoRa and the
2.4 GHz XBee, both sending the same packets. Giving each path its own dropout
and corruption behaviour is what lets the next chunk's merge and deduplication
logic be tested properly: the same PACKET_COUNT genuinely arrives twice, on
paths that fail independently.

The flight runs through all 8 states in one continuous profile:

    BOOT -> TEST_MODE -> LAUNCH_PAD -> ASCENT -> PAYLOAD_SEP
         -> DESCENT -> AEROBRAKE_RELEASE -> IMPACT

State never goes backwards, so the state machine mirror in the next chunk can
treat any regression it sees as a genuine fault rather than normal behaviour.
"""

import math
import random

from ..packet import TelemetryPacket, encode
from .base import RawFrame, TelemetrySource, now_or_clock

# Vehicle and environment. Tuned for a competition model rocket reaching a bit
# over a kilometre, which is the regime the dashboard has to look sensible in.
MASS_KG = 4.2
GRAVITY = 9.80665
THRUST_N = 300.0
BURN_TIME_S = 3.0

# Drag as F = k * v * |v|. One k per configuration.
K_ASCENT = 0.00216
K_DROGUE = 0.0655
K_MAIN = 1.62

MAIN_DEPLOY_ALT_M = 300.0
# A canopy takes time to fill. Applying full main chute drag in a single 100 ms
# tick produces an opening shock of about 25 g, which is not physical and which
# the packet range checks correctly refuse to accept as nominal.
MAIN_INFLATION_S = 0.8
PAD_ELEVATION_M = 540.0
PAD_LAT = 17.385000
PAD_LON = 78.486700

BOOT_DURATION_S = 2.0
TEST_MODE_DURATION_S = 3.0
PAYLOAD_SEP_DURATION_S = 1.5

# How far behind the clock the simulation is willing to catch up in one pump.
# Beyond this it resynchronises instead. Without a cap, a host that suspends and
# wakes an hour later would ask for 36000 ticks in a single call and freeze the
# display exactly when the operator is trying to work out what happened.
MAX_CATCHUP_S = 5.0

STATE_BOOT = 0
STATE_TEST_MODE = 1
STATE_LAUNCH_PAD = 2
STATE_ASCENT = 3
STATE_PAYLOAD_SEP = 4
STATE_DESCENT = 5
STATE_AEROBRAKE_RELEASE = 6
STATE_IMPACT = 7


def barometric_pa(altitude_msl_m):
    """ISA pressure in pascals at a given altitude above mean sea level.

    Pascals because that is the unit and resolution the competition specifies
    for the PRESSURE field. Sea level is about 101325.
    """
    base = 1.0 - 2.25577e-5 * altitude_msl_m
    if base <= 0.0:
        return 0.0
    return 101325.0 * (base**5.25588)


class SimulatedFlight:
    """The rocket. Produces one Annexure-2 row per tick at the sampling rate."""

    def __init__(
        self,
        team_id="055",
        rate_hz=10.0,
        seed=1,
        require_start_telem=True,
        auto_launch=True,
        pad_hold_s=8.0,
        with_crc=True,
    ):
        self.team_id = team_id
        self.rate_hz = rate_hz
        self.interval = 1.0 / rate_hz
        self.with_crc = with_crc
        self.rng = random.Random(seed)

        # Section 10 of the overview: telemetry is not transmitting at power on.
        # It starts only when the operator sends CMD,START_TELEM after jury
        # clearance. The simulator honours that so the real operational flow is
        # what gets tested, not a convenient shortcut.
        self.require_start_telem = require_start_telem
        self.telemetry_on = not require_start_telem
        self.rocket_telem_on = True
        self.can7u_telem_on = False

        self.auto_launch = auto_launch
        self.pad_hold_s = pad_hold_s

        self.commands_received = []
        self.unknown_commands = []
        self.simp_received = []

        # Sensor zero offsets, moved by CMD,ZERO_BARO and CMD,ZERO_ACCEL.
        self.baro_offset_m = self.rng.uniform(-4.0, 4.0)
        self.accel_offset = [
            self.rng.uniform(-0.3, 0.3),
            self.rng.uniform(-0.3, 0.3),
            self.rng.uniform(-0.3, 0.3),
        ]

        self.tick = 0
        self.packet_count = 0
        self.sim_time = 0.0
        self.state = STATE_BOOT
        self.altitude_m = 0.0
        self.velocity_ms = 0.0
        self.telemetry_started_at = None
        self.launch_pad_at = None
        self.launch_at = None
        self.apogee_at = None
        self.apogee_m = 0.0
        self.main_deploy_at = None
        self.impact_at = None

        self.pitch = 0.0
        self.roll = 0.0
        self.yaw = 90.0
        self.spin_rate = 0.0

        self.lat = PAD_LAT
        self.lon = PAD_LON

        self._started = False
        self._t0 = None
        self._emitted_ticks = 0
        self.clock_jumps = 0
        self._paths = []

    # ------------------------------------------------------------- lifecycle

    def attach(self, path):
        if path not in self._paths:
            self._paths.append(path)

    def begin(self, now):
        if not self._started:
            self._started = True
            self._t0 = now
            self._emitted_ticks = 0

    def launch(self):
        """Fire the motor now. Ignored unless the vehicle is still on the pad."""
        if self.state == STATE_LAUNCH_PAD and self.launch_at is None:
            self.launch_at = self.sim_time
            return True
        return False

    def pump(self, now):
        """Advance the flight to the given time, delivering packets to paths.

        Tick times are computed from the start time rather than accumulated by
        repeated addition. Adding 0.1 over and over drifts, and at 10 Hz over a
        long hold on the pad that drift turns into extra or missing packets.
        """
        if not self._started:
            return

        behind = now - (self._t0 + self._emitted_ticks * self.interval)
        if behind > MAX_CATCHUP_S:
            # The clock jumped, or this process was suspended. Skip the missed
            # ticks rather than generating every one of them.
            skipped = int((behind - MAX_CATCHUP_S) / self.interval)
            self._t0 += skipped * self.interval
            self.clock_jumps += 1

        while True:
            delivered_at = self._t0 + self._emitted_ticks * self.interval
            if delivered_at > now:
                return
            line = self._advance()
            self._emitted_ticks += 1
            if line is not None:
                for path in self._paths:
                    path.deliver(line, delivered_at)

    # -------------------------------------------------------------- commands

    def send_command(self, text):
        """Apply an ASCII telecommand. Returns True when it is recognised."""
        self.commands_received.append(text)
        clean = text.strip().upper().rstrip("\r\n")
        parts = [p.strip() for p in clean.split(",")]

        if len(parts) < 2 or parts[0] != "CMD":
            self.unknown_commands.append(text)
            return False

        name = parts[1]
        argument = parts[2] if len(parts) > 2 else None

        if name == "START_TELEM":
            self.telemetry_on = True
            if self.telemetry_started_at is None:
                self.telemetry_started_at = self.sim_time
            return True
        if name == "ZERO_BARO":
            self.baro_offset_m = 0.0
            return True
        if name == "ZERO_ACCEL":
            self.accel_offset = [0.0, 0.0, 0.0]
            return True
        if name == "ROCKET_TELEM" and argument in ("ON", "OFF"):
            self.rocket_telem_on = argument == "ON"
            return True
        if name == "CAN7U_TELEM" and argument in ("ON", "OFF"):
            self.can7u_telem_on = argument == "ON"
            return True
        if name == "SIMP":
            self.simp_received.append(argument)
            return True

        # Well formed but not implemented by this flight software. Recorded so
        # a test or an operator can see the difference between "never sent" and
        # "sent to a vehicle that does not support it yet".
        self.unknown_commands.append(text)
        return False

    # --------------------------------------------------------------- physics

    def _advance(self):
        """Integrate one tick and return the CSV row, or None if not sending."""
        self.sim_time = self.tick * self.interval
        self.tick += 1

        self._update_state()
        self._integrate()
        self._update_attitude()
        self._update_position()

        if not self.telemetry_on or not self.rocket_telem_on:
            return None

        self.packet_count += 1
        return encode(self._build_packet(), with_crc=self.with_crc)

    def _update_state(self):
        """At most one transition per tick, so no state can be skipped over.

        Every state must be observable by the ground station for at least one
        packet, otherwise the dashboard could never be tested against it.
        """
        t = self.sim_time

        if self.state == STATE_BOOT:
            if t >= BOOT_DURATION_S:
                self.state = STATE_TEST_MODE
            return

        if self.state == STATE_TEST_MODE:
            if t >= BOOT_DURATION_S + TEST_MODE_DURATION_S:
                self.state = STATE_LAUNCH_PAD
                self.launch_pad_at = t
            return

        if self.state == STATE_LAUNCH_PAD:
            if self.launch_at is None and self.auto_launch:
                # The hold runs from whichever came later, reaching the pad or
                # telemetry being cleared to start. Counting from telemetry
                # alone would let a launch happen before the vehicle is even in
                # the pad state when the operator starts telemetry early.
                ready_at = self.launch_pad_at
                if self.require_start_telem:
                    if self.telemetry_started_at is None:
                        return
                    ready_at = max(ready_at, self.telemetry_started_at)
                if t >= ready_at + self.pad_hold_s:
                    self.launch_at = t
            if self.launch_at is not None:
                self.state = STATE_ASCENT
            return

        if self.state == STATE_ASCENT:
            if self.velocity_ms <= 0.0 and t > (self.launch_at or 0.0) + 1.0:
                self.state = STATE_PAYLOAD_SEP
                self.apogee_at = t
                self.apogee_m = self.altitude_m
            return

        if self.state == STATE_PAYLOAD_SEP:
            if t >= (self.apogee_at or 0.0) + PAYLOAD_SEP_DURATION_S:
                self.state = STATE_DESCENT
            return

        if self.state == STATE_DESCENT:
            if self.altitude_m <= MAIN_DEPLOY_ALT_M:
                self.state = STATE_AEROBRAKE_RELEASE
                self.main_deploy_at = t
            return

        if self.state == STATE_AEROBRAKE_RELEASE:
            if self.altitude_m <= 0.0:
                self.state = STATE_IMPACT
                self.impact_at = t
                self.altitude_m = 0.0
                self.velocity_ms = 0.0
            return

    def _integrate(self):
        dt = self.interval

        if self.state in (STATE_BOOT, STATE_TEST_MODE, STATE_LAUNCH_PAD):
            self.altitude_m = 0.0
            self.velocity_ms = 0.0
            self.specific_force = GRAVITY
            return

        if self.state == STATE_IMPACT:
            self.altitude_m = 0.0
            self.velocity_ms = 0.0
            self.specific_force = GRAVITY
            return

        burning = (
            self.state == STATE_ASCENT
            and self.launch_at is not None
            and self.sim_time - self.launch_at < BURN_TIME_S
        )
        thrust = THRUST_N if burning else 0.0

        if self.state in (STATE_ASCENT, STATE_PAYLOAD_SEP):
            k = K_ASCENT
        elif self.state == STATE_DESCENT:
            k = K_DROGUE
        elif self.main_deploy_at is None:
            k = K_MAIN
        else:
            # Ramp from drogue drag to main drag as the canopy inflates.
            filled = (self.sim_time - self.main_deploy_at) / MAIN_INFLATION_S
            filled = max(0.0, min(1.0, filled))
            k = K_DROGUE + (K_MAIN - K_DROGUE) * filled

        drag = k * self.velocity_ms * abs(self.velocity_ms)
        net = thrust - drag - MASS_KG * GRAVITY
        acceleration = net / MASS_KG

        self.velocity_ms += acceleration * dt
        self.altitude_m += self.velocity_ms * dt

        if self.altitude_m < 0.0:
            self.altitude_m = 0.0

        # What an accelerometer actually measures is specific force, which
        # excludes gravity. On the pad the launch rail supplies a normal force
        # and the sensor reads +1 g.
        self.specific_force = (thrust - drag) / MASS_KG

    def _update_attitude(self):
        r = self.rng

        if self.state in (STATE_BOOT, STATE_TEST_MODE, STATE_LAUNCH_PAD):
            self.pitch = r.gauss(0.0, 0.15)
            self.roll = r.gauss(0.0, 0.15)
            self.yaw = 90.0 + r.gauss(0.0, 0.2)
            self.spin_rate = r.gauss(0.0, 0.4)

        elif self.state == STATE_ASCENT:
            # Weathercocking: the vehicle leans slowly into the wind as it goes.
            since = self.sim_time - (self.launch_at or 0.0)
            self.pitch = min(7.0, 1.4 * since) + r.gauss(0.0, 0.5)
            self.spin_rate = 45.0 + r.gauss(0.0, 8.0)
            self.roll = (self.roll + self.spin_rate * self.interval) % 360.0
            self.yaw = 90.0 + r.gauss(0.0, 1.5)

        elif self.state == STATE_PAYLOAD_SEP:
            self.spin_rate = r.gauss(0.0, 160.0)
            self.pitch = max(-90.0, min(90.0, self.pitch + r.gauss(0.0, 14.0)))
            self.roll = (self.roll + self.spin_rate * self.interval) % 360.0
            self.yaw = (self.yaw + r.gauss(0.0, 12.0)) % 360.0

        else:
            # Under canopy: a slow pendulum swing rather than free tumbling.
            swing = 12.0 if self.state == STATE_DESCENT else 6.0
            self.pitch = swing * math.sin(self.sim_time * 1.3) + r.gauss(0.0, 1.0)
            self.spin_rate = 18.0 * math.cos(self.sim_time * 0.9) + r.gauss(0.0, 3.0)
            self.roll = (self.roll + self.spin_rate * self.interval) % 360.0
            self.yaw = (self.yaw + r.gauss(0.0, 1.0)) % 360.0

        if self.state == STATE_IMPACT:
            self.spin_rate = r.gauss(0.0, 0.3)

    def _update_position(self):
        # Drift downwind. Roughly metres converted to degrees.
        if self.state in (STATE_BOOT, STATE_TEST_MODE, STATE_LAUNCH_PAD, STATE_IMPACT):
            drift_north = 0.0
            drift_east = 0.0
        else:
            drift_north = 2.1 * self.interval
            drift_east = 1.4 * self.interval

        self.lat += drift_north / 111320.0
        self.lon += drift_east / (111320.0 * math.cos(math.radians(self.lat)))

    # ---------------------------------------------------------------- packet

    def _gnss_time(self):
        total = int(35 * 3600 + 41 * 60 + self.sim_time) % 86400
        return "%02d:%02d:%02d" % (total // 3600, (total // 60) % 60, total % 60)

    def _satellite_count(self):
        if self.state in (STATE_ASCENT, STATE_PAYLOAD_SEP):
            return self.rng.randint(5, 9)
        if self.state == STATE_BOOT:
            return self.rng.randint(0, 4)
        return self.rng.randint(9, 14)

    def _build_packet(self):
        r = self.rng

        altitude = self.altitude_m + self.baro_offset_m + r.gauss(0.0, 0.35)
        pressure = barometric_pa(self.altitude_m + PAD_ELEVATION_M) + r.gauss(0.0, 12.0)
        temperature = 25.4 - 0.0065 * self.altitude_m + r.gauss(0.0, 0.15)

        load = 0.55 if self.state in (STATE_ASCENT, STATE_PAYLOAD_SEP) else 0.0
        voltage = 11.94 - load - 0.0009 * self.sim_time + r.gauss(0.0, 0.02)

        vibration = 1.6 if self.state == STATE_ASCENT else 0.25
        accel_x = self.accel_offset[0] + r.gauss(0.0, vibration)
        accel_y = self.accel_offset[1] + r.gauss(0.0, vibration)
        accel_z = self.accel_offset[2] + self.specific_force + r.gauss(0.0, vibration)

        optional = {
            # Permitted by the overview: velocity is kept out of the mandatory
            # columns but may be carried here. KALT is the Kalman filtered
            # altitude the flight software uses for apogee detection.
            "KALT": "%.1f" % (self.altitude_m + r.gauss(0.0, 0.12)),
            "VEL": "%.1f" % self.velocity_ms,
        }
        if self.can7u_telem_on:
            optional["CAN7U"] = "ON"
        if self.state == STATE_PAYLOAD_SEP:
            optional["SEP"] = "1"
        if self.state == STATE_AEROBRAKE_RELEASE:
            optional["MAIN"] = "1"

        return TelemetryPacket(
            team_id=self.team_id,
            timestamp=round(self.sim_time, 1),
            packet_count=self.packet_count,
            fsw_state=self.state,
            altitude=altitude,
            pressure=pressure,
            temperature=temperature,
            voltage=voltage,
            gnss_time=self._gnss_time(),
            gnss_lat=self.lat,
            gnss_lon=self.lon,
            gnss_alt=self.altitude_m + PAD_ELEVATION_M + r.gauss(0.0, 2.2),
            gnss_sats=self._satellite_count(),
            accel_x=accel_x,
            accel_y=accel_y,
            accel_z=accel_z,
            gyro_spin_rate=self.spin_rate,
            pitch=self.pitch,
            roll=self.roll,
            yaw=self.yaw,
            optional=optional,
        )


class PathFaults:
    """Everything that can go wrong on one radio path.

    Probabilities apply per packet. The inject_* methods are one shot and are
    the ones to use from a test or from an operator drill, because they are
    deterministic.
    """

    def __init__(self, seed=7):
        self.rng = random.Random(seed)
        self.dropout_probability = 0.0
        self.corrupt_probability = 0.0
        self.bad_crc_probability = 0.0
        self.frozen = False
        self._drop_burst = 0
        self._corrupt_queue = 0
        self._bad_crc_queue = 0

    def drop_burst(self, count):
        """Lose the next count packets outright, as in a brief RF blackout."""
        self._drop_burst += count

    def inject_corrupt(self, count=1):
        """Mangle the next count packets at the character level."""
        self._corrupt_queue += count

    def inject_bad_crc(self, count=1):
        """Alter a value so the CRC no longer matches."""
        self._bad_crc_queue += count

    def freeze(self):
        """Stop delivering while still looking connected. Tests staleness."""
        self.frozen = True

    def thaw(self):
        self.frozen = False

    def apply(self, line):
        """Return the line as it should arrive, or None if it is lost."""
        if self.frozen:
            return None

        if self._drop_burst > 0:
            self._drop_burst -= 1
            return None

        if self.dropout_probability > 0 and self.rng.random() < self.dropout_probability:
            return None

        if self._bad_crc_queue > 0:
            self._bad_crc_queue -= 1
            return self._break_crc(line)
        if self.bad_crc_probability > 0 and self.rng.random() < self.bad_crc_probability:
            return self._break_crc(line)

        if self._corrupt_queue > 0:
            self._corrupt_queue -= 1
            return self._corrupt(line)
        if self.corrupt_probability > 0 and self.rng.random() < self.corrupt_probability:
            return self._corrupt(line)

        return line

    def _break_crc(self, line):
        """Change a payload character so a present CRC stops matching."""
        marker = line.find(";CRC:")
        body = line if marker < 0 else line[:marker]
        tail = "" if marker < 0 else line[marker:]
        index = self.rng.randrange(len(body))
        replacement = "9" if body[index] != "9" else "4"
        return body[:index] + replacement + body[index + 1 :] + tail

    def _corrupt(self, line):
        """Damage the row the way a bad RF symbol would."""
        mode = self.rng.choice(["truncate", "junk", "drop_comma", "insert"])
        if mode == "truncate":
            return line[: self.rng.randrange(1, max(2, len(line)))]
        if mode == "drop_comma":
            index = line.find(",")
            return line if index < 0 else line[:index] + line[index + 1 :]
        index = self.rng.randrange(len(line))
        if mode == "junk":
            return line[:index] + self.rng.choice("!@#$%^&*") + line[index + 1 :]
        return line[:index] + self.rng.choice("XYZ~") + line[index:]


class SimulatedPath(TelemetrySource):
    """One radio path carrying a simulated flight.

    Several of these can share one SimulatedFlight, which is how a redundant
    Link 1 gets tested: both paths carry the same PACKET_COUNT values while
    failing independently.
    """

    def __init__(self, flight, path_id="SIM", description="", faults=None, seed=7):
        super().__init__(path_id, description or "simulated %s" % path_id)
        self.flight = flight
        self.faults = faults if faults is not None else PathFaults(seed=seed)
        self._buffer = []
        flight.attach(self)

    def start(self, now=None):
        super().start()
        self.flight.begin(now_or_clock(now))

    def deliver(self, line, at):
        """Called by the flight. Applies this path's faults, then buffers."""
        if not self._running:
            return
        damaged = self.faults.apply(line)
        if damaged is not None:
            self._buffer.append(RawFrame(damaged, at, self.path_id))

    def poll(self, now=None):
        if not self._running:
            return []
        moment = now_or_clock(now)
        self.flight.pump(moment)
        frames = self._buffer
        self._buffer = []
        return frames

    @property
    def can_transmit(self):
        return True

    def send_command(self, text):
        """Transmit a command. True means the bytes went out, nothing more.

        Whether the flight software recognises the command is a separate
        question, answered by flight.send_command and visible in
        flight.unknown_commands. A radio does not refuse to transmit a string
        just because the far end will not understand it, and pretending
        otherwise would make the ground station report a transmission failure
        for what is really an unimplemented feature on the vehicle.
        """
        if not self._running:
            return False
        self.flight.send_command(text)
        return True
