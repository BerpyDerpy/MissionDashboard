"""Tests for the ground station core.

The ones that matter most are the fail safety tests near the bottom: stale data
must never look current, a link 1 failure must never be reported as a link 3
failure, and no single malformed packet may reach the history or the log.
"""

import pytest

from groundstation.core import (
    DISABLED,
    LINK1,
    LINK2,
    LINK3,
    LOST,
    NO_DATA,
    NOMINAL,
    STALE,
    GroundLogger,
    GroundStation,
    History,
    LinkAggregator,
    LinkMonitor,
    MissionState,
)
from groundstation.core.aggregator import ACCEPTED, DUPLICATE, REJECTED
from groundstation.core.commands import (
    ACKED,
    EXPLICIT,
    FAILED,
    INFERRED,
    PENDING,
    TIMEOUT,
    UNCONFIRMABLE,
)
from groundstation.packet import CSV_HEADER, FIELD_COUNT, Severity, decode, encode
from groundstation.sources import RawFrame, SimulatedFlight, SimulatedPath
from groundstation.sources.base import TelemetrySource

from tests.test_packet import make_packet

TICK = 0.1


def frame(line, at, path_id="LORA"):
    return RawFrame(line, at, path_id)


def sim_line(count=1, state=3, timestamp=1.0, **overrides):
    packet = make_packet(packet_count=count, fsw_state=state, timestamp=timestamp)
    for name, value in overrides.items():
        setattr(packet, name, value)
    return encode(packet, with_crc=True)


def build_station(tmp_path, paths=("LORA", "XBEE"), seed=5, **options):
    station = GroundStation(
        team_id="055", log_directory=str(tmp_path), require_crc=True, **options
    )
    flight = SimulatedFlight(seed=seed, pad_hold_s=3.0)
    for index, path_id in enumerate(paths):
        station.add_source(SimulatedPath(flight, path_id, seed=11 + index), LINK1)
    station.start(now=0.0)
    # The uplink starts inhibited by design. Our slot has been called.
    station.enable_transmit(now=0.0)
    return station, flight


def run_station(station, until, start=0.0, hooks=None):
    now = start
    while now < until:
        now += TICK
        if hooks:
            for at, action in hooks:
                if abs(now - at) < TICK / 2:
                    action(station)
        station.poll(now=now)
    return now


# ---------------------------------------------------------------- link health


def test_path_goes_nominal_then_stale_then_lost():
    monitor = LinkMonitor()
    monitor.add_link(LINK1, "rocket")
    path = monitor.add_path(LINK1, "LORA")

    assert path.status(now=0.0) == NO_DATA

    path.record_frame(10.0)
    assert path.status(now=10.0) == NOMINAL
    assert path.status(now=10.9) == NOMINAL
    assert path.status(now=11.5) == STALE
    assert path.status(now=13.5) == LOST


def test_status_is_derived_from_now_not_from_the_last_update():
    """A frozen process must report LOST when it wakes up, not stale NOMINAL."""
    monitor = LinkMonitor()
    monitor.add_link(LINK1, "rocket")
    path = monitor.add_path(LINK1, "LORA")
    path.record_frame(10.0)

    assert path.status(now=10.1) == NOMINAL
    # No further updates at all, just a later clock reading.
    assert path.status(now=60.0) == LOST


def test_link_status_and_data_status_can_disagree():
    """Frames arriving while none of them decode: RF alive, telemetry dead."""
    monitor = LinkMonitor()
    monitor.add_link(LINK1, "rocket")
    path = monitor.add_path(LINK1, "LORA")

    for at in [10.0, 10.1, 10.2]:
        path.record_frame(at)
        path.record_result(usable=False)

    assert path.status(now=10.2) == NOMINAL
    assert path.data_status(now=10.2) == NO_DATA


def test_disabled_is_not_the_same_as_lost():
    monitor = LinkMonitor()
    monitor.add_link(LINK2, "can7u")
    path = monitor.add_path(LINK2, "CAN7U")
    path.enabled = False

    assert path.status(now=100.0) == DISABLED
    assert monitor.links[LINK2].status(now=100.0) == DISABLED


