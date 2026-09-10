"""Tests for the hardware telemetry path.

There is no radio to test against, so this file works two ways. The byte
handling is tested directly, because it is pure logic with no I/O in it. The
source itself is then driven over a real pty, so actual file descriptors, real
partial reads and real disconnections are exercised. What is left untested is
only pyserial's own port opening, which is one line.
"""

import os
import pty
import tty

import pytest

from groundstation.core import LINK1, GroundStation
from groundstation.packet import decode, encode
from groundstation.sources import LineAssembler, SerialTelemetrySource, create_source
from groundstation.sources.serial_source import (
    FileDescriptorConnection,
    build_e22_config,
    build_e22_read_config,
    compare_to_assignment,
    parse_e22_config,
)

from tests.test_packet import make_packet


def line_of(count=1):
    return encode(make_packet(packet_count=count), with_crc=True)


# ------------------------------------------------------------ line assembly


def test_a_whole_line_comes_out_whole():
    assembler = LineAssembler()

    assert assembler.feed(b"055,1.0,1\n") == ["055,1.0,1"]


def test_a_line_split_across_reads_is_rejoined():
    """The normal case on a serial port. Reads land wherever they land."""
    assembler = LineAssembler()

    assert assembler.feed(b"055,1.0,") == []
    assert assembler.feed(b"1,ALT") == []
    assert assembler.feed(b"\n") == ["055,1.0,1,ALT"]


def test_several_lines_in_one_read():
    assembler = LineAssembler()

    assert assembler.feed(b"one\ntwo\nthree\n") == ["one", "two", "three"]


def test_carriage_returns_are_stripped():
    assembler = LineAssembler()

    assert assembler.feed(b"055,1.0\r\n") == ["055,1.0"]


def test_blank_lines_are_dropped():
    assembler = LineAssembler()

    assert assembler.feed(b"\n\n  \nreal\n") == ["real"]


def test_binary_noise_becomes_text_rather_than_an_exception():
    assembler = LineAssembler()

    lines = assembler.feed(b"\xff\xfe\x00bad bytes\n")

    assert len(lines) == 1
    assert isinstance(lines[0], str)
    assert decode(lines[0]).severity.name == "REJECT"


def test_a_stream_with_no_newline_cannot_grow_forever():
    """A radio stuck emitting noise must not be able to exhaust memory."""
    assembler = LineAssembler(max_line=64)

    lines = []
    for _ in range(50):
        lines.extend(assembler.feed(b"x" * 32))

    assert assembler.overflows > 0
    assert len(assembler.buffer) <= 64
    assert lines
    # And whatever came out is rejected rather than believed.
    assert all(decode(line).packet is None for line in lines)


def test_the_assembler_recovers_after_an_overflow():
    assembler = LineAssembler(max_line=32)
    assembler.feed(b"y" * 200)

    assert assembler.feed(b"055,1.0,1\n") == ["055,1.0,1"]


# ------------------------------------------------------------- fake harness


class FakeConnection:
    """A connection that hands back scripted chunks, and can be made to fail."""

    def __init__(self, chunks=None):
        self.chunks = list(chunks or [])
        self.written = []
        self.closed = False
        self.fail_read = None
        self.fail_write = None

    def read(self, size):
        if self.fail_read:
            raise IOError(self.fail_read)
        return self.chunks.pop(0) if self.chunks else b""

    def write(self, data):
        if self.fail_write:
            raise IOError(self.fail_write)
        self.written.append(data)
        return len(data)

    def close(self):
        self.closed = True


def source_with(connection, **options):
    source = SerialTelemetrySource(
        "/dev/fake", path_id="LORA", connect=lambda: connection, **options
    )
    source.start(now=0.0)
    return source


# ------------------------------------------------------------------ reading


def test_frames_carry_the_path_and_arrival_time():
    connection = FakeConnection([line_of(1).encode() + b"\n"])
    source = source_with(connection)

    frames = source.poll(now=12.5)

    assert len(frames) == 1
    assert frames[0].path_id == "LORA"
    assert frames[0].received_at == 12.5
    assert decode(frames[0].line).usable


