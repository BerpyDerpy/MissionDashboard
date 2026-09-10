"""
One flight, all the way through, asserting what the competition asks for.

Every other test file checks a part. This one checks the thing: a whole mission
from power up to impact, through the real config loader, the real source
interface, the real codec, the real ground station and the real payload builder,
and then inspects what actually landed on disk.

If this file passes, the deliverable works.
"""

import json

import pytest

from groundstation.build import build_station
from groundstation.config import Config
from groundstation.core import LINK1, LINK3
from groundstation.packet import CSV_HEADER, FIELD_COUNT, STATE_NAMES, decode
from groundstation.radio_config import SHUTOFF_AFTER_LAUNCH_S
from groundstation.web.api import build_payload

TICK = 0.1


def fly(tmp_path, hooks=None, limit=300.0, **settings):
    """Run one complete mission and hand back everything worth inspecting."""
    config = Config(
        team_id="055",
        log_directory=str(tmp_path),
        require_crc=True,
        sources=[
            {"kind": "simulator", "link": "LINK1", "path_id": "LORA",
             "description": "868 MHz LoRa", "seed": 11, "pad_hold_s": 4.0},
            {"kind": "simulator", "link": "LINK1", "path_id": "XBEE",
             "description": "2.4 GHz XBee", "seed": 12},
        ],
        **settings
    )
    station = build_station(config)
    station.start(now=0.0)

    # The real operational order: arm the uplink, then command telemetry on.
    station.enable_transmit(now=0.0)
    station.send("START_TELEM", now=0.0)

    flight = station.sources["LORA"].flight
    now = 0.0
    while now < limit and flight.impact_at is None:
        now += TICK
        if hooks:
            for at, action in hooks:
                if abs(now - at) < TICK / 2:
                    action(station)
        station.poll(now=now)

    station.logger.close()
    return station, flight, now


# --------------------------------------------------------------- the mission


def test_a_whole_mission_from_power_up_to_impact(tmp_path):
    station, flight, now = fly(tmp_path)
    snapshot = station.snapshot(now=now)

    # It flew, and it got to the end.
    assert snapshot["mission"]["name"] == "IMPACT"
    assert snapshot["mission"]["anomalies"] == []
    assert 800.0 < snapshot["telemetry"]["max_altitude"] < 1600.0

    # Every one of the eight states was seen.
    seen = {p.fsw_state for _, p in station.history.entries}
    assert seen == set(STATE_NAMES)

    # Nothing was lost and nothing was corrupt.
    aggregate = snapshot["aggregators"][LINK1]
    assert aggregate["rejected"] == 0
    assert aggregate["missing"] == 0
    assert aggregate["gaps"] == 0
    assert aggregate["accepted"] > 1000

    # Redundancy was genuinely doing something: both radios delivered.
    assert aggregate["duplicates"] > 1000

    # And the log kept up with it exactly.
    assert snapshot["log"]["rows_written"] == aggregate["accepted"]
    assert snapshot["log"]["refused_writes"] == 0


# ----------------------------------------------------- the competition files


def test_the_competition_csv_is_exactly_what_was_asked_for(tmp_path):
    station, _, _ = fly(tmp_path)
    rows = (tmp_path / "Flight_055.csv").read_text().strip().split("\n")

    # Named Flight_<TEAM_ID>.csv, with a header naming every field.
    assert rows[0] == CSV_HEADER
    assert rows[0].split(",")[0] == "TEAM_ID"

    body = rows[1:]
    assert len(body) > 1000

    for row in body:
        # Exactly the Annexure-2 columns. No extras, ever.
        assert len(row.split(",")) == FIELD_COUNT
        result = decode(row, expected_team_id="055", require_crc=True)
        assert result.usable
        assert result.packet.team_id == "055"

    # Monotonic, no duplicates, no gaps.
    counts = [decode(r).packet.packet_count for r in body]
    assert counts == list(range(1, len(counts) + 1))


def test_provenance_is_kept_out_of_the_competition_log(tmp_path):
    station, _, _ = fly(tmp_path)

    flight_log = (tmp_path / "Flight_055.csv").read_text()
    ground_log = (tmp_path / "Flight_055_ground.csv").read_text()

    # Which radio carried each packet is useful and must not pollute the file
    # that gets submitted.
    assert "LORA" not in flight_log
    assert "XBEE" not in flight_log
    assert "LORA" in ground_log
    assert ground_log.startswith("RECEIVED_AT,PACKET_COUNT,PATH_ID,SEVERITY")


def test_the_event_log_tells_the_story_of_the_flight(tmp_path):
    station, _, _ = fly(tmp_path)
    events = (tmp_path / "Flight_055_events.log").read_text()

    for expected in ["TX_ARMED", "LOG_OPENED", "COMMAND", "LAUNCH"]:
        assert expected in events

    for state in ["ASCENT", "PAYLOAD_SEP", "DESCENT", "IMPACT"]:
        assert state in events


def test_the_three_logs_and_nothing_else(tmp_path):
    fly(tmp_path)

    assert sorted(p.name for p in tmp_path.iterdir()) == [
        "Flight_055.csv",
        "Flight_055_events.log",
        "Flight_055_ground.csv",
    ]


# ------------------------------------------------------------- fail safety