def test_link_is_healthy_while_any_path_is_healthy():
    monitor = LinkMonitor()
    link = monitor.add_link(LINK1, "rocket")
    lora = monitor.add_path(LINK1, "LORA")
    xbee = monitor.add_path(LINK1, "XBEE")

    lora.record_frame(10.0)
    xbee.record_frame(10.0)
    assert link.status(now=10.0) == NOMINAL

    xbee.record_frame(20.0)
    assert lora.status(now=20.0) == LOST
    assert xbee.status(now=20.0) == NOMINAL
    assert link.status(now=20.0) == NOMINAL


def test_a_link_reports_when_one_path_is_carrying_it_alone():
    monitor = LinkMonitor()
    link = monitor.add_link(LINK1, "rocket")
    lora = monitor.add_path(LINK1, "LORA")
    xbee = monitor.add_path(LINK1, "XBEE")

    for path in (lora, xbee):
        path.record_frame(10.0)
        path.record_result(usable=True, at=10.0)
    assert link.carrying_alone(now=10.0) is None

    xbee.record_frame(20.0)
    xbee.record_result(usable=True, at=20.0)
    assert link.carrying_alone(now=20.0) == "XBEE"


def test_links_are_reported_independently():
    monitor = LinkMonitor()
    for link_id, name in [(LINK1, "rocket"), (LINK2, "can7u"), (LINK3, "gcu")]:
        monitor.add_link(link_id, name)
    monitor.add_path(LINK1, "LORA")
    monitor.add_path(LINK3, "GCU")

    monitor.path("GCU").record_frame(10.0)
    snapshot = monitor.snapshot(now=10.0)

    assert snapshot[LINK1]["status"] == NO_DATA
    assert snapshot[LINK3]["status"] == NOMINAL
    assert snapshot[LINK2]["status"] == NO_DATA


def test_rate_is_measured_over_a_moving_window():
    monitor = LinkMonitor()
    monitor.add_link(LINK1, "rocket")
    path = monitor.add_path(LINK1, "LORA")

    for index in range(50):
        at = index * 0.1
        path.record_frame(at)
        path.record_result(usable=True, at=at)

    assert 9.0 <= path.rate(now=5.0) <= 10.0


# ----------------------------------------------------------------- aggregator


def test_the_same_packet_on_two_paths_is_accepted_once():
    aggregator = LinkAggregator(LINK1)
    line = sim_line(count=7)

    first = aggregator.ingest(frame(line, 1.0, "LORA"))
    second = aggregator.ingest(frame(line, 1.02, "XBEE"))

    assert first.outcome == ACCEPTED
    assert second.outcome == DUPLICATE
    assert aggregator.accepted == 1
    assert aggregator.duplicates == 1


def test_a_corrupt_copy_is_recovered_from_the_other_path():
    """The reason redundancy is error correction and not just uptime."""
    aggregator = LinkAggregator(LINK1)
    good = sim_line(count=7)
    damaged = good.replace("1204.55", "1204.66")  # breaks the CRC

    first = aggregator.ingest(frame(damaged, 1.0, "LORA"))
    second = aggregator.ingest(frame(good, 1.02, "XBEE"))

    assert first.outcome == REJECTED
    assert second.outcome == ACCEPTED
    assert second.packet.packet_count == 7
    assert aggregator.missing_count == 0


def test_a_rejected_packet_never_counts_as_seen():
    aggregator = LinkAggregator(LINK1)
    aggregator.ingest(frame("total garbage", 1.0, "LORA"))

    assert aggregator.rejected == 1
    assert aggregator.accepted == 0
    assert aggregator.highest_count is None


def test_gaps_are_detected_and_measured():
    aggregator = LinkAggregator(LINK1)
    aggregator.ingest(frame(sim_line(count=10), 1.0))
    result = aggregator.ingest(frame(sim_line(count=15), 2.0))

    assert result.gap == (11, 14)
    assert aggregator.missing_count == 4


