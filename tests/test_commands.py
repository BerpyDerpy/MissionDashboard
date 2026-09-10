"""Tests for the command interlocks, simulation mode and the control endpoints.

The interlock tests are the point of this file. Every one of them asserts that
something is REFUSED, because the value of a safety interlock is entirely in
what it stops.
"""

import json
import threading
import urllib.error
import urllib.request

import pytest

from groundstation.core import LINK1, LINK3, GroundStation
from groundstation.core.commands import (
    ACKED,
    FAILED,
    UNCONFIRMABLE,
    build_command_table,
    simp_command,
)
from groundstation.core.simulation import (
    ACTIVE,
    ENABLED,
    OFF,
    SimulationMode,
    read_pressure_profile,
)
from groundstation.radio_config import BACKUP, MAIN, SHUTOFF_AFTER_LAUNCH_S
from groundstation.sources import SimulatedFlight, SimulatedPath
from groundstation.web.server import serve

TICK = 0.1


def build(tmp_path, armed=True):
    station = GroundStation(
        team_id="055", log_directory=str(tmp_path), require_crc=True
    )
    flight = SimulatedFlight(seed=5, pad_hold_s=3.0)
    station.add_source(SimulatedPath(flight, "LORA", seed=11), LINK1)
    station.add_source(SimulatedPath(flight, "XBEE", seed=12), LINK1)
    # Launch control lives on link 3, so arming and firing need a path there.
    gcu = SimulatedFlight(seed=9, require_start_telem=False, auto_launch=False)
    station.add_source(SimulatedPath(gcu, "GCU", seed=13), LINK3)
    station.start(now=0.0)
    if armed:
        station.enable_transmit(now=0.0)
    return station, flight


def run(station, until, start=0.0):
    now = start
    while now < until:
        now += TICK
        station.poll(now=now)
    return now


# ------------------------------------------------------------ transmit gate


def test_the_uplink_starts_inhibited(tmp_path):
    station, _ = build(tmp_path, armed=False)

    assert station.transmit_inhibited is True


def test_nothing_can_be_sent_while_inhibited(tmp_path):
    station, _ = build(tmp_path, armed=False)

    for key in ["START_TELEM", "ZERO_BARO", "ROCKET_TELEM_ON"]:
        record = station.send(key, now=1.0)
        assert record.status == FAILED
        assert "inhibited" in record.detail


def test_an_inhibited_uplink_does_not_open_the_ground_log(tmp_path):
    station, _ = build(tmp_path, armed=False)
    station.send("START_TELEM", now=1.0)

    assert station.logger.armed is False
    assert not (tmp_path / "Flight_055.csv").exists()


def test_arming_lets_commands_through(tmp_path):
    station, _ = build(tmp_path, armed=False)
    assert station.send("ZERO_BARO", now=1.0).status == FAILED

    station.enable_transmit(now=1.0)
    assert station.send("ZERO_BARO", now=2.0).status != FAILED


def test_inhibiting_again_also_drops_the_launch_arm(tmp_path):
    station, _ = build(tmp_path)
    station.send("GCU_ARM", confirm="ARM", now=1.0)
    assert station.gcu_armed(now=2.0) is True

    station.inhibit_transmit(now=3.0)

    assert station.gcu_armed(now=4.0) is False
    assert station.send("GCU_FIRE", confirm="FIRE", now=5.0).status == FAILED


# ------------------------------------------------------------ confirmations


def test_a_dangerous_command_is_refused_without_its_phrase(tmp_path):
    station, _ = build(tmp_path)

    record = station.send("SIM_ACTIVATE", now=1.0)

    assert record.status == FAILED
    assert "confirmation 'SIM' required" in record.detail


def test_a_wrong_phrase_is_refused(tmp_path):
    station, _ = build(tmp_path)

    record = station.send("GCU_ARM", confirm="yes please", now=1.0)

    assert record.status == FAILED


def test_the_right_phrase_lets_it_through(tmp_path):
    station, _ = build(tmp_path)

    record = station.send("GCU_ARM", confirm="ARM", now=1.0)

    assert record.status != FAILED
    assert station.gcu_armed(now=1.0) is True


def test_ordinary_commands_need_no_phrase(tmp_path):
    station, _ = build(tmp_path)

    assert station.send("ZERO_BARO", now=1.0).status != FAILED


# ------------------------------------------------------------- launch guard


def test_firing_is_refused_when_not_armed(tmp_path):
    station, _ = build(tmp_path)

    record = station.send("GCU_FIRE", confirm="FIRE", now=1.0)

    assert record.status == FAILED
    assert record.detail == "not armed"