def test_a_flight_survives_everything_going_wrong_at_once(tmp_path):
    """Dropouts on one radio, corruption on the other, and a total blackout."""
    station, flight, now = fly(
        tmp_path,
        hooks=[
            (12.0, lambda s: s.sources["LORA"].faults.drop_burst(60)),
            (25.0, lambda s: s.sources["XBEE"].faults.inject_bad_crc(10)),
            (30.0, lambda s: s.sources["LORA"].faults.inject_corrupt(15)),
            (45.0, lambda s: s.sources["LORA"].faults.freeze()),
            (45.0, lambda s: s.sources["XBEE"].faults.freeze()),
            (55.0, lambda s: s.sources["LORA"].faults.thaw()),
            (55.0, lambda s: s.sources["XBEE"].faults.thaw()),
        ],
    )
    snapshot = station.snapshot(now=now)

    # It still reached the end and the state machine never lied.
    assert snapshot["mission"]["name"] == "IMPACT"
    assert snapshot["mission"]["anomalies"] == []

    # Packets were genuinely lost during the blackout, and that is recorded
    # rather than hidden.
    assert snapshot["aggregators"][LINK1]["missing"] > 0
    assert snapshot["aggregators"][LINK1]["rejected"] > 0

    # Every row that did reach the competition log is still valid.
    body = (tmp_path / "Flight_055.csv").read_text().strip().split("\n")[1:]
    assert all(decode(row, require_crc=True).usable for row in body)

    # The gaps are written down, because the ground log is not the record.
    events = (tmp_path / "Flight_055_events.log").read_text()
    assert "GAP" in events
    assert snapshot["log"]["authoritative"] is False


def test_stale_data_is_never_presented_as_current(tmp_path):
    station, flight, now = fly(
        tmp_path,
        limit=40.0,
        hooks=[
            (20.0, lambda s: s.sources["LORA"].faults.freeze()),
            (20.0, lambda s: s.sources["XBEE"].faults.freeze()),
        ],
    )

    live = build_payload(station, 20.0)
    assert live["telemetry"]["current"] is True

    stale = build_payload(station, 21.5)
    assert stale["telemetry"]["current"] is False
    assert stale["mission"]["confirmed"] is False

    lost = build_payload(station, 40.0)
    assert lost["links"][LINK1]["status"] == "LOST"
    # The values are still there to look at. They are simply not called current.
    assert lost["telemetry"]["packet"] is not None
    assert lost["telemetry"]["age"] > 3.0


def test_one_radio_dying_is_not_the_mission_dying(tmp_path):
    station, flight, now = fly(
        tmp_path,
        hooks=[(15.0, lambda s: s.sources["LORA"].faults.freeze())],
    )
    snapshot = station.snapshot(now=now)

    assert snapshot["links"][LINK1]["status"] == "NOMINAL"
    assert snapshot["links"][LINK1]["carrying_alone"] == "XBEE"
    assert snapshot["mission"]["name"] == "IMPACT"
    # The surviving radio covered the whole flight on its own.
    assert snapshot["aggregators"][LINK1]["missing"] == 0


def test_links_two_and_three_are_never_conflated_with_link_one(tmp_path):
    station, flight, now = fly(
        tmp_path,
        limit=30.0,
        hooks=[
            (20.0, lambda s: s.sources["LORA"].faults.freeze()),
            (20.0, lambda s: s.sources["XBEE"].faults.freeze()),
        ],
    )
    links = station.snapshot(now=30.0)["links"]

    assert links[LINK1]["status"] == "LOST"
    # Never configured, so never claimed to be broken.
    assert links["LINK2"]["status"] == "NO_DATA"
    assert links[LINK3]["status"] == "NO_DATA"


# ------------------------------------------------------------------ the page


def test_the_payload_the_browser_receives_is_complete(tmp_path):
    station, _, now = fly(tmp_path, limit=40.0)
    payload = json.loads(json.dumps(build_payload(station, now)))

    for key in [
        "team_id", "states", "links", "aggregators", "mission", "log",
        "commands", "control", "shutoff", "rejects", "telemetry", "charts",
    ]:
        assert key in payload, key

    assert payload["states"][6] == "AEROBREAK_RELEASE"
    assert len(payload["states"]) == 8
    assert payload["telemetry"]["packet"]["pressure"] > 50000  # pascals
    assert payload["control"]["transmit_inhibited"] is False
    assert payload["shutoff"]["armed"] is True
    assert 0 < payload["shutoff"]["remaining"] <= SHUTOFF_AFTER_LAUNCH_S


def test_a_replay_of_the_flight_reproduces_it(tmp_path):
    """Post flight analysis: the log we wrote can be flown again."""
    station, _, _ = fly(tmp_path)
    original = station.aggregators[LINK1].accepted

    replay_dir = tmp_path / "replay"
    replay_dir.mkdir()
    config = Config(
        team_id="055",
        log_directory=str(replay_dir),
        require_crc=True,
        sources=[
            {"kind": "replay", "link": "LINK1", "path_id": "REPLAY",
             "path": str(tmp_path / "Flight_055.csv")}
        ],
    )
    replayed = build_station(config)
    replayed.start(now=0.0)
    replayed.enable_transmit(now=0.0)
    replayed.send("START_TELEM", now=0.0)

    now = 0.0
    while now < 400.0 and replayed.aggregators[LINK1].accepted < original:
        now += TICK
        replayed.poll(now=now)

    assert replayed.aggregators[LINK1].accepted == original
    assert replayed.aggregators[LINK1].rejected == 0
    assert replayed.mission.current == 7
    assert replayed.mission.anomalies == []
