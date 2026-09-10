"""Tests for configuration loading and for building a station from it.

The validation tests matter most. A configuration that is quietly wrong is worse
than one that refuses to load, because the first kind is only discovered during
a flight.
"""

import json

import pytest

from groundstation.build import build_station
from groundstation.config import Config, config_from_dict, load_config, write_example
from groundstation.core import LINK1, LINK2, LINK3
from groundstation.sources import ReplaySource, SerialTelemetrySource, SimulatedPath


def write(tmp_path, values, name="mission.json"):
    target = tmp_path / name
    target.write_text(json.dumps(values))
    return str(target)


# ------------------------------------------------------------------ defaults


def test_the_defaults_are_the_signed_off_ones():
    config = Config()

    assert config.team_id == "055"
    assert config.stale_after_s == 1.0
    assert config.lost_after_s == 3.0
    # Safe rather than convenient.
    assert config.transmit_inhibited is True


def test_the_defaults_are_valid():
    assert Config().validate() == []


# ------------------------------------------------------------------- loading


def test_a_file_overrides_only_what_it_names(tmp_path):
    path = write(tmp_path, {"team_id": "099", "port": 9000})
    config = load_config(path)

    assert config.team_id == "099"
    assert config.port == 9000
    assert config.stale_after_s == 1.0


def test_a_misspelt_key_is_an_error_not_a_shrug(tmp_path):
    """A setting silently ignored is a setting that does not apply."""
    path = write(tmp_path, {"team_ID": "099"})

    with pytest.raises(ValueError) as error:
        load_config(path)

    assert "team_ID" in str(error.value)
    assert "Known keys" in str(error.value)


def test_broken_json_says_so(tmp_path):
    target = tmp_path / "bad.json"
    target.write_text("{not json")

    with pytest.raises(ValueError) as error:
        load_config(str(target))

    assert "not valid JSON" in str(error.value)


def test_a_json_list_is_rejected(tmp_path):
    path = write(tmp_path, [1, 2, 3])

    with pytest.raises(ValueError):
        load_config(path)


def test_the_example_config_round_trips(tmp_path):
    target = str(tmp_path / "example.json")
    write_example(target)

    assert load_config(target).team_id == "055"


# ---------------------------------------------------------------- validation


def test_thresholds_that_cross_over_are_refused():
    config = Config(stale_after_s=5.0, lost_after_s=2.0)

    problems = config.validate()
    assert any("lost_after_s" in p for p in problems)


def test_polling_slower_than_pushing_is_refused():
    """Updating the page more often than the radios are read is pointless."""
    config = Config(poll_hz=2.0, push_hz=10.0)

    assert any("poll_hz" in p for p in config.validate())


def test_a_station_with_no_sources_is_refused():
    config = Config(sources=[])

    assert any("deaf" in p for p in config.validate())


def test_two_radios_cannot_share_a_path_id():
    config = Config(
        sources=[
            {"kind": "simulator", "path_id": "LORA"},
            {"kind": "simulator", "path_id": "LORA"},
        ]
    )

    assert any("duplicate path_id" in p for p in config.validate())


def test_a_source_without_a_path_id_is_refused():
    config = Config(sources=[{"kind": "simulator"}])

    assert any("path_id" in p for p in config.validate())


def test_check_raises_with_every_problem_listed():
    config = Config(team_id="", sources=[])

    with pytest.raises(ValueError) as error:
        config.check()

    assert "team_id" in str(error.value)
    assert "deaf" in str(error.value)


def test_config_from_dict_rejects_unknown_keys():
    with pytest.raises(ValueError):
        config_from_dict({"nonsense": 1})


# ------------------------------------------------------------------ building


def test_the_default_config_builds_a_simulated_link_one(tmp_path):
    config = Config(log_directory=str(tmp_path))
    station = build_station(config)

    assert set(station.sources) == {"LORA", "XBEE"}
    assert all(isinstance(s, SimulatedPath) for s in station.sources.values())


def test_simulated_paths_on_one_link_share_a_vehicle(tmp_path):
    """The two radios of link 1 carry the same packets, so one rocket."""
    config = Config(log_directory=str(tmp_path))
    station = build_station(config)

    assert station.sources["LORA"].flight is station.sources["XBEE"].flight