def test_a_flight_computer_restart_is_not_read_as_duplicates():
    aggregator = LinkAggregator(LINK1)
    for count in range(1, 101):
        aggregator.ingest(frame(sim_line(count=count), count * 0.1))

    result = aggregator.ingest(frame(sim_line(count=1), 20.0))

    assert result.restart is True
    assert result.outcome == ACCEPTED
    assert aggregator.restarts == 1


def test_dedup_memory_is_bounded():
    aggregator = LinkAggregator(LINK1, dedup_window=10)
    for count in range(1, 60):
        aggregator.ingest(frame(sim_line(count=count), count * 0.1))

    assert len(aggregator._seen) <= 10


def test_team_id_and_crc_settings_reach_the_decoder():
    aggregator = LinkAggregator(LINK1, expected_team_id="055", require_crc=True)
    result = aggregator.ingest(frame(sim_line(count=1), 1.0))

    assert result.outcome == ACCEPTED
    assert result.decoded.crc_verified


# --------------------------------------------------------------- mission state


def test_state_is_mirrored_from_the_packet():
    mission = MissionState()
    mission.observe(make_packet(fsw_state=2), 10.0)

    assert mission.current == 2
    assert mission.name == "LAUNCH_PAD"


def test_a_transition_is_recorded_once():
    mission = MissionState()
    assert mission.observe(make_packet(fsw_state=2), 10.0) is not None
    assert mission.observe(make_packet(fsw_state=2), 10.1) is None
    assert mission.observe(make_packet(fsw_state=3), 10.2) is not None
    assert len(mission.transitions) == 2


def test_a_skipped_state_is_information_not_an_anomaly():
    mission = MissionState()
    mission.observe(make_packet(fsw_state=3), 10.0)
    transition = mission.observe(make_packet(fsw_state=5), 14.0)

    assert transition.skipped == [4]
    assert transition.regression is False
    assert mission.anomalies == []
    assert "link loss likely" in str(transition)


def test_a_regression_is_an_anomaly():
    mission = MissionState()
    mission.observe(make_packet(fsw_state=5), 10.0)
    transition = mission.observe(make_packet(fsw_state=2), 11.0)

    assert transition.regression is True
    assert len(mission.anomalies) == 1
    assert "REGRESSION" in str(transition)
    assert mission.highest_reached == 5


def test_state_stops_being_confirmed_once_it_goes_stale():
    mission = MissionState()
    mission.observe(make_packet(fsw_state=3), 10.0)

    assert mission.is_confirmed(now=10.5, stale_after=1.0) is True
    assert mission.is_confirmed(now=12.0, stale_after=1.0) is False


def test_state_with_no_data_is_never_confirmed():
    mission = MissionState()

    assert mission.name == "NO DATA"
    assert mission.is_confirmed(now=0.0) is False


# --------------------------------------------------------------------- history


def test_history_is_bounded():
    history = History(capacity=10)
    for count in range(50):
        history.append(make_packet(packet_count=count), count * 0.1)

    assert len(history) == 10
    assert history.total_accepted == 50


def test_history_tracks_peak_altitude():
    history = History()
    for altitude in [10.0, 950.0, 1204.0, 800.0]:
        history.append(make_packet(altitude=altitude), 1.0)

    assert history.max_altitude == 1204.0


def test_series_skips_missing_values_without_shifting_others():
    history = History()
    history.append(make_packet(timestamp=1.0, altitude=100.0), 1.0)
    history.append(make_packet(timestamp=2.0, altitude=None), 2.0)
    history.append(make_packet(timestamp=3.0, altitude=300.0), 3.0)

    assert history.series("altitude") == [(1.0, 100.0), (3.0, 300.0)]


def test_a_packet_with_missing_fields_does_not_break_history():
    history = History()
    history.append(make_packet(altitude=None, pressure=None, gnss_sats=None), 1.0)

    assert len(history) == 1
    assert history.max_altitude is None
    assert history.series("pressure") == []


# ---------------------------------------------------------------------- logger


