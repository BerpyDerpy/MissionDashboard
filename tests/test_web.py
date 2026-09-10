"""Tests for the payload builder and the local web server.

The payload tests matter most: the page can only be as honest as what it is
sent, so staleness, link status and mission state must all survive the trip
through JSON intact.
"""

import json
import threading
import urllib.error
import urllib.request

import pytest

from groundstation.core import LINK1, LINK3, GroundStation
from groundstation.sources import SimulatedFlight, SimulatedPath
from groundstation.web.api import (
    MAX_CHART_POINTS,
    build_charts,
    build_payload,
    burn_summary,
    launch_timestamp,
    mission_elapsed,
    packet_to_dict,
    thin,
    thrust_series,
)
from groundstation.web.server import serve

from tests.test_packet import make_packet

TICK = 0.1


def build(tmp_path, paths=("LORA", "XBEE")):
    station = GroundStation(
        team_id="055", log_directory=str(tmp_path), require_crc=True
    )
    flight = SimulatedFlight(seed=5, pad_hold_s=3.0)
    for index, path_id in enumerate(paths):
        station.add_source(SimulatedPath(flight, path_id, seed=11 + index), LINK1)
    station.start(now=0.0)
    station.enable_transmit(now=0.0)
    station.send("START_TELEM", now=0.0)
    return station, flight


def run(station, until, start=0.0):
    now = start
    while now < until:
        now += TICK
        station.poll(now=now)
    return now


# ----------------------------------------------------------------- serialising


def test_the_whole_payload_is_json_serialisable(tmp_path):
    station, _ = build(tmp_path)
    run(station, until=30.0)

    text = json.dumps(build_payload(station, 30.0))
    restored = json.loads(text)

    assert restored["telemetry"]["packet"]["altitude"] is not None
    assert restored["mission"]["name"] == station.mission.name


def test_a_missing_packet_serialises_as_null(tmp_path):
    station, _ = build(tmp_path)
    payload = build_payload(station, 0.0)

    assert payload["telemetry"]["packet"] is None
    assert payload["telemetry"]["age"] is None
    assert payload["telemetry"]["current"] is False
    json.dumps(payload)


def test_packet_dict_carries_attitude_and_optional_keys():
    packet = make_packet()
    packet.optional = {"KALT": "1204.9", "VEL": "-25.1"}
    values = packet_to_dict(packet)

    assert values["state_name"] == "ASCENT"
    assert values["pitch"] == 2.4
    assert values["optional"]["KALT"] == "1204.9"


def test_packet_dict_of_none_is_none():
    assert packet_to_dict(None) is None


# --------------------------------------------------------------------- charts


def test_charts_have_one_entry_per_spec(tmp_path):
    station, _ = build(tmp_path)
    run(station, until=20.0)
    charts = build_charts(station.history)

    keys = [chart["key"] for chart in charts]
    assert keys == ["altitude", "thrust", "pressure", "temperature", "accel", "gyro"]

    # The two the operator is meant to look at first.
    primary = [c["key"] for c in charts if c["primary"]]
    assert primary == ["altitude", "thrust"]

    accel = [c for c in charts if c["key"] == "accel"][0]
    assert len(accel["series"]) == 3
    assert [s["label"] for s in accel["series"]] == ["X", "Y", "Z"]


def test_a_whole_flight_is_never_thinned(tmp_path):
    """A competition flight must reach the chart with every point intact."""
    station, flight = build(tmp_path)
    now = 0.0
    while now < 200.0 and flight.impact_at is None:
        now += TICK
        station.poll(now=now)

    altitude = build_charts(station.history)[0]["series"][0]["points"]
    assert len(altitude) > 1000
    assert len(altitude) <= MAX_CHART_POINTS


def test_thinning_caps_the_series_and_keeps_the_last_point():
    points = [(float(i), float(i)) for i in range(MAX_CHART_POINTS * 3)]
    reduced = thin(points)

    assert len(reduced) <= MAX_CHART_POINTS + 1
    assert reduced[-1] == points[-1]


def test_thinning_leaves_short_series_alone():
    points = [(1.0, 2.0), (2.0, 3.0)]

    assert thin(points) == points