def test_an_expired_arm_will_not_fire(tmp_path):
    """Somebody who armed and walked away has not consented to a launch now."""
    station, _ = build(tmp_path)
    station.send("GCU_ARM", confirm="ARM", now=1.0)

    record = station.send("GCU_FIRE", confirm="FIRE", now=1.0 + 200.0)

    assert record.status == FAILED
    assert "expired" in record.detail


def test_firing_works_inside_the_arm_window(tmp_path):
    station, _ = build(tmp_path)
    station.send("GCU_ARM", confirm="ARM", now=1.0)

    record = station.send("GCU_FIRE", confirm="FIRE", now=30.0)

    assert record.status == UNCONFIRMABLE


def test_firing_consumes_the_arm(tmp_path):
    station, _ = build(tmp_path)
    station.send("GCU_ARM", confirm="ARM", now=1.0)
    station.send("GCU_FIRE", confirm="FIRE", now=2.0)

    assert station.gcu_armed(now=3.0) is False
    assert station.send("GCU_FIRE", confirm="FIRE", now=4.0).status == FAILED


def test_disarming_clears_the_arm(tmp_path):
    station, _ = build(tmp_path)
    station.send("GCU_ARM", confirm="ARM", now=1.0)
    station.send("GCU_DISARM", now=2.0)

    assert station.gcu_armed(now=3.0) is False


# ------------------------------------------------------------ command table


def test_the_seven_specified_commands_are_exact():
    """These strings come from the overview and must not drift."""
    table = build_command_table()
    expected = {
        "START_TELEM": "CMD,START_TELEM\r\n",
        "ZERO_BARO": "CMD,ZERO_BARO\r\n",
        "ZERO_ACCEL": "CMD,ZERO_ACCEL\r\n",
        "ROCKET_TELEM_ON": "CMD,ROCKET_TELEM,ON\r\n",
        "ROCKET_TELEM_OFF": "CMD,ROCKET_TELEM,OFF\r\n",
        "CAN7U_TELEM_ON": "CMD,CAN7U_TELEM,ON\r\n",
        "CAN7U_TELEM_OFF": "CMD,CAN7U_TELEM,OFF\r\n",
    }
    for key, text in expected.items():
        assert table[key].text == text
        assert table[key].provisional is False


def test_every_invented_command_is_marked_provisional():
    table = build_command_table()
    settled = {
        "START_TELEM", "ZERO_BARO", "ZERO_ACCEL", "ROCKET_TELEM_ON",
        "ROCKET_TELEM_OFF", "CAN7U_TELEM_ON", "CAN7U_TELEM_OFF",
    }
    for key, spec in table.items():
        if key not in settled:
            assert spec.provisional is True, key


def test_each_radio_can_be_silenced_on_its_own():
    """The competition rules require exactly this."""
    table = build_command_table()

    assert "LORA_TELEM_OFF" in table
    assert "XBEE_TELEM_OFF" in table
    assert table["LORA_TELEM_OFF"].text != table["XBEE_TELEM_OFF"].text


def test_commands_that_cannot_be_confirmed_are_marked():
    table = build_command_table()

    for key in ["ROCKET_TELEM_OFF", "LORA_TELEM_OFF", "GCU_FIRE"]:
        assert table[key].unconfirmable is True


def test_simp_command_format():
    assert simp_command(1013.25) == "CMD,SIMP,1013.25\r\n"


# ---------------------------------------------------------------- channels


def test_radios_start_on_their_main_channel(tmp_path):
    station, _ = build(tmp_path)

    assert station.channels == {"LORA": MAIN, "XBEE": MAIN}


def test_switching_to_backup_is_recorded(tmp_path):
    station, _ = build(tmp_path)
    station.send("LORA_CH_BACKUP", confirm="BACKUP", now=1.0)

    assert station.channels["LORA"] == BACKUP
    assert station.channels["XBEE"] == MAIN

    station.send("LORA_CH_MAIN", now=2.0)
    assert station.channels["LORA"] == MAIN


def test_a_channel_change_is_never_automatic(tmp_path):
    """Nothing in a normal flight may move a radio off its main channel."""
    station, flight = build(tmp_path)
    station.send("START_TELEM", now=0.0)
    run(station, until=40.0)

    assert station.channels == {"LORA": MAIN, "XBEE": MAIN}


# --------------------------------------------------------- simulation mode


def test_simulation_will_not_activate_without_enable():
    sim = SimulationMode()
    sim.profile = [1000.0, 990.0]

    assert sim.activate(now=0.0) is False
    assert sim.state == OFF


def test_simulation_will_not_activate_without_a_profile():
    sim = SimulationMode()
    sim.enable()

    assert sim.activate(now=0.0) is False
    assert sim.state == ENABLED