def test_nothing_is_written_before_clearance(tmp_path):
    logger = GroundLogger(str(tmp_path), "055")

    assert logger.log_packet("row", make_packet(), "LORA", Severity.OK, 1.0) is False
    assert logger.refused_writes == 1
    assert not (tmp_path / "Flight_055.csv").exists()


def test_arming_creates_the_three_logs(tmp_path):
    logger = GroundLogger(str(tmp_path), "055")
    logger.arm(now=1.0)

    assert (tmp_path / "Flight_055.csv").exists()
    assert (tmp_path / "Flight_055_ground.csv").exists()
    assert (tmp_path / "Flight_055_events.log").exists()
    logger.close()


def test_rows_are_written_exactly_as_received(tmp_path):
    logger = GroundLogger(str(tmp_path), "055")
    logger.arm(now=1.0)
    raw = sim_line(count=4)
    logger.log_packet(raw, decode(raw).packet, "LORA", Severity.OK, 1.0)
    logger.close()

    rows = (tmp_path / "Flight_055.csv").read_text().strip().split("\n")
    assert rows[0] == CSV_HEADER
    assert rows[1] == raw


def test_the_competition_log_has_no_extra_columns(tmp_path):
    logger = GroundLogger(str(tmp_path), "055")
    logger.arm(now=1.0)
    for count in range(1, 6):
        raw = sim_line(count=count)
        logger.log_packet(raw, decode(raw).packet, "LORA", Severity.OK, count * 0.1)
    logger.close()

    rows = (tmp_path / "Flight_055.csv").read_text().strip().split("\n")
    for row in rows:
        assert len(row.split(",")) == FIELD_COUNT


def test_provenance_goes_to_the_sidecar_not_the_flight_log(tmp_path):
    logger = GroundLogger(str(tmp_path), "055")
    logger.arm(now=1.0)
    raw = sim_line(count=4)
    logger.log_packet(raw, decode(raw).packet, "XBEE", Severity.OK, 1.0)
    logger.close()

    assert "XBEE" not in (tmp_path / "Flight_055.csv").read_text()
    ground = (tmp_path / "Flight_055_ground.csv").read_text()
    assert "XBEE" in ground
    assert "4" in ground


def test_rejected_rows_are_kept_out_of_the_flight_log(tmp_path):
    logger = GroundLogger(str(tmp_path), "055")
    logger.arm(now=1.0)
    logger.log_rejected("garbage row", ["bad checksum"], "LORA", 1.0)
    logger.close()

    assert (tmp_path / "Flight_055.csv").read_text().strip() == CSV_HEADER
    events = (tmp_path / "Flight_055_events.log").read_text()
    assert "garbage row" in events
    assert "REJECTED" in events


def test_gaps_are_recorded_as_events(tmp_path):
    logger = GroundLogger(str(tmp_path), "055")
    logger.arm(now=1.0)
    logger.log_gap(11, 14, 2.0)
    logger.close()

    assert logger.packets_missing == 4
    assert "GAP" in (tmp_path / "Flight_055_events.log").read_text()


def test_the_log_never_claims_to_be_authoritative(tmp_path):
    logger = GroundLogger(str(tmp_path), "055")

    assert logger.snapshot()["authoritative"] is False


# --------------------------------------------------------------------- commands


class Deaf(TelemetrySource):
    """A path that receives but cannot transmit."""

    def poll(self, now=None):
        return []


class Broken(TelemetrySource):
    def poll(self, now=None):
        return []

    @property
    def can_transmit(self):
        return True

    def send_command(self, text):
        raise IOError("serial port disappeared")


def test_a_command_with_no_transmitter_fails_loudly(tmp_path):
    station = GroundStation(team_id="055", log_directory=str(tmp_path))
    station.enable_transmit(now=0.0)
    station.add_source(Deaf("LORA"), LINK1)

    record = station.send("ZERO_BARO", now=1.0)

    assert record.status == FAILED
    assert "no transmitting path" in record.detail