def test_nothing_to_read_is_not_an_error():
    source = source_with(FakeConnection([]))

    assert source.poll(now=1.0) == []
    assert source.connected is True


def test_a_stopped_source_reads_nothing():
    source = source_with(FakeConnection([b"anything\n"]))
    source.stop()

    assert source.poll(now=1.0) == []


def test_partial_reads_across_polls_produce_one_frame():
    connection = FakeConnection([b"055,1.0,1,A", b"LT\n"])
    source = source_with(connection)

    assert source.poll(now=1.0) == []
    frames = source.poll(now=1.1)

    assert [f.line for f in frames] == ["055,1.0,1,ALT"]


# ------------------------------------------------------- failure and recovery


def test_a_read_failure_is_recorded_not_raised():
    connection = FakeConnection([b"one\n"])
    source = source_with(connection)
    connection.fail_read = "device disappeared"

    frames = source.poll(now=1.0)

    assert frames == []
    assert source.read_errors == 1
    assert source.connected is False
    assert "device disappeared" in source.last_error


def test_the_port_reconnects_by_itself():
    """Somebody kicking a cable costs seconds, not the rest of the flight."""
    first = FakeConnection([])
    second = FakeConnection([b"055,2.0,2\n"])
    handed_out = [first, second]

    source = SerialTelemetrySource(
        "/dev/fake", path_id="LORA",
        connect=lambda: handed_out.pop(0),
        reconnect_delay=1.0,
    )
    source.start(now=0.0)

    first.fail_read = "unplugged"
    source.poll(now=1.0)
    assert source.connected is False

    # Too soon to retry.
    assert source.poll(now=1.5) == []
    assert source.connected is False

    frames = source.poll(now=2.5)
    assert source.connected is True
    assert source.reconnects == 1
    assert [f.line for f in frames] == ["055,2.0,2"]


def test_a_port_that_will_not_open_is_a_state_not_a_crash():
    def refuse():
        raise IOError("no such device")

    source = SerialTelemetrySource("/dev/nothing", connect=refuse)
    source.start(now=0.0)

    assert source.connected is False
    assert source.poll(now=5.0) == []
    assert "no such device" in source.last_error


def test_a_broken_source_does_not_stop_the_station(tmp_path):
    def refuse():
        raise IOError("port is gone")

    station = GroundStation(team_id="055", log_directory=str(tmp_path))
    station.add_source(SerialTelemetrySource("/dev/gone", connect=refuse), LINK1)
    station.start(now=0.0)

    for tick in range(20):
        station.poll(now=tick * 0.1)

    snapshot = station.snapshot(now=2.0)
    assert snapshot["links"][LINK1]["status"] == "NO_DATA"
    assert snapshot["telemetry"]["current"] is False


# ------------------------------------------------------------------ writing


def test_commands_go_out_as_bytes():
    connection = FakeConnection()
    source = source_with(connection)

    assert source.can_transmit is True
    assert source.send_command("CMD,START_TELEM\r\n") is True
    assert connection.written == [b"CMD,START_TELEM\r\n"]


def test_a_write_failure_is_reported_not_raised():
    connection = FakeConnection()
    source = source_with(connection)
    connection.fail_write = "port closed"

    assert source.send_command("CMD,ZERO_BARO\r\n") is False
    assert source.write_errors == 1
    assert source.connected is False


def test_nothing_is_written_while_disconnected():
    def refuse():
        raise IOError("nope")

    source = SerialTelemetrySource("/dev/gone", connect=refuse)
    source.start(now=0.0)

    assert source.send_command("CMD,ZERO_BARO\r\n") is False


# -------------------------------------------------------- real file handles


@pytest.fixture
def pty_pair():
    """A raw pty pair standing in for a USB serial adapter.

    Raw mode matters. A pty echoes by default, which would feed everything the
    ground station transmits straight back into its own receiver, and the reader
    would decode its own commands as telemetry. Real serial ports do not do
    this, so neither should the stand in.
    """
    master, slave = pty.openpty()
    tty.setraw(master)
    tty.setraw(slave)
    os.set_blocking(slave, False)
    yield master, slave
    for fd in (master, slave):
        try:
            os.close(fd)
        except OSError:
            pass


