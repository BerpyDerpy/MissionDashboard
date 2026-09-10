"""Tests for the telemetry source interface, the simulator and CSV replay.

Every test drives an injected clock rather than sleeping, so a two minute flight
runs in milliseconds and the results are identical on every machine.
"""

import pytest

from groundstation.packet import STATE_NAMES, Severity, decode
from groundstation.sources import (
    PathFaults,
    ReplaySource,
    SimulatedFlight,
    SimulatedPath,
    TelemetrySource,
    create_source,
)

TICK = 0.1


def build(pad_hold_s=3.0, seed=3, start_telemetry=True, **options):
    """A running simulator with telemetry already cleared to transmit."""
    flight = SimulatedFlight(seed=seed, pad_hold_s=pad_hold_s, **options)
    path = SimulatedPath(flight, "LORA", seed=seed)
    path.start(now=0.0)
    if start_telemetry:
        path.send_command("CMD,START_TELEM\r\n")
    return flight, path


def run(paths, until, start=0.0):
    """Drive the clock and collect every frame each path receives."""
    if isinstance(paths, TelemetrySource):
        paths = [paths]
    collected = {p.path_id: [] for p in paths}
    now = start
    while now < until:
        now += TICK
        for path in paths:
            collected[path.path_id].extend(path.poll(now=now))
    return collected


def fly(flight, path, limit=400.0):
    """Run until impact and return every decoded packet."""
    packets = []
    now = 0.0
    while now < limit and flight.impact_at is None:
        now += TICK
        for frame in path.poll(now=now):
            result = decode(frame.line, expected_team_id="055", require_crc=True)
            if result.usable:
                packets.append(result.packet)
    return packets


# ------------------------------------------------------------------ interface


def test_base_source_is_receive_only_by_default():
    source = TelemetrySource("TEST")

    assert source.can_transmit is False
    assert source.send_command("CMD,START_TELEM") is False
    assert source.is_running is False


def test_base_source_requires_poll_to_be_implemented():
    with pytest.raises(NotImplementedError):
        TelemetrySource("TEST").poll()


def test_stopping_a_source_that_never_started_is_safe():
    source = TelemetrySource("TEST")
    source.stop()
    source.stop()

    assert source.is_running is False


def test_frames_carry_the_path_that_delivered_them():
    _, path = build()
    frames = run(path, until=6.0)["LORA"]

    assert frames
    assert all(f.path_id == "LORA" for f in frames)
    assert all(isinstance(f.line, str) for f in frames)


# ------------------------------------------------------------------ simulator


def test_a_clean_flight_produces_only_valid_packets():
    flight, path = build()
    now = 0.0
    checked = 0
    while now < 400.0 and flight.impact_at is None:
        now += TICK
        for frame in path.poll(now=now):
            result = decode(frame.line, expected_team_id="055", require_crc=True)
            assert result.severity == Severity.OK, result.reasons()
            assert result.crc_verified
            checked += 1

    assert checked > 1000


def test_flight_passes_through_all_eight_states():
    flight, path = build()
    packets = fly(flight, path)

    seen = {p.fsw_state for p in packets}
    assert seen == set(STATE_NAMES)


def test_state_never_goes_backwards():
    flight, path = build()
    packets = fly(flight, path)

    states = [p.fsw_state for p in packets]
    assert states == sorted(states)


def test_packet_count_increments_by_one():
    flight, path = build()
    packets = fly(flight, path)

    counts = [p.packet_count for p in packets]
    assert counts == list(range(1, len(counts) + 1))


def test_sampling_rate_is_ten_hertz():
    _, path = build()
    run(path, until=5.0)

    # A clean ten second window, away from the start, must hold exactly 100
    # packets. Anything else means the tick clock is drifting.
    frames = run(path, until=15.0, start=5.0)["LORA"]

    assert len(frames) == 100


