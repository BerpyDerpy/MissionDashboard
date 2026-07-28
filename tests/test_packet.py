"""Tests for the Annexure-2 packet codec.

The important ones are at the bottom: decode() must never raise, whatever it is
handed, because a single malformed packet must not be able to break the live
view or the chart history.
"""

import random
import string

from groundstation.packet import (
    CRC_MARKER,
    STATE_NAMES,
    DecodeResult,
    Severity,
    TelemetryPacket,
    crc16_ccitt,
    decode,
    encode,
    parse_optional_data,
)

GOOD = (
    "055,12.4,124,1204.55,876.21,14.30,11.82,09:41:22,17.385000,78.486700,"
    "1210.40,11,0.120,-0.340,9.790,2.10,3,PITCH:2.4;ROLL:-1.1;YAW:181.0"
)


def make_packet(**overrides):
    values = dict(
        team_id="055",
        timestamp=12.4,
        packet_count=124,
        fsw_state=3,
        altitude=1204.55,
        pressure=876.21,
        temperature=14.3,
        voltage=11.82,
        gnss_time="09:41:22",
        gnss_lat=17.385,
        gnss_lon=78.4867,
        gnss_alt=1210.4,
        gnss_sats=11,
        accel_x=0.12,
        accel_y=-0.34,
        accel_z=9.79,
        gyro_spin_rate=2.1,
        pitch=2.4,
        roll=-1.1,
        yaw=181.0,
    )
    values.update(overrides)
    return TelemetryPacket(**values)


# ---------------------------------------------------------------- happy path


def test_decodes_a_good_row():
    result = decode(GOOD)

    assert result.severity == Severity.OK
    assert result.usable
    assert result.packet.team_id == "055"
    assert result.packet.timestamp == 12.4
    assert result.packet.packet_count == 124
    assert result.packet.altitude == 1204.55
    assert result.packet.gnss_sats == 11
    assert result.packet.fsw_state == 3
    assert result.packet.state_name == "ASCENT"
    assert result.packet.pitch == 2.4
    assert result.packet.roll == -1.1
    assert result.packet.yaw == 181.0


def test_round_trips_through_encode():
    original = decode(GOOD).packet
    again = decode(encode(original)).packet

    assert again == original


def test_all_eight_states_decode():
    for code, name in STATE_NAMES.items():
        row = GOOD.replace(",3,PITCH", ",%d,PITCH" % code)
        result = decode(row)
        assert result.usable
        assert result.packet.fsw_state == code
        assert result.packet.state_name == name


def test_missing_optional_values_round_trip_as_none():
    packet = make_packet(temperature=None, gnss_sats=None, pitch=None)
    result = decode(encode(packet))

    assert result.usable
    assert result.packet.temperature is None
    assert result.packet.gnss_sats is None
    assert result.packet.pitch is None


# --------------------------------------------------------------- OPTIONAL_DATA


def test_optional_data_keeps_unknown_keys():
    row = GOOD + ";KALT:1204.9;MODE:SIM;BATTLOW"
    packet = decode(row).packet

    assert packet.optional["KALT"] == "1204.9"
    assert packet.optional["MODE"] == "SIM"
    assert packet.optional["BATTLOW"] == ""


def test_optional_data_tolerates_junk_segments():
    values, issues = parse_optional_data(";;PITCH:1.0;;;ROLL:2.0;;")

    assert values == {"PITCH": "1.0", "ROLL": "2.0"}
    assert all(i.severity == Severity.OK for i in issues)


def test_optional_data_bare_flag_is_not_an_error():
    values, issues = parse_optional_data("ARMED;PITCH:1.0")

    assert values["ARMED"] == ""
    assert max([i.severity for i in issues]) == Severity.OK


def test_optional_data_splits_on_first_colon_only():
    values, _ = parse_optional_data("GPSFIX:09:41:22")

    assert values["GPSFIX"] == "09:41:22"


def test_optional_data_duplicate_key_keeps_last_and_flags():
    values, issues = parse_optional_data("PITCH:1.0;PITCH:9.9")

    assert values["PITCH"] == "9.9"
    assert any(i.severity == Severity.SUSPECT for i in issues)


def test_optional_data_empty_key_is_skipped():
    values, issues = parse_optional_data(":5.0;PITCH:1.0")

    assert "PITCH" in values
    assert len(values) == 1
    assert any(i.severity == Severity.SUSPECT for i in issues)


def test_non_numeric_attitude_is_suspect_not_fatal():
    row = GOOD.replace("PITCH:2.4", "PITCH:abc")
    result = decode(row)

    assert result.usable
    assert result.severity == Severity.SUSPECT
    assert result.packet.pitch is None
    assert result.packet.roll == -1.1


def test_extra_commas_fold_into_optional_data():
    row = GOOD + ";NOTE:a,b,c"
    result = decode(row)

    assert result.usable
    assert result.severity == Severity.SUSPECT
    assert result.packet.altitude == 1204.55
    assert result.packet.optional["NOTE"] == "a,b,c"


# ------------------------------------------------------------------------ CRC


def test_crc_round_trips_and_verifies():
    packet = make_packet()
    row = encode(packet, with_crc=True)
    result = decode(row)

    assert CRC_MARKER in row
    assert result.usable
    assert result.crc_verified
    assert result.severity == Severity.OK