def test_a_transmitter_that_throws_is_reported_not_raised(tmp_path):
    station = GroundStation(team_id="055", log_directory=str(tmp_path))
    station.enable_transmit(now=0.0)
    station.add_source(Broken("LORA"), LINK1)

    record = station.send("ZERO_BARO", now=1.0)

    assert record.status == FAILED
    assert "serial port disappeared" in record.detail


def test_start_telem_is_confirmed_by_telemetry_arriving(tmp_path):
    station, _ = build_station(tmp_path)
    record = station.send("START_TELEM", now=0.0)

    assert record.status == PENDING
    run_station(station, until=2.0)

    assert record.status == ACKED
    assert record.confirmation == INFERRED


def test_an_explicit_ack_beats_an_inferred_one(tmp_path):
    station, _ = build_station(tmp_path, paths=("LORA",))
    record = station.send("ZERO_ACCEL", now=0.0)
    packet = make_packet()
    packet.optional = {"ACK": "ZERO_ACCEL"}

    station.commands.observe_ack(packet, now=0.5)

    assert record.status == ACKED
    assert record.confirmation == EXPLICIT


def test_a_command_that_is_never_confirmed_times_out(tmp_path):
    station, _ = build_station(tmp_path, paths=("LORA",))
    record = station.send("ZERO_ACCEL", now=0.0)

    station.commands.tick(now=10.0)

    assert record.status == TIMEOUT


def test_commands_that_cannot_be_verified_say_so(tmp_path):
    """Telemetry OFF succeeding and the link dying look identical."""
    station, _ = build_station(tmp_path, paths=("LORA",))
    record = station.send("ROCKET_TELEM_OFF", now=0.0)

    assert record.status == UNCONFIRMABLE
    assert record.status != ACKED
    assert "cannot be verified" in record.detail


def test_an_unknown_command_raises(tmp_path):
    station = GroundStation(team_id="055", log_directory=str(tmp_path))
    station.enable_transmit(now=0.0)

    with pytest.raises(KeyError):
        station.send("SELF_DESTRUCT")


def test_the_ground_log_opens_only_on_start_telem(tmp_path):
    station, _ = build_station(tmp_path)

    run_station(station, until=2.0)
    assert station.logger.armed is False
    assert not (tmp_path / "Flight_055.csv").exists()

    station.send("START_TELEM", now=2.0)
    assert station.logger.armed is True


# -------------------------------------------------------- end to end fail safety


def test_redundancy_covers_a_dropout_with_no_missing_packets(tmp_path):
    station, flight = build_station(tmp_path)
    station.send("START_TELEM", now=0.0)

    run_station(
        station,
        until=60.0,
        hooks=[
            (20.0, lambda s: s.sources["LORA"].faults.drop_burst(40)),
            (30.0, lambda s: s.sources["XBEE"].faults.inject_bad_crc(6)),
        ],
    )

    aggregate = station.aggregators[LINK1].snapshot()
    assert aggregate["missing"] == 0
    assert aggregate["gaps"] == 0
    assert aggregate["duplicates"] > 0
    assert station.monitor.path("XBEE").rejected == 6


def test_losing_both_paths_makes_telemetry_visibly_not_current(tmp_path):
    station, _ = build_station(tmp_path)
    station.send("START_TELEM", now=0.0)
    run_station(station, until=20.0)

    assert station.snapshot(now=20.0)["telemetry"]["current"] is True

    station.sources["LORA"].faults.freeze()
    station.sources["XBEE"].faults.freeze()
    run_station(station, until=25.0, start=20.0)

    snapshot = station.snapshot(now=25.0)
    assert snapshot["telemetry"]["current"] is False
    assert snapshot["links"][LINK1]["status"] == LOST
    assert snapshot["mission"]["confirmed"] is False


def test_a_link_one_failure_is_not_reported_as_a_link_three_failure(tmp_path):
    station, flight = build_station(tmp_path, paths=("LORA",))
    gcu = SimulatedPath(SimulatedFlight(seed=9, require_start_telem=False), "GCU")
    station.add_source(gcu, LINK3)
    station.start(now=0.0)
    station.send("START_TELEM", now=0.0)
    run_station(station, until=20.0)

    station.sources["LORA"].faults.freeze()
    run_station(station, until=25.0, start=20.0)

    links = station.snapshot(now=25.0)["links"]
    assert links[LINK1]["status"] == LOST
    assert links[LINK3]["status"] == NOMINAL