def test_flight_profile_is_physically_sensible():
    flight, path = build()
    packets = fly(flight, path)

    assert 800.0 < flight.apogee_m < 1600.0
    assert 60.0 < flight.impact_at < 200.0

    apogee = max(p.altitude for p in packets)
    assert abs(apogee - flight.apogee_m) < 5.0

    on_pad = [p for p in packets if p.fsw_state == 2]
    assert all(abs(p.altitude) < 10.0 for p in on_pad)


def test_optional_data_carries_attitude_and_extras():
    _, path = build()
    frames = run(path, until=6.0)["LORA"]
    packet = decode(frames[-1].line).packet

    assert packet.pitch is not None
    assert packet.roll is not None
    assert packet.yaw is not None
    assert "KALT" in packet.optional
    assert "VEL" in packet.optional


# ------------------------------------------------------------------- commands


def test_no_telemetry_before_start_telem():
    _, path = build(start_telemetry=False)
    frames = run(path, until=6.0)["LORA"]

    assert frames == []


def test_telemetry_begins_only_after_start_telem():
    _, path = build(start_telemetry=False)

    assert run(path, until=4.0, start=0.0)["LORA"] == []

    path.send_command("CMD,START_TELEM\r\n")
    assert run(path, until=8.0, start=4.0)["LORA"]


def test_rocket_telem_off_stops_the_stream_and_on_resumes_it():
    _, path = build()
    assert run(path, until=6.0)["LORA"]

    path.send_command("CMD,ROCKET_TELEM,OFF")
    assert run(path, until=9.0, start=6.0)["LORA"] == []

    path.send_command("CMD,ROCKET_TELEM,ON")
    assert run(path, until=12.0, start=9.0)["LORA"]


def test_zero_baro_removes_the_altitude_offset():
    flight, path = build()
    run(path, until=6.0)
    assert abs(flight.baro_offset_m) > 0.0

    path.send_command("CMD,ZERO_BARO")
    frames = run(path, until=8.0, start=6.0)["LORA"]
    altitudes = [decode(f.line).packet.altitude for f in frames]

    assert flight.baro_offset_m == 0.0
    assert all(abs(a) < 2.0 for a in altitudes)


def test_zero_accel_removes_the_accelerometer_offsets():
    flight, path = build()
    path.send_command("CMD,ZERO_ACCEL")

    assert flight.accel_offset == [0.0, 0.0, 0.0]


def test_can7u_telem_toggle_shows_up_in_optional_data():
    _, path = build()
    path.send_command("CMD,CAN7U_TELEM,ON")
    frames = run(path, until=7.0)["LORA"]

    assert decode(frames[-1].line).packet.optional.get("CAN7U") == "ON"


def test_a_command_the_vehicle_does_not_know_is_still_transmitted():
    """Transmitting and being understood are different things.

    The path reports that the bytes went out. The flight software separately
    reports that it did not recognise them. Reporting a transmit failure for an
    unimplemented feature would send an operator hunting a radio fault that
    does not exist.
    """
    flight, path = build()

    assert path.send_command("CMD,LAUNCH_NOW") is True
    assert path.send_command("CMD,ROCKET_TELEM,MAYBE") is True
    assert path.send_command("hello") is True

    assert len(flight.unknown_commands) == 3
    assert flight.send_command("CMD,LAUNCH_NOW") is False


def test_a_stopped_path_will_not_transmit():
    _, path = build()
    path.stop()

    assert path.send_command("CMD,ZERO_BARO") is False


# --------------------------------------------------------------------- faults


def test_drop_burst_loses_exactly_that_many_packets():
    _, path = build()
    run(path, until=6.0)

    # Two windows of the same length, so the counts are directly comparable.
    baseline = len(run(path, until=16.0, start=6.0)["LORA"])
    path.faults.drop_burst(10)
    after = len(run(path, until=26.0, start=16.0)["LORA"])

    assert after == baseline - 10


def test_a_frozen_path_delivers_nothing_while_the_flight_continues():
    flight, path = build()
    run(path, until=6.0)

    path.faults.freeze()
    assert run(path, until=20.0, start=6.0)["LORA"] == []
    assert flight.sim_time > 19.0

    path.faults.thaw()
    assert run(path, until=23.0, start=20.0)["LORA"]