def test_swapping_to_hardware_is_a_config_edit(tmp_path):
    """The whole point of the source interface, asserted."""
    config = Config(
        log_directory=str(tmp_path),
        sources=[
            {"kind": "serial", "link": "LINK1", "path_id": "LORA",
             "port": "/dev/fake0", "baud": 9600},
            {"kind": "serial", "link": "LINK1", "path_id": "XBEE",
             "port": "/dev/fake1"},
        ],
    )
    station = build_station(config)

    assert all(
        isinstance(s, SerialTelemetrySource) for s in station.sources.values()
    )
    assert station.sources["LORA"].port == "/dev/fake0"
    assert station.sources["LORA"].baud == 9600


def test_sources_can_be_spread_across_all_three_links(tmp_path):
    config = Config(
        log_directory=str(tmp_path),
        sources=[
            {"kind": "simulator", "link": "LINK1", "path_id": "LORA"},
            {"kind": "serial", "link": "LINK2", "path_id": "CAN7U",
             "port": "/dev/fake2"},
            {"kind": "serial", "link": "LINK3", "path_id": "GCU",
             "port": "/dev/fake3"},
        ],
    )
    station = build_station(config)

    assert station._source_links["LORA"] == LINK1
    assert station._source_links["CAN7U"] == LINK2
    assert station._source_links["GCU"] == LINK3


def test_a_replay_source_can_be_configured(tmp_path):
    log = tmp_path / "old.csv"
    log.write_text("055,0.1,1,0,0,0,0,,0,0,0,0,0,0,0,0,2,\n")
    config = Config(
        log_directory=str(tmp_path),
        sources=[
            {"kind": "replay", "link": "LINK1", "path_id": "REPLAY",
             "path": str(log)}
        ],
    )
    station = build_station(config)

    assert isinstance(station.sources["REPLAY"], ReplaySource)


def test_a_serial_source_without_a_port_says_which_one(tmp_path):
    config = Config(
        log_directory=str(tmp_path),
        sources=[{"kind": "serial", "link": "LINK1", "path_id": "LORA"}],
    )

    with pytest.raises(ValueError) as error:
        build_station(config)

    assert "LORA" in str(error.value)
    assert "port" in str(error.value)


def test_an_unknown_source_kind_lists_the_real_ones(tmp_path):
    config = Config(
        log_directory=str(tmp_path),
        sources=[{"kind": "telepathy", "path_id": "X"}],
    )

    with pytest.raises(ValueError) as error:
        build_station(config)

    assert "simulator" in str(error.value)


def test_an_unknown_link_is_refused(tmp_path):
    config = Config(
        log_directory=str(tmp_path),
        sources=[{"kind": "simulator", "link": "LINK9", "path_id": "X"}],
    )

    with pytest.raises(ValueError):
        build_station(config)


# ------------------------------------------------- config reaches the station


def test_settings_actually_take_effect(tmp_path):
    config = Config(
        team_id="099",
        log_directory=str(tmp_path),
        stale_after_s=0.5,
        lost_after_s=2.0,
        history_capacity=250,
        arm_expiry_s=30.0,
        transmit_inhibited=False,
        dedup_window=42,
    )
    station = build_station(config)

    assert station.team_id == "099"
    assert station.stale_after == 0.5
    assert station.history.capacity == 250
    assert station.arm_expiry_s == 30.0
    assert station.transmit_inhibited is False
    assert station.aggregators[LINK1].dedup_window == 42
    assert station.logger.team_id == "099"
    assert station.monitor.path("LORA").lost_after == 2.0


def test_command_timeout_reaches_every_command(tmp_path):
    config = Config(log_directory=str(tmp_path), command_timeout_s=9.5)
    station = build_station(config)

    assert all(s.timeout_s == 9.5 for s in station.commands.table.values())


def test_explicit_arguments_still_beat_the_config(tmp_path):
    from groundstation.core import GroundStation

    config = Config(team_id="055", require_crc=True)
    station = GroundStation(
        config=config, team_id="077", require_crc=False, log_directory=str(tmp_path)
    )

    assert station.team_id == "077"
    assert station.aggregators[LINK1].require_crc is False
