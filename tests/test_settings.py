"""Tests for the settings the dashboard may change.

The promise the settings drawer makes is that every field says truthfully when
its change takes effect. So these check, for each kind of setting, that it
lands exactly when it says it does, and that a refused change leaves nothing
behind: not on the running station, not in the settings file.
"""

import json
import threading
import urllib.error
import urllib.request

import pytest

from groundstation import settings
from groundstation.build import build_station
from groundstation.config import Config, config_to_dict, load_config, save_config
from groundstation.core import LINK1
from groundstation.web.server import RestartRefused, StationRunner, serve


def make_runner(tmp_path, **config_values):
    config = Config(log_directory=str(tmp_path / "logs"), **config_values)
    station = build_station(config)
    runner = StationRunner(
        station,
        config,
        factory=build_station,
        settings_path=str(tmp_path / "mission.json"),
    )
    return runner


# ------------------------------------------------------------- the three kinds


def test_every_setting_is_exactly_one_kind():
    names = set(config_to_dict(Config()))
    kinds = [set(settings.LIVE), set(settings.RESTART), set(settings.FIXED)]

    assert set().union(*kinds) == names
    assert sum(len(kind) for kind in kinds) == len(names)


def test_a_live_setting_reaches_the_running_station(tmp_path):
    runner = make_runner(tmp_path)

    result = runner.update_settings(
        {"stale_after_s": 0.5, "lost_after_s": 2.0, "vehicle_mass_kg": 5.5}
    )

    station = runner.station
    assert set(result["applied"]) == {"stale_after_s", "lost_after_s", "vehicle_mass_kg"}
    assert result["pending_restart"] == []
    assert station.stale_after == 0.5
    assert station.monitor.path("LORA").stale_after == 0.5
    assert station.monitor.path("XBEE").lost_after == 2.0
    assert station.config.vehicle_mass_kg == 5.5


def test_every_live_setting_takes_effect_without_a_restart(tmp_path):
    runner = make_runner(tmp_path)
    runner.update_settings(
        {
            "require_crc": True,
            "dedup_window": 42,
            "command_timeout_s": 9.5,
            "arm_expiry_s": 30.0,
            "sim_pressure_rate_hz": 4.0,
            "thrust_window_s": 12.0,
            "poll_hz": 40.0,
            "push_hz": 5.0,
            "chart_every": 3,
            "max_chart_points": 800,
        }
    )

    station = runner.station
    assert station.aggregators[LINK1].require_crc is True
    assert station.aggregators[LINK1].dedup_window == 42
    assert all(s.timeout_s == 9.5 for s in station.commands.table.values())
    assert station.arm_expiry_s == 30.0
    assert station.simulation.interval == 0.25
    assert station.config.thrust_window_s == 12.0
    assert runner.interval == 1.0 / 40.0
    assert runner.push_interval == 1.0 / 5.0
    assert runner.chart_every == 3
    assert runner.max_chart_points == 800


def test_a_restart_setting_is_saved_but_does_not_run_yet(tmp_path):
    runner = make_runner(tmp_path)

    result = runner.update_settings({"team_id": "077"})

    assert result["applied"] == []
    assert result["pending_restart"] == ["team_id"]
    assert runner.station.team_id == "055"
    assert load_config(str(tmp_path / "mission.json")).team_id == "077"
    assert runner.settings()["pending_restart"] == ["team_id"]


def test_the_page_cannot_change_the_address_or_the_uplink_default(tmp_path):
    runner = make_runner(tmp_path)

    for change in ({"port": 9}, {"host": "0.0.0.0"}, {"transmit_inhibited": False}):
        with pytest.raises(settings.SettingsError) as refused:
            runner.update_settings(change)
        assert "cannot be changed from the dashboard" in refused.value.problems[0]

    assert runner.station.transmit_inhibited is True


# ------------------------------------------------------------------- refusals


def test_a_refused_change_leaves_nothing_behind(tmp_path):
    runner = make_runner(tmp_path)

    with pytest.raises(settings.SettingsError):
        # One good value, one bad. Neither may land.
        runner.update_settings({"vehicle_mass_kg": 6.0, "lost_after_s": 0.5})

    assert runner.station.config.vehicle_mass_kg == 4.2
    assert not (tmp_path / "mission.json").exists()


def test_values_of_the_wrong_kind_are_refused_by_name():
    config = Config()
    cases = [
        ({"stale_after_s": "1.0"}, "stale_after_s must be a number"),
        ({"require_crc": 1}, "require_crc must be on or off"),
        ({"dedup_window": 2.5}, "dedup_window must be a whole number"),
        ({"team_id": 55}, "team_id must be text"),
        ({"stale_after_s": None}, "stale_after_s must be a number"),
        ({"sources": "simulator"}, "sources must be a list"),
    ]
    for change, expected in cases:
        with pytest.raises(settings.SettingsError) as refused:
            settings.merge(config, change)
        assert expected in refused.value.problems[0]