def test_injected_corruption_is_caught_by_the_codec():
    _, path = build()
    path.faults.inject_corrupt(5)
    frames = run(path, until=6.0)["LORA"]

    severities = [decode(f.line, require_crc=True).severity for f in frames]
    assert Severity.OK in severities
    assert any(s != Severity.OK for s in severities)


def test_injected_bad_crc_is_rejected():
    _, path = build()
    run(path, until=6.0)

    path.faults.inject_bad_crc(3)
    frames = run(path, until=7.0, start=6.0)["LORA"]
    results = [decode(f.line) for f in frames]
    rejected = [r for r in results if r.severity == Severity.REJECT]

    assert len(rejected) == 3
    assert all(any("CRC mismatch" in x for x in r.reasons()) for r in rejected)


def test_dropout_probability_thins_the_stream():
    _, path = build()
    path.faults.dropout_probability = 0.5
    frames = run(path, until=30.0)["LORA"]

    assert 100 < len(frames) < 200


# ------------------------------------------------- redundant paths, one flight


def test_two_paths_carry_the_same_packets():
    flight = SimulatedFlight(seed=5, pad_hold_s=3.0)
    lora = SimulatedPath(flight, "LORA", seed=11)
    xbee = SimulatedPath(flight, "XBEE", seed=12)
    lora.start(now=0.0)
    xbee.start(now=0.0)
    lora.send_command("CMD,START_TELEM")

    frames = run([lora, xbee], until=8.0)

    assert [f.line for f in frames["LORA"]] == [f.line for f in frames["XBEE"]]


def test_paths_fail_independently_and_together_lose_nothing():
    """The reason Link 1 has two radios: a gap on one is covered by the other."""
    flight = SimulatedFlight(seed=5, pad_hold_s=3.0)
    lora = SimulatedPath(flight, "LORA", seed=11)
    xbee = SimulatedPath(flight, "XBEE", seed=12)
    lora.start(now=0.0)
    xbee.start(now=0.0)
    lora.send_command("CMD,START_TELEM")

    run([lora, xbee], until=6.0)

    lora.faults.drop_burst(15)
    xbee.faults.inject_bad_crc(4)
    frames = run([lora, xbee], until=20.0, start=6.0)

    def good_counts(path_id):
        found = set()
        for frame in frames[path_id]:
            result = decode(frame.line)
            if result.usable:
                found.add(result.packet.packet_count)
        return found

    on_lora = good_counts("LORA")
    on_xbee = good_counts("XBEE")

    assert on_lora != on_xbee
    covered = on_lora | on_xbee
    assert covered == set(range(min(covered), max(covered) + 1))


def test_a_stopped_path_stops_receiving_while_the_other_continues():
    flight = SimulatedFlight(seed=5, pad_hold_s=3.0)
    lora = SimulatedPath(flight, "LORA", seed=11)
    xbee = SimulatedPath(flight, "XBEE", seed=12)
    lora.start(now=0.0)
    xbee.start(now=0.0)
    lora.send_command("CMD,START_TELEM")
    run([lora, xbee], until=6.0)

    lora.stop()
    frames = run([lora, xbee], until=10.0, start=6.0)

    assert frames["LORA"] == []
    assert frames["XBEE"]


def test_a_clock_jump_does_not_generate_a_lifetime_of_packets():
    """A suspended host waking up must not freeze the display catching up."""
    flight, path = build()
    run(path, until=5.0)

    # Fifty years later, as happens when an injected clock meets a wall clock,
    # or when a laptop lid opens.
    frames = path.poll(now=1.6e9)

    assert len(frames) < 200
    assert flight.clock_jumps == 1

    # And it keeps running normally from there.
    assert path.poll(now=1.6e9 + 1.0)


