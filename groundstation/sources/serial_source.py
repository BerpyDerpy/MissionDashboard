"""
The real radio path: telemetry arriving over a serial port.

This serves every physical radio the ground station talks to. The E22-900T22S
LoRa module, the 2.4 GHz XBee and whatever the GCU turns out to use all present
a UART carrying newline terminated ASCII, so they all use this one class with
different settings. There is nothing LoRa specific in here, which is the point:
when the GCU radio is finally chosen, no code has to change.

None of this can be tested against hardware yet, so it is built to be testable
without any. The byte handling is separated from the port entirely:

  LineAssembler             turns a stream of bytes into lines. Pure logic, no
                            I/O at all, so every awkward case can be tested
                            directly.

  SerialTelemetrySource     owns a connection and pumps LineAssembler. The
                            connection is injected, so tests can drive it with a
                            real pty and exercise actual file descriptors
                            without a radio.

Three things that matter on a launch field:

A radio that streams noise with no newline in it must not be able to exhaust
memory. The assembler caps line length and flushes an overlong run as a line,
which the codec then rejects. Bounded either way.

A USB serial adapter that falls out reconnects on its own. Somebody kicking a
cable must cost a few seconds of telemetry, not the rest of the flight.

poll() never raises, whatever the driver does. It records the fault, drops the
connection and returns an empty list.
"""

import os

from .base import RawFrame, TelemetrySource, now_or_clock

DEFAULT_BAUD = 9600
DEFAULT_READ_SIZE = 4096
DEFAULT_MAX_LINE = 8192
DEFAULT_RECONNECT_DELAY_S = 2.0


class LineAssembler:
    """Turns arbitrary chunks of bytes into complete text lines."""

    def __init__(self, max_line=DEFAULT_MAX_LINE):
        self.max_line = max_line
        self.buffer = bytearray()
        self.overflows = 0

    def feed(self, data):
        """Add bytes, return whatever complete lines that produced."""
        if not data:
            return []

        self.buffer.extend(data)
        lines = []

        while True:
            index = self.buffer.find(b"\n")
            if index < 0:
                break
            raw = bytes(self.buffer[:index])
            del self.buffer[: index + 1]
            lines.append(self._to_text(raw))

        # No newline in sight and the buffer has grown past the limit. Flush it
        # as a line so it is visible and gets rejected, rather than holding on
        # to it forever waiting for a terminator that is never coming.
        if len(self.buffer) > self.max_line:
            self.overflows += 1
            lines.append(self._to_text(bytes(self.buffer)))
            self.buffer.clear()

        return [line for line in lines if line.strip()]

    def _to_text(self, raw):
        # errors="replace" rather than raising: a burst of RF noise is data we
        # want to see and reject, not an exception that stops the reader.
        return raw.rstrip(b"\r").decode("utf-8", errors="replace")

    def reset(self):
        self.buffer.clear()


class FileDescriptorConnection:
    """A connection backed by a raw file descriptor.

    Used by the pty based tests, and usable directly by anyone who already has
    an open descriptor. The descriptor must be non blocking.
    """

    def __init__(self, fd):
        self.fd = fd
        os.set_blocking(fd, False)

    def read(self, size):
        try:
            return os.read(self.fd, size)
        except BlockingIOError:
            return b""

    def write(self, data):
        return os.write(self.fd, data)

    def close(self):
        try:
            os.close(self.fd)
        except OSError:
            pass


def open_pyserial(port, baud, timeout=0):
    """Open a real serial port. Imported lazily so pyserial is only needed here.

    Everything else in the ground station runs without it, which keeps the
    simulator and the whole test suite dependency free.
    """
    try:
        import serial
    except ImportError:
        raise RuntimeError(
            "pyserial is needed for the hardware path. Install it with "
            "'pip install pyserial'. The simulator and replay sources do not "
            "need it."
        )
    return serial.Serial(port=port, baudrate=baud, timeout=timeout)