def test_charts_cope_with_a_field_that_never_arrived(tmp_path):
    station, _ = build(tmp_path)
    station.history.append(make_packet(pressure=None, timestamp=1.0), 1.0)
    charts = build_charts(station.history)

    pressure = [c for c in charts if c["key"] == "pressure"][0]
    assert pressure["series"][0]["points"] == []
    json.dumps(charts)


# --------------------------------------------------------------------- thrust


def test_thrust_is_mass_times_axial_acceleration(tmp_path):
    from groundstation.core import History

    history = History()
    for index, accel in enumerate([9.8, 70.0, 65.0, 60.0]):
        history.append(
            make_packet(timestamp=10.0 + index * 0.1, accel_z=accel), 0.0
        )

    points = thrust_series(history, mass_kg=4.0, launch_timestamp=10.0)

    assert [round(value, 1) for _, value in points] == [39.2, 280.0, 260.0, 240.0]


def test_there_is_no_thrust_curve_before_launch(tmp_path):
    """On the pad the accelerometer reads 1 g from the rail, not from a motor.

    Plotting that would show a lit motor on an unlit vehicle.
    """
    station, _ = build(tmp_path)
    run(station, until=6.0)

    assert station.mission.current == 2
    assert launch_timestamp(station) is None
    assert thrust_series(station.history, launch_timestamp=None) == []

    chart = [c for c in build_charts(station.history) if c["key"] == "thrust"][0]
    assert chart["series"][0]["points"] == []
    assert chart["summary"]["peak_n"] is None


def test_the_thrust_curve_windows_itself_to_the_burn(tmp_path):
    """A thrust curve spread over a two minute flight is a spike, not a curve."""
    station, flight = build(tmp_path)
    now = 0.0
    while now < 200.0 and flight.impact_at is None:
        now += TICK
        station.poll(now=now)

    launched_at = launch_timestamp(station)
    points = thrust_series(station.history, launch_timestamp=launched_at, window_s=8.0)

    assert points
    span = points[-1][0] - points[0][0]
    assert span <= 9.5
    assert all(launched_at - 1.5 <= t <= launched_at + 8.5 for t, _ in points)

    # The whole flight is far longer than the window.
    assert station.history.latest.timestamp > 100.0


def test_the_burn_summary_matches_the_simulated_motor(tmp_path):
    """The simulator burns 300 N for 3 s, so about 900 Ns."""
    from groundstation.sources.simulator import BURN_TIME_S, MASS_KG, THRUST_N

    station, flight = build(tmp_path)
    now = 0.0
    while now < 60.0 and (station.mission.current or 0) < 4:
        now += TICK
        station.poll(now=now)

    launched_at = launch_timestamp(station)
    points = thrust_series(station.history, mass_kg=MASS_KG, launch_timestamp=launched_at)
    summary = burn_summary(points, launched_at)

    assert abs(summary["peak_n"] - THRUST_N) < 40.0

    # The burn duration must be right, not merely plausible. Counting the
    # pre-ignition lead in as burning previously made this read 4.0 s.
    assert abs(summary["burn_s"] - BURN_TIME_S) < 0.25

    # Neglecting drag makes the impulse read low, consistently. Assert the
    # direction and the size of that bias rather than just a loose window, so
    # a change that accidentally cancels it gets caught.
    true_impulse = THRUST_N * BURN_TIME_S
    error = (summary["impulse_ns"] - true_impulse) / true_impulse
    assert -0.15 < error < -0.02, error


def test_the_pad_baseline_is_kept_out_of_the_burn_summary():
    """One vehicle weight on the rail is positive, but it is not thrust."""
    launched_at = 10.0
    points = []
    # A second on the rail, motor unlit, reading one vehicle weight.
    for step in range(10):
        points.append((9.0 + step * 0.1, 41.0))
    # One second of burn at 300 N, sampled at the real 10 Hz.
    for step in range(11):
        points.append((10.0 + step * 0.1, 300.0))
    # Then coasting, where drag makes the trace negative.
    points.append((11.1, -20.0))

    with_pad = burn_summary(points)
    without = burn_summary(points, launched_at)

    # The burn is one second. Half a sample of overshoot at the burnout
    # crossing is inherent to trapezoidal integration and is not worth chasing.
    assert abs(without["burn_s"] - 1.0) < 0.15
    assert abs(without["impulse_ns"] - 300.0) < 20.0

    # Leaving the pad in overstates both, which is the bug this guards.
    assert with_pad["burn_s"] > without["burn_s"] + 0.9
    assert with_pad["impulse_ns"] > without["impulse_ns"] + 35.0