def test_an_unknown_setting_is_refused(tmp_path):
    with pytest.raises(settings.SettingsError) as refused:
        settings.merge(Config(), {"stale_afterr_s": 2.0})
    assert "unknown setting" in refused.value.problems[0]


def test_numbers_that_cannot_work_are_refused():
    for change in ({"vehicle_mass_kg": 0}, {"arm_expiry_s": -1}, {"chart_every": 0}):
        with pytest.raises(settings.SettingsError):
            settings.merge(Config(), change)


def test_a_serial_radio_needs_a_port():
    sources = [{"kind": "serial", "link": "LINK1", "path_id": "LORA", "port": " "}]
    with pytest.raises(settings.SettingsError) as refused:
        settings.merge(Config(), {"sources": sources})
    assert refused.value.problems == ["LORA has no serial port chosen"]


def test_a_replay_needs_a_file_that_exists(tmp_path):
    sources = [{"kind": "replay", "link": "LINK1", "path_id": "REPLAY",
                "path": str(tmp_path / "missing.csv")}]
    with pytest.raises(settings.SettingsError) as refused:
        settings.merge(Config(), {"sources": sources})
    assert "does not exist" in refused.value.problems[0]


def test_a_sources_list_the_real_build_would_refuse_is_refused():
    sources = [{"kind": "serial", "link": "LINK9", "path_id": "LORA", "port": "/dev/x"}]
    with pytest.raises(settings.SettingsError) as refused:
        settings.merge(Config(), {"sources": sources})
    assert "unknown link" in refused.value.problems[0]


def test_switching_to_radios_is_accepted_with_ports_that_are_unplugged():
    """An adapter that is not plugged in yet is a state, not an error."""
    sources = [
        {"kind": "serial", "link": "LINK1", "path_id": "LORA", "port": "/dev/nothing-1"},
        {"kind": "serial", "link": "LINK1", "path_id": "XBEE", "port": "/dev/nothing-2"},
    ]
    candidate = settings.merge(Config(), {"sources": sources})
    assert [s["kind"] for s in candidate.sources] == ["serial", "serial"]


# -------------------------------------------------------------------- restart


def test_a_restart_runs_the_saved_settings(tmp_path):
    runner = make_runner(tmp_path)
    runner.start()
    old = runner.station
    runner.update_settings({"team_id": "077", "history_capacity": 500})

    runner.restart()

    assert runner.station is not old
    assert runner.station.team_id == "077"
    assert runner.station.history.capacity == 500
    assert runner.settings()["pending_restart"] == []
    runner.stop()


def test_a_restart_keeps_live_changes(tmp_path):
    runner = make_runner(tmp_path)
    runner.start()
    runner.update_settings({"vehicle_mass_kg": 6.1, "team_id": "077"})

    runner.restart()

    assert runner.station.config.vehicle_mass_kg == 6.1
    runner.stop()


def test_a_restart_runs_the_start_hook_again(tmp_path):
    started = []
    runner = make_runner(tmp_path)
    runner.on_start = lambda station, config: started.append(station)
    runner.start()

    runner.restart()

    assert started == [started[0], runner.station]
    runner.stop()


def test_a_station_without_a_factory_cannot_restart_itself(tmp_path):
    runner = make_runner(tmp_path)
    runner.factory = None

    with pytest.raises(RestartRefused):
        runner.restart()
    assert runner.settings()["can_restart"] is False


def test_a_restart_with_a_flight_log_open_on_real_radios_needs_the_word(tmp_path):
    runner = make_runner(tmp_path)
    runner.config.sources = [
        {"kind": "serial", "link": "LINK1", "path_id": "LORA", "port": "/dev/nothing"}
    ]
    runner.station.logger.arm()

    assert runner.restart_phrase() == "RESTART"
    with pytest.raises(RestartRefused):
        runner.restart()
    with pytest.raises(RestartRefused):
        runner.restart(confirm="restart please")
    runner.restart(confirm="RESTART")
    runner.stop()


def test_restarting_the_simulator_needs_no_word(tmp_path):
    runner = make_runner(tmp_path)
    runner.station.logger.arm()

    assert runner.restart_phrase() is None


def test_a_failed_build_leaves_the_old_station_running(tmp_path):
    runner = make_runner(tmp_path)
    runner.start()
    old = runner.station

    def broken(config):
        raise ValueError("no such radio")

    runner.factory = broken
    with pytest.raises(ValueError):
        runner.restart()

    assert runner.station is old
    assert old.sources["LORA"].is_running
    runner.stop()


# ------------------------------------------------------------- settings file


def test_a_saved_file_loads_back_identically(tmp_path):
    config = Config(team_id="077", vehicle_mass_kg=5.25)
    path = save_config(config, str(tmp_path / "mission.json"))

    assert config_to_dict(load_config(path)) == config_to_dict(config)
    assert not (tmp_path / "mission.json.tmp").exists()