def test_faults_are_reproducible_for_a_given_seed():
    def once():
        flight = SimulatedFlight(seed=5, pad_hold_s=3.0)
        path = SimulatedPath(flight, "P", faults=PathFaults(seed=99))
        path.start(now=0.0)
        path.send_command("CMD,START_TELEM")
        path.faults.dropout_probability = 0.3
        return [f.line for f in run(path, until=20.0)["P"]]

    assert once() == once()


# --------------------------------------------------------------------- replay


def record(tmp_path, until=25.0, with_header=True):
    from groundstation.packet import CSV_HEADER

    _, path = build()
    frames = run(path, until=until)["LORA"]
    target = tmp_path / "Flight_055.csv"
    lines = [CSV_HEADER] if with_header else []
    lines.extend(f.line for f in frames)
    target.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return target, [f.line for f in frames]


def test_replay_returns_the_recorded_rows_unchanged(tmp_path):
    target, original = record(tmp_path)

    source = ReplaySource(str(target), path_id="REPLAY")
    source.start(now=0.0)
    replayed = [f.line for f in run(source, until=40.0)["REPLAY"]]

    assert replayed == original


def test_replay_skips_the_header(tmp_path):
    target, original = record(tmp_path, with_header=True)

    source = ReplaySource(str(target))
    source.start(now=0.0)
    frames = run(source, until=40.0)["REPLAY"]

    assert len(frames) == len(original)
    assert not frames[0].line.startswith("TEAM_ID")


def test_replay_preserves_corrupt_rows_verbatim(tmp_path):
    target = tmp_path / "damaged.csv"
    rows = [
        "055,0.1,1,0.00,955.00,25.0,11.9,09:41:00,17.385,78.486,540.0,11,0,0,9.8,0,2,PITCH:0.0",
        "055,0.2,2,GARBAGE,,,,,,,,,,,,,2,",
        "not a telemetry row at all",
    ]
    target.write_text("\n".join(rows) + "\n", encoding="utf-8")

    source = ReplaySource(str(target))
    source.start(now=0.0)
    replayed = [f.line for f in run(source, until=5.0)["REPLAY"]]

    assert replayed == rows
    assert decode(replayed[2]).severity == Severity.REJECT


def test_replay_paces_itself_from_the_timestamp_column(tmp_path):
    target, original = record(tmp_path, until=15.0)

    source = ReplaySource(str(target))
    source.start(now=0.0)
    early = run(source, until=5.0)["REPLAY"]

    assert 0 < len(early) < len(original)


def test_replay_reports_when_it_is_finished(tmp_path):
    target, original = record(tmp_path, until=12.0)

    source = ReplaySource(str(target))
    source.start(now=0.0)
    assert source.finished is False

    run(source, until=60.0)
    assert source.finished is True


def test_replay_can_loop(tmp_path):
    target, original = record(tmp_path, until=12.0)

    source = ReplaySource(str(target), loop=True)
    source.start(now=0.0)
    frames = run(source, until=60.0)["REPLAY"]

    assert len(frames) > len(original)
    assert source.finished is False


def test_replay_cannot_transmit(tmp_path):
    target, _ = record(tmp_path, until=8.0)

    source = ReplaySource(str(target))
    source.start(now=0.0)

    assert source.can_transmit is False
    assert source.send_command("CMD,START_TELEM") is False


# -------------------------------------------------------------------- factory


def test_factory_builds_a_simulator():
    source = create_source("simulator", path_id="LORA")

    assert isinstance(source, SimulatedPath)
    assert source.path_id == "LORA"


def test_factory_builds_a_replay(tmp_path):
    target, _ = record(tmp_path, until=8.0)
    source = create_source("replay", path=str(target))

    assert isinstance(source, ReplaySource)


def test_factory_rejects_an_unknown_kind():
    with pytest.raises(ValueError):
        create_source("radio_telepathy")


def test_the_factory_needs_a_port_for_a_hardware_source():
    """The hardware path exists now. It just will not guess which port."""
    with pytest.raises(TypeError):
        create_source("lora_serial")