def test_the_burn_summary_of_nothing_is_not_a_crash():
    summary = burn_summary([])

    assert summary["peak_n"] is None
    assert summary["impulse_ns"] is None


def test_coasting_does_not_subtract_from_impulse():
    """After burnout the trace goes negative under drag. That is not thrust."""
    points = [(0.0, 0.0), (1.0, 100.0), (2.0, 0.0), (3.0, -50.0), (4.0, -50.0)]
    summary = burn_summary(points)

    assert summary["impulse_ns"] == 100.0
    assert summary["peak_n"] == 100.0


def test_vehicle_mass_scales_the_whole_curve(tmp_path):
    from groundstation.core import History

    history = History()
    history.append(make_packet(timestamp=10.0, accel_z=70.0), 0.0)

    light = thrust_series(history, mass_kg=2.0, launch_timestamp=10.0)
    heavy = thrust_series(history, mass_kg=4.0, launch_timestamp=10.0)

    assert heavy[0][1] == light[0][1] * 2


def test_the_thrust_chart_says_it_is_derived(tmp_path):
    station, flight = build(tmp_path)
    run(station, until=25.0)

    chart = [
        c
        for c in build_charts(station.history, launch_timestamp=launch_timestamp(station))
        if c["key"] == "thrust"
    ][0]

    assert "derived_from" in chart
    assert "drag neglected" in chart["derived_from"]


def test_the_configured_mass_reaches_the_payload(tmp_path):
    from groundstation.build import build_station
    from groundstation.config import Config

    config = Config(log_directory=str(tmp_path), vehicle_mass_kg=9.5)
    station = build_station(config)
    station.start(now=0.0)
    station.enable_transmit(now=0.0)
    station.send("START_TELEM", now=0.0)
    now = 0.0
    while now < 25.0:
        now += TICK
        station.poll(now=now)

    payload = build_payload(station, now)
    chart = [c for c in payload["charts"] if c["key"] == "thrust"][0]

    assert "9.50 kg" in chart["derived_from"]
    assert chart["series"][0]["points"]


# ------------------------------------------------------------ mission elapsed


def test_mission_elapsed_is_none_before_launch(tmp_path):
    station, _ = build(tmp_path)
    run(station, until=6.0)

    assert station.mission.current == 2
    assert mission_elapsed(station) is None


def test_mission_elapsed_counts_from_ascent(tmp_path):
    station, _ = build(tmp_path)
    run(station, until=20.0)
    met = mission_elapsed(station)

    assert met is not None
    assert 10.0 < met < 14.0


# ------------------------------------------------------------------ freshness


def test_freshness_survives_the_trip_to_json(tmp_path):
    station, _ = build(tmp_path)
    run(station, until=20.0)

    live = json.loads(json.dumps(build_payload(station, 20.0)))
    assert live["telemetry"]["current"] is True
    assert live["telemetry"]["age"] < 1.0

    stale = json.loads(json.dumps(build_payload(station, 22.0)))
    assert stale["telemetry"]["current"] is False
    assert 1.0 < stale["telemetry"]["age"] < 3.0
    assert stale["mission"]["confirmed"] is False

    lost = json.loads(json.dumps(build_payload(station, 30.0)))
    assert lost["telemetry"]["current"] is False
    assert lost["links"][LINK1]["status"] == "LOST"


def test_links_reach_the_payload_independently(tmp_path):
    station, _ = build(tmp_path, paths=("LORA",))
    station.add_source(
        SimulatedPath(SimulatedFlight(seed=9, require_start_telem=False), "GCU"), LINK3
    )
    station.start(now=0.0)
    run(station, until=20.0)

    station.sources["LORA"].faults.freeze()
    run(station, until=26.0, start=20.0)

    payload = build_payload(station, 26.0)
    assert payload["links"][LINK1]["status"] == "LOST"
    assert payload["links"][LINK3]["status"] == "NOMINAL"


def test_payload_reports_lost_redundancy(tmp_path):
    station, _ = build(tmp_path)
    run(station, until=20.0)
    station.sources["LORA"].faults.freeze()
    run(station, until=22.0, start=20.0)

    payload = build_payload(station, 22.0)
    assert payload["links"][LINK1]["carrying_alone"] == "XBEE"
    assert payload["links"][LINK1]["status"] == "NOMINAL"