class SerialTelemetrySource(TelemetrySource):
    """One radio on one serial port."""

    def __init__(
        self,
        port,
        baud=DEFAULT_BAUD,
        path_id="SERIAL",
        description="",
        connect=None,
        reconnect_delay=DEFAULT_RECONNECT_DELAY_S,
        read_size=DEFAULT_READ_SIZE,
        max_line=DEFAULT_MAX_LINE,
    ):
        super().__init__(path_id, description or "%s at %d baud" % (port, baud))
        self.port = port
        self.baud = baud
        self.reconnect_delay = reconnect_delay
        self.read_size = read_size

        # Injected so tests can supply a pty instead of a real port.
        self._connect = connect or (lambda: open_pyserial(port, baud))

        self.assembler = LineAssembler(max_line)
        self.connection = None

        self.connects = 0
        self.reconnects = 0
        self.read_errors = 0
        self.write_errors = 0
        self.bytes_read = 0
        self.last_error = ""
        self._next_attempt_at = None

    # ------------------------------------------------------------- lifecycle

    @property
    def connected(self):
        return self.connection is not None

    def start(self, now=None):
        super().start()
        self._next_attempt_at = now_or_clock(now)
        self._open(now_or_clock(now))

    def stop(self):
        super().stop()
        self._drop("stopped")

    def _open(self, now):
        """Try to open the port. Never raises: a missing port is a state."""
        if self.connection is not None:
            return True
        if self._next_attempt_at is not None and now < self._next_attempt_at:
            return False

        try:
            self.connection = self._connect()
        except Exception as error:
            self.last_error = str(error)
            self._next_attempt_at = now + self.reconnect_delay
            return False

        self.connects += 1
        if self.connects > 1:
            self.reconnects += 1
        self.assembler.reset()
        return True

    def _drop(self, reason):
        if self.connection is not None:
            try:
                self.connection.close()
            except Exception:
                pass
        self.connection = None
        self.last_error = reason

    # ------------------------------------------------------------------ read

    def poll(self, now=None):
        if not self._running:
            return []

        moment = now_or_clock(now)

        if self.connection is None:
            if not self._open(moment):
                return []

        try:
            data = self.connection.read(self.read_size)
        except Exception as error:
            self.read_errors += 1
            self._drop("read failed: %s" % error)
            self._next_attempt_at = moment + self.reconnect_delay
            return []

        if not data:
            return []

        self.bytes_read += len(data)
        return [
            RawFrame(line, moment, self.path_id)
            for line in self.assembler.feed(data)
        ]

    # ----------------------------------------------------------------- write

    @property
    def can_transmit(self):
        return True

    def send_command(self, text):
        """Write a command out. True means the bytes went to the port.

        As with the simulator, this reports transmission and nothing more.
        Whether the vehicle understood it is a separate question that no radio
        can answer.
        """
        if not self._running or self.connection is None:
            return False
        try:
            self.connection.write(text.encode("utf-8"))
            flush = getattr(self.connection, "flush", None)
            if flush is not None:
                flush()
        except Exception as error:
            self.write_errors += 1
            self._drop("write failed: %s" % error)
            return False
        return True

    def health(self):
        return {
            "path_id": self.path_id,
            "port": self.port,
            "baud": self.baud,
            "connected": self.connected,
            "connects": self.connects,
            "reconnects": self.reconnects,
            "read_errors": self.read_errors,
            "write_errors": self.write_errors,
            "bytes_read": self.bytes_read,
            "overflows": self.assembler.overflows,
            "last_error": self.last_error,
        }


# ---------------------------------------------------------------------------
# E22-900T22S module configuration
#
# READ THIS BEFORE USING THE WRITE PATH.
#
# The register layout below is taken from the Ebyte E22-900T22S datasheet and
# has NOT been verified against a physical module, because there is not one to
# verify against yet. Reading and comparing is safe and is the useful part: it
# catches a ground radio whose settings do not match the rocket's, which is the
# most common reason a LoRa link is silent while both ends look healthy.
#
# Writing is a different matter and is deliberately awkward to reach. Check the
# register map against the datasheet revision for your actual modules first.
#
# Note also that the competition mandates a specific LoRa sync word, and stock
# E22 transparent firmware generally does not expose the sync word at all. If
# that holds for these modules, compliance needs the underlying SX1262 driven
# directly rather than Ebyte's transparent mode.
# ---------------------------------------------------------------------------

E22_READ_CONFIG = bytes([0xC1, 0x00, 0x07])
E22_WRITE_SAVE = 0xC0

REGISTER_NAMES = ["ADDH", "ADDL", "NETID", "REG0", "REG1", "REG2", "REG3"]

# REG1 bits 1..0.
E22_POWER_DBM = {22: 0b00, 17: 0b01, 13: 0b10, 10: 0b11}


def build_e22_read_config():
    """The frame that asks a module to report its current settings."""
    return E22_READ_CONFIG


def parse_e22_config(data):
    """Decode a module's reply to a read config command.

    Returns a dict, or None when the reply is not a config response. Never
    raises on a short or garbled reply.
    """
    if not data or len(data) < 4:
        return None
    if data[0] not in (0xC1, 0xC0):
        return None

    registers = list(data[3 : 3 + 7])
    if len(registers) < 7:
        return None

    values = dict(zip(REGISTER_NAMES, registers))
    values["address"] = (values["ADDH"] << 8) | values["ADDL"]
    values["network_id"] = values["NETID"]
    values["channel"] = values["REG2"]
    values["power_bits"] = values["REG1"] & 0b11
    return values


def build_e22_config(address, network_id, channel, power_dbm=22, allow_write=False):
    """Build a frame that writes address, network id and channel to a module.

    allow_write must be passed explicitly. This is not a safety ritual for its
    own sake: the register map here is unverified against hardware, and writing
    a wrong byte to a radio the day before flight is a bad trade for the small
    convenience of configuring it from software.
    """
    if not allow_write:
        raise RuntimeError(
            "refusing to build a module write frame without allow_write=True. "
            "Check the register map against your module's datasheet first, and "
            "prefer reading and comparing over writing."
        )
    if power_dbm not in E22_POWER_DBM:
        raise ValueError("power must be one of %s" % sorted(E22_POWER_DBM))
    if not 0 <= channel <= 0x50:
        raise ValueError("channel out of range")

    return bytes(
        [
            E22_WRITE_SAVE,
            0x00,
            0x05,
            (address >> 8) & 0xFF,
            address & 0xFF,
            network_id & 0xFF,
            0x00,
            channel & 0xFF,
        ]
    )


def compare_to_assignment(config, expected_address, expected_network_id, expected_channel):
    """What does not match between a module and the team's assignment."""
    if config is None:
        return ["no readable configuration returned by the module"]

    problems = []
    if config.get("address") != expected_address:
        problems.append(
            "address is %s, assignment says %s"
            % (config.get("address"), expected_address)
        )
    if config.get("network_id") != expected_network_id:
        problems.append(
            "network id is %s, assignment says %s"
            % (config.get("network_id"), expected_network_id)
        )
    if config.get("channel") != expected_channel:
        problems.append(
            "channel is %s, assignment says %s"
            % (config.get("channel"), expected_channel)
        )
    return problems