def test_simulation_feeds_pressure_at_its_rate():
    sim = SimulationMode(rate_hz=1.0)
    sim.profile = [1000.0, 990.0, 980.0]
    sim.enable()
    sim.activate(now=0.0)

    assert sim.due(now=0.0) == 1000.0
    assert sim.due(now=0.5) is None
    assert sim.due(now=1.0) == 990.0
    assert sim.due(now=2.0) == 980.0
    assert sim.due(now=3.0) is None
    assert sim.finished is True


def test_disabling_simulation_stops_the_feed():
    sim = SimulationMode()
    sim.profile = [1000.0, 990.0]
    sim.enable()
    sim.activate(now=0.0)
    sim.disable()

    assert sim.state == OFF
    assert sim.due(now=5.0) is None


def test_pressure_profiles_are_read_forgivingly(tmp_path):
    target = tmp_path / "profile.csv"
    target.write_text("PRESSURE\n1013.25\n1000.0\n\nnot a number\n990.5,980.5\n")

    values = read_pressure_profile(str(target))

    assert values == [1013.25, 1000.0, 990.5, 980.5]


def test_the_full_simulation_sequence_reaches_the_rocket(tmp_path):
    profile = tmp_path / "profile.csv"
    profile.write_text("\n".join(["%0.2f" % v for v in [1013.0, 1000.0, 990.0]]))

    station, flight = build(tmp_path)
    station.simulation.load(str(profile))

    station.send("SIM_ENABLE", now=0.0)
    station.send("SIM_ACTIVATE", confirm="SIM", now=0.0)
    assert station.simulation.state == ACTIVE

    run(station, until=3.0)

    sent = [c for c in flight.commands_received if "SIMP" in c]
    assert len(sent) >= 3
    assert sent[0].strip() == "CMD,SIMP,1013.00"


def test_no_simulated_pressure_goes_out_while_inhibited(tmp_path):
    profile = tmp_path / "profile.csv"
    profile.write_text("1013.0\n1000.0\n")

    station, flight = build(tmp_path)
    station.simulation.load(str(profile))
    station.send("SIM_ENABLE", now=0.0)
    station.send("SIM_ACTIVATE", confirm="SIM", now=0.0)

    station.inhibit_transmit(now=0.0)
    run(station, until=3.0)

    assert not [c for c in flight.commands_received if "SIMP" in c]


# ------------------------------------------------------------ shutoff clock


def test_the_shutoff_clock_is_idle_before_launch(tmp_path):
    station, _ = build(tmp_path)
    station.send("START_TELEM", now=0.0)
    run(station, until=6.0)

    shutoff = station.shutoff(now=6.0)
    assert shutoff["armed"] is False
    assert shutoff["remaining"] is None


def test_the_shutoff_clock_starts_at_launch(tmp_path):
    station, _ = build(tmp_path)
    station.send("START_TELEM", now=0.0)
    run(station, until=20.0)

    assert station.launch_detected_at is not None
    shutoff = station.shutoff(now=20.0)
    assert shutoff["armed"] is True
    assert 0 < shutoff["remaining"] <= SHUTOFF_AFTER_LAUNCH_S
    assert shutoff["expired"] is False


def test_the_shutoff_clock_expires(tmp_path):
    station, _ = build(tmp_path)
    station.send("START_TELEM", now=0.0)
    run(station, until=20.0)

    late = station.launch_detected_at + SHUTOFF_AFTER_LAUNCH_S + 1.0
    assert station.shutoff(now=late)["expired"] is True


def test_launch_is_only_detected_once(tmp_path):
    station, flight = build(tmp_path)
    station.send("START_TELEM", now=0.0)
    run(station, until=20.0)
    first = station.launch_detected_at

    run(station, until=60.0, start=20.0)

    assert station.launch_detected_at == first


# --------------------------------------------------------- reject inspector


def test_rejected_packets_are_kept_for_inspection(tmp_path):
    station, _ = build(tmp_path)
    station.send("START_TELEM", now=0.0)
    run(station, until=10.0)

    station.sources["LORA"].faults.inject_bad_crc(3)
    station.sources["XBEE"].faults.inject_bad_crc(3)
    run(station, until=12.0, start=10.0)

    rejects = station.recent_rejects()
    assert rejects
    assert any("CRC mismatch" in " ".join(r["reasons"]) for r in rejects)
    assert all(r["raw"] for r in rejects)
    assert rejects[0]["received_at"] >= rejects[-1]["received_at"]


def test_the_reject_list_stays_bounded(tmp_path):
    station, _ = build(tmp_path)
    station.send("START_TELEM", now=0.0)
    run(station, until=10.0)

    station.sources["LORA"].faults.corrupt_probability = 1.0
    run(station, until=30.0, start=10.0)

    assert len(station.recent_rejects()) <= 12


# ------------------------------------------------------ pre clearance events