def feed(slave, source, lines, now_start=0.0):
    """Write lines into the pty, draining as we go.

    A pty buffer is only a few kilobytes, so writing a whole flight before
    reading any of it would block. Interleaving is also closer to what a real
    radio does anyway.
    """
    frames = []
    moment = now_start
    for line in lines:
        os.write(slave, (line + "\r\n").encode())
        moment += 0.05
        frames.extend(source.poll(now=moment))
    for _ in range(20):
        moment += 0.05
        frames.extend(source.poll(now=moment))
    return frames


def test_telemetry_over_a_real_pty(pty_pair):
    """Actual file descriptors, actual partial reads. No radio required."""
    master, slave = pty_pair
    source = SerialTelemetrySource(
        "pty", path_id="LORA", connect=lambda: FileDescriptorConnection(master)
    )
    source.start(now=0.0)

    frames = feed(slave, source, [line_of(count) for count in range(1, 4)])

    assert len(frames) == 3
    counts = [decode(f.line).packet.packet_count for f in frames]
    assert counts == [1, 2, 3]


def test_a_line_arriving_in_pieces_over_a_pty(pty_pair):
    master, slave = pty_pair
    source = SerialTelemetrySource(
        "pty", path_id="LORA", connect=lambda: FileDescriptorConnection(master)
    )
    source.start(now=0.0)

    line = line_of(9)
    os.write(slave, line[:20].encode())
    frames = []
    for tick in range(6):
        frames.extend(source.poll(now=0.1 + tick * 0.05))
    assert frames == []

    os.write(slave, line[20:].encode() + b"\n")
    for tick in range(20):
        frames.extend(source.poll(now=0.5 + tick * 0.05))
        if frames:
            break

    assert len(frames) == 1
    assert decode(frames[0].line).packet.packet_count == 9


def test_a_command_reaches_the_far_end_of_a_pty(pty_pair):
    master, slave = pty_pair
    source = SerialTelemetrySource(
        "pty", path_id="LORA", connect=lambda: FileDescriptorConnection(master)
    )
    source.start(now=0.0)

    assert source.send_command("CMD,START_TELEM\r\n") is True

    received = b""
    for _ in range(200):
        try:
            chunk = os.read(slave, 1024)
        except BlockingIOError:
            chunk = b""
        received += chunk
        if b"START_TELEM" in received:
            break

    assert b"CMD,START_TELEM" in received
    # And the ground station did not read its own transmission back as data.
    assert source.poll(now=1.0) == []


def test_a_real_flight_flows_through_a_pty_into_the_station(tmp_path, pty_pair):
    """End to end over file descriptors: bytes in, competition CSV out."""
    master, slave = pty_pair
    station = GroundStation(
        team_id="055", log_directory=str(tmp_path), require_crc=True
    )
    station.add_source(
        SerialTelemetrySource(
            "pty", path_id="LORA", connect=lambda: FileDescriptorConnection(master)
        ),
        LINK1,
    )
    station.start(now=0.0)
    station.enable_transmit(now=0.0)
    station.send("START_TELEM", now=0.0)

    moment = 1.0
    for count in range(1, 26):
        packet = make_packet(packet_count=count, timestamp=count * 0.1, fsw_state=3)
        os.write(slave, (encode(packet, with_crc=True) + "\r\n").encode())
        moment += 0.05
        station.poll(now=moment)

    for _ in range(20):
        moment += 0.05
        station.poll(now=moment)

    assert station.aggregators[LINK1].accepted == 25
    assert station.aggregators[LINK1].rejected == 0
    assert station.logger.rows_written == 25

    rows = (tmp_path / "Flight_055.csv").read_text().strip().split("\n")
    assert rows[0].startswith("TEAM_ID")
    assert len(rows) == 26