def test_without_a_settings_file_changes_still_apply(tmp_path):
    runner = make_runner(tmp_path)
    runner.settings_path = None

    result = runner.update_settings({"vehicle_mass_kg": 3.0})

    assert result["saved_to"] is None
    assert runner.station.config.vehicle_mass_kg == 3.0


# ---------------------------------------------------------------------- files


def test_csv_files_are_found_and_ground_logs_left_out(tmp_path, monkeypatch):
    (tmp_path / "logs").mkdir()
    (tmp_path / "logs" / "Flight_055.csv").write_text("TEAM_ID,TIMESTAMP\n055,1.0\n")
    (tmp_path / "logs" / "Flight_055_ground.csv").write_text("RECEIVED_AT\n")
    (tmp_path / "profiles").mkdir()
    (tmp_path / "profiles" / "pressure.csv").write_text("101325\n101000\n")
    (tmp_path / "recorded.csv").write_text("TEAM_ID,TIMESTAMP\n")
    (tmp_path / ".venv").mkdir()
    (tmp_path / ".venv" / "hidden.csv").write_text("1\n")
    monkeypatch.chdir(tmp_path)

    found = {f["path"]: f["kind"] for f in settings.data_files([str(tmp_path)])}

    assert found == {
        "logs/Flight_055.csv": "flight_log",
        "recorded.csv": "flight_log",
        "profiles/pressure.csv": "csv",
    }


def test_a_folder_listed_twice_lists_its_files_once(tmp_path, monkeypatch):
    (tmp_path / "a.csv").write_text("1\n")
    monkeypatch.chdir(tmp_path)

    found = settings.data_files([str(tmp_path), str(tmp_path), "missing-folder"])

    assert [f["path"] for f in found] == ["a.csv"]


def test_serial_discovery_never_raises():
    ports = settings.serial_ports()
    assert isinstance(ports, list)
    assert not any("Bluetooth-Incoming-Port" in p["path"] for p in ports)


def test_the_radio_reference_carries_the_printed_values():
    reference = settings.radio_reference()
    lora = [r for r in reference["radios"] if r["path_id"] == "LORA"][0]

    assert ["Sync word", "0xB0"] in lora["rows"]
    assert ["SX126x register", "0xB404"] in lora["rows"]
    assert "GCU" in reference["unresolved"]


# --------------------------------------------------------------------- server


@pytest.fixture
def settings_server(tmp_path):
    config = Config(log_directory=str(tmp_path / "logs"))
    station = build_station(config)
    runner, server = serve(
        station,
        "127.0.0.1",
        0,
        config=config,
        factory=build_station,
        settings_path=str(tmp_path / "mission.json"),
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield "http://127.0.0.1:%d" % server.server_address[1], runner
    runner.stop()
    server.shutdown()
    server.server_close()


def call(url, body=None):
    data = None if body is None else json.dumps(body).encode("utf-8")
    request = urllib.request.Request(
        url, data=data, headers={"Content-Type": "application/json"}
    )
    try:
        with urllib.request.urlopen(request, timeout=5) as response:
            return response.status, json.loads(response.read())
    except urllib.error.HTTPError as error:
        return error.code, json.loads(error.read())


def test_the_settings_endpoint_describes_itself(settings_server):
    base, _ = settings_server
    status, info = call(base + "/settings")

    assert status == 200
    assert info["values"]["team_id"] == "055"
    assert "stale_after_s" in info["live"]
    assert "sources" in info["restart"]
    assert info["can_restart"] is True
    assert info["settings_file"].endswith("mission.json")


def test_settings_can_be_saved_over_http(settings_server):
    base, runner = settings_server
    status, result = call(base + "/settings", {"values": {"vehicle_mass_kg": 5.0}})

    assert status == 200
    assert result["applied"] == ["vehicle_mass_kg"]
    assert runner.station.config.vehicle_mass_kg == 5.0


def test_bad_settings_come_back_with_every_problem(settings_server):
    base, _ = settings_server
    status, result = call(
        base + "/settings", {"values": {"stale_after_s": 5.0, "team_id": ""}}
    )

    assert status == 400
    assert len(result["problems"]) == 2


def test_a_restart_can_be_asked_for_over_http(settings_server):
    base, runner = settings_server
    call(base + "/settings", {"values": {"team_id": "077"}})

    status, result = call(base + "/settings/restart", {})

    assert status == 200
    assert runner.station.team_id == "077"


def test_files_can_be_listed_over_http(settings_server):
    base, _ = settings_server
    status, found = call(base + "/settings/files")

    assert status == 200
    assert "serial_ports" in found and "data_files" in found


def test_the_payload_says_when_telemetry_is_lost(settings_server):
    base, runner = settings_server
    _, snapshot = call(base + "/snapshot")

    assert "lost" in snapshot["telemetry"]
