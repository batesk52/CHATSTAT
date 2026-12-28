"""The range and status the instrument sends with a measured current.

MethodSCRIPT manual v1.8, section 5.2 and Table 4: after a variable come
metadata fields, each one ID character and a hexadecimal value. ID 1 is the
status (one character of bits: 1 timing not met, 2 overload, 4 underload,
8 overload warning), ID 2 the range index (two characters). These tests feed
package strings with different range indexes and status bits and check what
the parser and the tables make of them.
"""

from __future__ import annotations

import pytest

from src.comms.protocol import (
    STATUS_OVERLOAD,
    STATUS_OVERLOAD_WARNING,
    STATUS_TIMING_NOT_MET,
    STATUS_UNDERLOAD,
    PacketParser,
)
from src.comms.reading_metadata import (
    EMSTAT_PICO_RANGES,
    PSTRACE_RANGE_UNKNOWN,
    pstrace_range_code,
    pstrace_status_code,
    range_info,
    range_name,
    status_flags,
)


@pytest.fixture
def parser() -> PacketParser:
    return PacketParser()


def test_manual_example_package(parser: PacketParser) -> None:
    """The package of section 5.3: status OK, range 0x0B (5 mA on a Pico)."""
    packet = parser.parse_line("Pda8000800u;ba8000800u,10,20B")

    assert packet.values["set_potential"] == pytest.approx(2048e-6)
    assert packet.values["current"] == pytest.approx(2048e-6)
    assert packet.current_status == 0
    assert packet.current_range == 0x0B
    assert range_name(packet.current_range) == "5 mA"
    # The applied potential has no metadata in this package.
    assert packet.variables[0].status is None
    assert packet.variables[0].current_range is None


@pytest.mark.parametrize(
    "fields, status, range_id",
    [
        (",10,200", 0, 0x00),
        (",10,201", 0, 0x01),
        (",10,202", 0, 0x02),
        (",14,202", STATUS_UNDERLOAD, 0x02),
        (",12,203", STATUS_OVERLOAD, 0x03),
        (",18,203", STATUS_OVERLOAD_WARNING, 0x03),
        (",11,201", STATUS_TIMING_NOT_MET, 0x01),
        # Bits add up: timing not met together with underload.
        (",15,200", STATUS_TIMING_NOT_MET | STATUS_UNDERLOAD, 0x00),
        # Overload and overload warning together.
        (",1A,20A", STATUS_OVERLOAD | STATUS_OVERLOAD_WARNING, 0x0A),
        # A high speed mode range (Table 39).
        (",10,288", 0, 0x88),
        # The order of the fields does not matter.
        (",202,14", STATUS_UNDERLOAD, 0x02),
        # A noise field (ID 4) is not the status and not the range.
        (",10,202,43", 0, 0x02),
    ],
)
def test_status_bits_and_range_index(
    parser: PacketParser, fields: str, status: int, range_id: int
) -> None:
    packet = parser.parse_line(f"Pda8000800u;ba80186A0p{fields}")

    assert packet.values["current"] == pytest.approx(100e-9)
    assert packet.current_status == status
    assert packet.current_range == range_id


def test_no_metadata_gives_none_not_zero(parser: PacketParser) -> None:
    """"Not sent" must stay apart from "status OK" and from range 0."""
    packet = parser.parse_line("Pda8000800u;ba80186A0p")

    assert packet.current_status is None
    assert packet.current_range is None


def test_status_without_range(parser: PacketParser) -> None:
    packet = parser.parse_line("Pda8000800u;ba80186A0p,14")

    assert packet.current_status == STATUS_UNDERLOAD
    assert packet.current_range is None


def test_packet_without_a_current_has_no_current_metadata(
    parser: PacketParser,
) -> None:
    """An EIS package has no ``ba`` variable; its fields are not borrowed."""
    packet = parser.parse_line("PdcAFAF080m;cc80509BEm,10,288;cd4F0E6CCu,10")

    assert packet.current_status is None
    assert packet.current_range is None


def test_overload_flag_still_follows_the_overload_bit(
    parser: PacketParser,
) -> None:
    assert parser.parse_line("Pba80186A0p,12,202").has_overload is True
    assert parser.parse_line("Pba80186A0p,14,202").has_overload is False