def test_payload_never_claims_the_ground_log_is_authoritative(tmp_path):
    station, _ = build(tmp_path)
    run(station, until=10.0)

    assert build_payload(station, 10.0)["log"]["authoritative"] is False


def test_charts_can_be_left_out_to_keep_the_stream_small(tmp_path):
    station, _ = build(tmp_path)
    run(station, until=20.0)

    small = build_payload(station, 20.0, include_charts=False)
    big = build_payload(station, 20.0, include_charts=True)

    assert "charts" not in small
    assert len(json.dumps(small)) < len(json.dumps(big)) / 3


# ---------------------------------------------------------------------- server


@pytest.fixture
def running_server(tmp_path):
    # Deliberately not started here. serve() starts the station on the wall
    # clock, and a station started on an injected clock and then polled on the
    # wall clock would ask the simulator to catch up by fifty years.
    station = GroundStation(
        team_id="055", log_directory=str(tmp_path), require_crc=True
    )
    flight = SimulatedFlight(seed=5, pad_hold_s=3.0)
    station.add_source(SimulatedPath(flight, "LORA", seed=11), LINK1)
    station.add_source(SimulatedPath(flight, "XBEE", seed=12), LINK1)

    runner, server = serve(station, "127.0.0.1", 0)
    with runner.lock:
        station.enable_transmit()
        station.send("START_TELEM")
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    port = server.server_address[1]
    yield "http://127.0.0.1:%d" % port
    runner.stop()
    server.shutdown()
    server.server_close()


def fetch(url):
    with urllib.request.urlopen(url, timeout=5) as response:
        return response.status, response.read()


def test_server_serves_the_page(running_server):
    status, body = fetch(running_server + "/")

    assert status == 200
    assert b"Mission Control" in body
    assert b"dashboard.js" in body


def test_server_serves_static_files(running_server):
    for name in ["dashboard.css", "dashboard.js"]:
        status, body = fetch(running_server + "/static/" + name)
        assert status == 200
        assert len(body) > 500


def test_snapshot_endpoint_returns_one_payload(running_server):
    status, body = fetch(running_server + "/snapshot")
    payload = json.loads(body)

    assert status == 200
    assert payload["team_id"] == "055"
    assert "charts" in payload
    assert "links" in payload


def test_unknown_paths_are_not_found(running_server):
    with pytest.raises(urllib.error.HTTPError) as error:
        fetch(running_server + "/secrets")

    assert error.value.code == 404


def test_the_static_route_cannot_climb_out_of_its_directory(running_server):
    for attempt in ["/static/../server.py", "/static/../../packet.py"]:
        with pytest.raises(urllib.error.HTTPError) as error:
            fetch(running_server + attempt)
        assert error.value.code == 404


def test_the_event_stream_pushes_telemetry(running_server):
    request = urllib.request.Request(running_server + "/events")
    frames = []
    with urllib.request.urlopen(request, timeout=5) as response:
        assert response.headers["Content-Type"] == "text/event-stream"
        buffer = b""
        while len(frames) < 3:
            buffer += response.read(4096)
            while b"\n\n" in buffer:
                chunk, buffer = buffer.split(b"\n\n", 1)
                if chunk.startswith(b"data: "):
                    frames.append(json.loads(chunk[len(b"data: ") :]))

    assert len(frames) >= 3
    assert all(f["team_id"] == "055" for f in frames)


def test_the_runner_keeps_polling_when_a_source_throws(tmp_path):
    from groundstation.sources.base import TelemetrySource
    from groundstation.web.server import StationRunner

    class Exploding(TelemetrySource):
        def poll(self, now=None):
            raise RuntimeError("driver fell over")

    station = GroundStation(
        team_id="055", log_directory=str(tmp_path), require_crc=True
    )
    flight = SimulatedFlight(seed=5, pad_hold_s=3.0, require_start_telem=False)
    station.add_source(SimulatedPath(flight, "LORA", seed=11), LINK1)
    station.add_source(Exploding("XBEE"), LINK1)
    runner = StationRunner(station)
    runner.start()
    try:
        import time

        time.sleep(1.2)
        payload = runner.payload(include_charts=False)
    finally:
        runner.stop()

    assert station.source_faults
    assert payload["telemetry"]["packets"] > 0