def test_events_before_clearance_are_kept_and_flushed(tmp_path):
    """Arming the uplink happens before the log exists. It must not vanish."""
    station, _ = build(tmp_path, armed=False)

    station.enable_transmit(now=1.0)
    station.send("ZERO_BARO", now=2.0)
    assert station.logger.armed is False

    # Clearance. The log opens and everything held so far is written into it.
    station.send("START_TELEM", now=3.0)
    assert station.logger.armed is True
    station.logger.close()

    events = (tmp_path / "Flight_055_events.log").read_text()
    assert "TX_ARMED" in events
    assert "PRE_CLEARANCE" in events


def test_packets_before_clearance_are_still_refused(tmp_path):
    from groundstation.packet import Severity

    from tests.test_packet import make_packet

    station, _ = build(tmp_path)
    assert (
        station.logger.log_packet("row", make_packet(), "LORA", Severity.OK, 1.0)
        is False
    )
    assert station.logger.refused_writes == 1


# ------------------------------------------------------------- http control


@pytest.fixture
def server(tmp_path):
    station = GroundStation(
        team_id="055", log_directory=str(tmp_path), require_crc=True
    )
    flight = SimulatedFlight(seed=5, pad_hold_s=3.0)
    station.add_source(SimulatedPath(flight, "LORA", seed=11), LINK1)
    runner, httpd = serve(station, "127.0.0.1", 0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield "http://127.0.0.1:%d" % httpd.server_address[1], station
    runner.stop()
    httpd.shutdown()
    httpd.server_close()


def call(url, path, body=None, method="POST"):
    data = json.dumps(body or {}).encode("utf-8")
    request = urllib.request.Request(
        url + path, data=data, method=method,
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=5) as response:
        return response.status, json.loads(response.read())


def test_the_command_table_is_served(server):
    url, _ = server
    with urllib.request.urlopen(url + "/commands", timeout=5) as response:
        table = json.loads(response.read())["commands"]

    keys = [c["key"] for c in table]
    assert "START_TELEM" in keys
    assert "GCU_FIRE" in keys
    assert [c for c in table if c["key"] == "GCU_FIRE"][0]["confirm_phrase"] == "FIRE"


def test_posting_a_command_while_inhibited_is_refused(server):
    url, station = server
    status, body = call(url, "/command", {"key": "ZERO_BARO"})

    assert status == 200
    assert body["status"] == FAILED
    assert "inhibited" in body["detail"]


def test_arming_over_http_then_sending(server):
    url, station = server
    call(url, "/transmit", {"enabled": True})
    status, body = call(url, "/command", {"key": "ZERO_BARO"})

    assert station.transmit_inhibited is False
    assert body["status"] != FAILED


def test_the_server_enforces_confirmation_not_the_page(server):
    """A hand crafted POST must be refused exactly like a button press is."""
    url, station = server
    call(url, "/transmit", {"enabled": True})

    status, body = call(url, "/command", {"key": "GCU_FIRE"})
    assert body["status"] == FAILED

    status, body = call(url, "/command", {"key": "GCU_FIRE", "confirm": "FIRE"})
    assert body["status"] == FAILED
    assert body["detail"] == "not armed"


def test_an_unknown_command_over_http_is_not_found(server):
    url, _ = server
    with pytest.raises(urllib.error.HTTPError) as error:
        call(url, "/command", {"key": "SELF_DESTRUCT"})

    assert error.value.code == 404


def test_a_command_post_with_no_key_is_rejected(server):
    url, _ = server
    with pytest.raises(urllib.error.HTTPError) as error:
        call(url, "/command", {})

    assert error.value.code == 400


def test_a_malformed_body_does_not_crash_the_server(server):
    url, _ = server
    request = urllib.request.Request(
        url + "/command", data=b"{not json", method="POST",
        headers={"Content-Type": "application/json"},
    )
    with pytest.raises(urllib.error.HTTPError) as error:
        urllib.request.urlopen(request, timeout=5)
    assert error.value.code == 400

    # Still alive afterwards.
    with urllib.request.urlopen(url + "/snapshot", timeout=5) as response:
        assert response.status == 200


def test_loading_a_missing_sim_profile_is_reported(server):
    url, _ = server
    with pytest.raises(urllib.error.HTTPError) as error:
        call(url, "/sim/profile", {"path": "/nowhere/at/all.csv"})

    assert error.value.code == 400


def test_control_state_reaches_the_payload(server):
    url, station = server
    call(url, "/transmit", {"enabled": True})

    with urllib.request.urlopen(url + "/snapshot", timeout=5) as response:
        payload = json.loads(response.read())

    assert payload["control"]["transmit_inhibited"] is False
    assert payload["control"]["channels"]["LORA"] == MAIN
    assert payload["control"]["simulation"]["state"] == OFF
    assert payload["shutoff"]["armed"] is False
    assert payload["rejects"] == []