def test_noise_on_the_wire_is_rejected_without_breaking_the_stream(tmp_path, pty_pair):
    master, slave = pty_pair
    station = GroundStation(
        team_id="055", log_directory=str(tmp_path), require_crc=True
    )
    station.add_source(
        SerialTelemetrySource(
            "pty", path_id="LORA", connect=lambda: FileDescriptorConnection(master)
        ),
        LINK1,
    )
    station.start(now=0.0)
    station.enable_transmit(now=0.0)
    station.send("START_TELEM", now=0.0)

    moment = 1.0
    for chunk in [
        (encode(make_packet(packet_count=1), with_crc=True) + "\n").encode(),
        b"\xff\x00\xfe garbage from a bad symbol \x01\n",
        (encode(make_packet(packet_count=2), with_crc=True) + "\n").encode(),
    ]:
        os.write(slave, chunk)
        moment += 0.05
        station.poll(now=moment)

    for _ in range(20):
        moment += 0.05
        station.poll(now=moment)

    assert station.aggregators[LINK1].accepted == 2
    assert station.aggregators[LINK1].rejected == 1
    assert station.snapshot(now=2.0)["rejects"]


# ---------------------------------------------------------------- E22 config


def test_the_read_config_frame_is_the_documented_one():
    assert build_e22_read_config() == bytes([0xC1, 0x00, 0x07])


def test_a_config_reply_is_parsed():
    reply = bytes([0xC1, 0x00, 0x07, 0x00, 0x37, 0x30, 0x62, 0x00, 0x12, 0x43])
    config = parse_e22_config(reply)

    assert config["address"] == 0x0037
    assert config["network_id"] == 0x30
    assert config["channel"] == 0x12


def test_a_garbled_config_reply_returns_none_rather_than_raising():
    for reply in [b"", b"\x00", b"\xc1\x00", b"junk", None]:
        assert parse_e22_config(reply) is None


def test_a_mismatched_module_is_reported_field_by_field():
    config = parse_e22_config(
        bytes([0xC1, 0x00, 0x07, 0x00, 0x37, 0x30, 0x62, 0x00, 0x12, 0x43])
    )

    assert compare_to_assignment(config, 0x37, 0x30, 0x12) == []

    problems = compare_to_assignment(config, 0x55, 0x30, 0x12)
    assert len(problems) == 1
    assert "address" in problems[0]


def test_no_readable_config_is_itself_a_problem():
    assert compare_to_assignment(None, 1, 2, 3) == [
        "no readable configuration returned by the module"
    ]


def test_writing_module_config_requires_an_explicit_opt_in():
    """The register map is unverified, so writing is deliberately awkward."""
    with pytest.raises(RuntimeError) as error:
        build_e22_config(0x37, 0x30, 0x12)

    assert "allow_write" in str(error.value)


def test_a_write_frame_can_be_built_when_asked_for_explicitly():
    frame = build_e22_config(0x0037, 0x30, 0x12, allow_write=True)

    assert frame[0] == 0xC0
    assert frame[3] == 0x00
    assert frame[4] == 0x37
    assert frame[5] == 0x30
    assert frame[7] == 0x12


def test_a_write_frame_refuses_impossible_settings():
    with pytest.raises(ValueError):
        build_e22_config(1, 1, 999, allow_write=True)
    with pytest.raises(ValueError):
        build_e22_config(1, 1, 1, power_dbm=99, allow_write=True)


# -------------------------------------------------------------------- factory


def test_the_factory_builds_a_serial_source():
    for kind in ["serial", "lora_serial", "xbee_serial", "gcu_serial"]:
        source = create_source(kind, port="/dev/fake", connect=lambda: FakeConnection())
        assert isinstance(source, SerialTelemetrySource)


def test_the_factory_still_rejects_nonsense():
    with pytest.raises(ValueError):
        create_source("carrier_pigeon")


def test_pyserial_is_only_needed_for_the_hardware_path():
    """Everything except a real port must work without pyserial installed."""
    source = SerialTelemetrySource("/dev/fake", connect=lambda: FakeConnection())
    source.start(now=0.0)

    assert source.connected is True