def test_absent_crc_is_unverified_not_bad():
    result = decode(GOOD)

    assert result.severity == Severity.OK
    assert result.crc_verified is False


def test_corrupted_row_with_crc_is_rejected():
    row = encode(make_packet(), with_crc=True)
    corrupted = row.replace("1204.55", "1204.66")
    result = decode(corrupted)

    assert result.severity == Severity.REJECT
    assert result.packet is None
    assert any("CRC mismatch" in r for r in result.reasons())


def test_non_hex_crc_is_suspect_not_a_crash():
    row = encode(make_packet()) + CRC_MARKER + "ZZZZ"
    result = decode(row)

    assert result.usable
    assert result.crc_verified is False
    assert result.severity == Severity.SUSPECT


def test_missing_crc_is_suspect_when_required():
    result = decode(GOOD, require_crc=True)

    assert result.usable
    assert result.severity == Severity.SUSPECT
    assert any("expected" in r for r in result.reasons())


def test_damaged_crc_marker_does_not_pass_clean_when_required():
    # A mutation that destroys the ';CRC:' marker would otherwise decode as a
    # clean unverified row. With require_crc it is correctly marked suspect.
    row = encode(make_packet(), with_crc=True).replace(CRC_MARKER, ";CRZ:")
    result = decode(row, require_crc=True)

    assert result.severity == Severity.SUSPECT


def test_crc16_matches_known_vector():
    # CRC-16/CCITT-FALSE of "123456789" is 0x29B1.
    assert crc16_ccitt(b"123456789") == 0x29B1


# ------------------------------------------------------------------ rejection


def test_short_row_is_rejected():
    result = decode("055,12.4,124")

    assert result.severity == Severity.REJECT
    assert result.packet is None


def test_empty_row_is_rejected():
    for row in ["", "   ", "\n"]:
        assert decode(row).severity == Severity.REJECT


def test_non_string_input_is_rejected_not_raised():
    for value in [None, 42, b"055,1,2", ["055"]]:
        result = decode(value)
        assert isinstance(result, DecodeResult)
        assert result.severity == Severity.REJECT


def test_bad_critical_field_rejects_the_row():
    for broken in [
        GOOD.replace("055,12.4", ",12.4"),
        GOOD.replace("055,12.4", "055,xx"),
        GOOD.replace(",124,", ",abc,"),
        GOOD.replace(",3,PITCH", ",9,PITCH"),
    ]:
        result = decode(broken)
        assert result.severity == Severity.REJECT
        assert result.packet is None


def test_bad_non_critical_field_keeps_the_packet():
    row = GOOD.replace(",14.30,", ",garbage,")
    result = decode(row)

    assert result.usable
    assert result.severity == Severity.SUSPECT
    assert result.packet.temperature is None
    # The whole point: altitude survives a corrupt temperature.
    assert result.packet.altitude == 1204.55
    assert result.packet.voltage == 11.82


def test_out_of_range_value_is_suspect_but_shown():
    row = GOOD.replace(",876.21,", ",99999.00,")
    result = decode(row)

    assert result.usable
    assert result.severity == Severity.SUSPECT
    assert result.packet.pressure == 99999.0


def test_unexpected_team_id_is_flagged_but_usable():
    row = GOOD.replace("055,", "099,", 1)
    result = decode(row, expected_team_id="055")

    assert result.usable
    assert result.severity == Severity.SUSPECT
    assert any("TEAM_ID" in r for r in result.reasons())


def test_matching_team_id_is_clean():
    assert decode(GOOD, expected_team_id="055").severity == Severity.OK


def test_malformed_gnss_time_is_kept_as_text():
    row = GOOD.replace("09:41:22", "not-a-time")
    result = decode(row)

    assert result.usable
    assert result.packet.gnss_time == "not-a-time"


# ------------------------------------------------------- never break the view


def test_every_truncation_of_a_good_row_is_safe():
    row = encode(make_packet(), with_crc=True)
    for cut in range(len(row) + 1):
        result = decode(row[:cut])
        assert isinstance(result, DecodeResult)
        if result.packet is None:
            assert result.severity == Severity.REJECT


def test_random_mutations_never_raise():
    rng = random.Random(20260728)
    row = encode(make_packet(), with_crc=True)
    alphabet = string.printable

    for _ in range(4000):
        chars = list(row)
        for _ in range(rng.randint(1, 8)):
            index = rng.randrange(len(chars))
            action = rng.choice(["replace", "delete", "insert"])
            if action == "replace":
                chars[index] = rng.choice(alphabet)
            elif action == "delete":
                del chars[index]
            else:
                chars.insert(index, rng.choice(alphabet))

        result = decode("".join(chars))
        assert isinstance(result, DecodeResult)
        # A usable packet must always carry every critical field.
        if result.usable:
            assert result.packet.team_id != ""
            assert result.packet.timestamp is not None
            assert result.packet.packet_count is not None
            assert result.packet.fsw_state in STATE_NAMES


def test_rejected_rows_expose_the_raw_text_for_the_inspector():
    result = decode("055,not,a,valid,row")

    assert result.packet is None
    assert result.raw == "055,not,a,valid,row"
    assert result.reasons()