def test_only_link_one_drives_the_rocket_state(tmp_path):
    """Link 3 is a different vehicle and must not touch the rocket's state.

    Feeding every link into the state mirror made the displayed state flip
    between two vehicles, and let link 3 traffic keep the rocket's state looking
    freshly confirmed after link 1 had already died.
    """
    station, _ = build_station(tmp_path, paths=("LORA",))
    gcu_flight = SimulatedFlight(seed=9, require_start_telem=False, auto_launch=False)
    station.add_source(SimulatedPath(gcu_flight, "GCU"), LINK3)
    station.start(now=0.0)
    station.send("START_TELEM", now=0.0)
    run_station(station, until=30.0)

    # The GCU is parked on the pad while the rocket is well into its flight.
    assert gcu_flight.state == 2
    assert station.mission.current > 2
    assert station.mission.anomalies == []

    # Killing link 1 must make the state unconfirmed even though link 3 is fine.
    station.sources["LORA"].faults.freeze()
    run_station(station, until=36.0, start=30.0)

    snapshot = station.snapshot(now=36.0)
    assert snapshot["links"][LINK3]["status"] == NOMINAL
    assert snapshot["mission"]["confirmed"] is False
    assert snapshot["telemetry"]["current"] is False


def test_link_two_does_not_write_to_the_competition_log(tmp_path):
    station, _ = build_station(tmp_path, paths=("LORA",))
    station.add_source(
        SimulatedPath(SimulatedFlight(seed=21, require_start_telem=False), "CAN7U"),
        LINK2,
    )
    station.start(now=0.0)
    station.send("START_TELEM", now=0.0)
    run_station(station, until=20.0)

    assert station.aggregators[LINK2].accepted > 100
    assert station.logger.rows_written == station.aggregators[LINK1].accepted


def test_a_source_that_throws_does_not_stop_the_others(tmp_path):
    class Exploding(TelemetrySource):
        def poll(self, now=None):
            raise RuntimeError("driver fell over")

    station, _ = build_station(tmp_path, paths=("LORA",))
    station.add_source(Exploding("XBEE"), LINK1)
    station.send("START_TELEM", now=0.0)

    run_station(station, until=10.0)

    assert station.source_faults
    assert station.snapshot(now=10.0)["telemetry"]["packets"] > 50


def test_malformed_packets_never_reach_the_history_or_the_flight_log(tmp_path):
    station, _ = build_station(tmp_path, paths=("LORA",))
    station.send("START_TELEM", now=0.0)
    run_station(station, until=10.0)

    station.sources["LORA"].faults.inject_corrupt(20)
    run_station(station, until=25.0, start=10.0)

    counts = [p.packet_count for _, p in station.history.entries]
    assert counts == sorted(set(counts))
    assert station.aggregators[LINK1].rejected > 0

    rows = (tmp_path / "Flight_055.csv").read_text().strip().split("\n")[1:]
    for row in rows:
        assert decode(row).usable


def test_the_whole_flight_runs_clean(tmp_path):
    station, flight = build_station(tmp_path)
    station.send("START_TELEM", now=0.0)
    now = 0.0
    while now < 200.0 and flight.impact_at is None:
        now += TICK
        station.poll(now=now)

    snapshot = station.snapshot(now=now)
    assert snapshot["mission"]["name"] == "IMPACT"
    assert snapshot["mission"]["anomalies"] == []
    assert len(snapshot["mission"]["transitions"]) == 8
    assert snapshot["telemetry"]["packets"] > 1000
    assert 800.0 < snapshot["telemetry"]["max_altitude"] < 1600.0
    assert snapshot["log"]["rows_written"] == snapshot["telemetry"]["packets"]
    assert snapshot["log"]["refused_writes"] == 0