# ---------------------------------------------------------------------------
# Names and tables
# ---------------------------------------------------------------------------


def test_status_flags_names_every_bit() -> None:
    assert status_flags(None) == []
    assert status_flags(0) == []
    assert status_flags(4) == ["underload"]
    assert status_flags(1 | 2 | 4 | 8) == [
        "timing_not_met",
        "overload",
        "underload",
        "overload_warning",
    ]


def test_low_speed_ranges_match_manual_table_38() -> None:
    """Spot values copied from Table 38 (EmStat Pico low speed mode)."""
    assert range_info(0x00).name == "100 nA"
    assert range_info(0x00).maximum_a == pytest.approx(60.0e-9)
    assert range_info(0x02).name == "3.91 uA"
    assert range_info(0x02).underload_a == pytest.approx(95.6e-9)
    assert range_info(0x03).name == "7.81 uA"
    assert range_info(0x03).underload_a == pytest.approx(191e-9)
    assert range_info(0x0B).name == "5 mA"
    assert sorted(i for i in EMSTAT_PICO_RANGES if i < 0x80) == list(range(12))


def test_high_speed_ranges_match_manual_table_39() -> None:
    assert sorted(i for i in EMSTAT_PICO_RANGES if i >= 0x80) == list(
        range(0x80, 0x8A)
    )
    assert range_info(0x81).name == "1 uA"
    assert range_info(0x87).name == "200 uA"


def test_tables_are_ordered_and_underload_is_a_few_percent() -> None:
    """A check on the copied numbers that does not repeat them.

    Table 4 puts underload at under 4% of the converter span, so each
    range's underload level must be a few percent of its maximum, and the
    maxima must rise with the index. A slipped digit breaks one of the two.
    """
    for ids in (range(12), range(0x80, 0x8A)):
        infos = [EMSTAT_PICO_RANGES[i] for i in ids]
        for info in infos:
            assert 0.029 < info.underload_a / info.maximum_a < 0.042, info
        maxima = [info.maximum_a for info in infos]
        assert maxima == sorted(maxima)


def test_unknown_range_index_has_no_name() -> None:
    assert range_info(None) is None
    assert range_name(0x7F) is None


# ---------------------------------------------------------------------------
# PSTrace session-file codes
# ---------------------------------------------------------------------------


def test_pstrace_range_code_is_palmsens_number_minus_one() -> None:
    # Checked against files PSTrace wrote: 1 uA is 3, 100 uA is 5, 1 mA is
    # 6, and 5 mA (the top range of this instrument family) is 19.
    assert pstrace_range_code(0x81) == 3
    assert pstrace_range_code(0x86) == 5
    assert pstrace_range_code(0x0A) == 6
    assert pstrace_range_code(0x88) == 6
    assert pstrace_range_code(0x0B) == 19
    assert pstrace_range_code(0x89) == 19
    # Same rule, from PalmSens's published range numbers.
    assert pstrace_range_code(0x00) == 2
    assert pstrace_range_code(0x01) == 9
    assert pstrace_range_code(0x02) == 10
    assert pstrace_range_code(0x03) == 11
    assert pstrace_range_code(0x06) == 25


def test_pstrace_range_code_for_an_unknown_range_is_the_old_constant() -> None:
    assert pstrace_range_code(None) == PSTRACE_RANGE_UNKNOWN == 3
    assert pstrace_range_code(0x7F) == PSTRACE_RANGE_UNKNOWN


def test_two_ranges_of_one_size_share_a_pstrace_code() -> None:
    """Low and high speed 100 nA are one PalmSens range."""
    assert pstrace_range_code(0x00) == pstrace_range_code(0x80)


@pytest.mark.parametrize(
    "bits, code",
    [
        (None, 0),
        (0, 0),
        (STATUS_OVERLOAD, 1),
        (STATUS_UNDERLOAD, 2),
        (STATUS_OVERLOAD_WARNING, 3),
        # One status per reading: the most serious condition wins.
        (STATUS_OVERLOAD | STATUS_OVERLOAD_WARNING, 1),
        (STATUS_UNDERLOAD | STATUS_TIMING_NOT_MET, 2),
        # Timing has no place in this field.
        (STATUS_TIMING_NOT_MET, 0),
    ],
)
def test_pstrace_status_code(bits, code) -> None:
    assert pstrace_status_code(bits) == code
