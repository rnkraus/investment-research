"""Check with synthetic headings which period each table column belongs to."""

from time import perf_counter

import pytest

from investment_research.modules.processing.pdf_table_columns import (
    is_label_part,
    is_sentence,
    name_columns,
)


@pytest.mark.parametrize(
    ("heading", "names"),
    [
        pytest.param("2031 2030", ("2031", "2030"), id="years"),
        pytest.param("Q2'31 Q1'31", ("Q2'31", "Q1'31"), id="quarters"),
        pytest.param("FQ2-31 FQ1-31", ("FQ2-31", "FQ1-31"), id="fiscal-quarters"),
        pytest.param(
            "Year Ended June 30,\n2031 2030",
            ("Year Ended June 30, 2031", "Year Ended June 30, 2030"),
            id="one-date-for-all-years",
        ),
        pytest.param(
            "Quarter Ended Year Ended\nMay\n3, February\n1,\nMay\n4,\nMay\n3,\nMay\n4,\n"
            "2031 2031 2030 2031 2030",
            (
                "Quarter Ended May 3, 2031",
                "Quarter Ended February 1, 2031",
                "Quarter Ended May 4, 2030",
                "Year Ended May 3, 2031",
                "Year Ended May 4, 2030",
            ),
            id="dates-over-many-lines",
        ),
        pytest.param(
            "Three Months Ended\nJune 30,\nSix Months Ended\nJune 30,\n2030 2031 2030 2031",
            (
                "Three Months Ended June 30, 2030",
                "Three Months Ended June 30, 2031",
                "Six Months Ended June 30, 2030",
                "Six Months Ended June 30, 2031",
            ),
            id="one-date-per-span",
        ),
        pytest.param(
            "3rd Qtr. 2nd Qtr. Nine Months Ended\nMay 28,\n2031\nMarch 1,\n2031\nMay 28,\n"
            "2031\nMay 29,\n2030",
            (
                "3rd Qtr. May 28, 2031",
                "2nd Qtr. March 1, 2031",
                "Nine Months Ended May 28, 2031",
                "Nine Months Ended May 29, 2030",
            ),
            id="single-quarters-before-a-longer-span",
        ),
        pytest.param(
            "Three Months Ended Year Ended\nJuly 1,\n2031\nJuly 2,\n2030 Change\nJuly 1,\n"
            "2031\nJuly 2,\n2030 Change",
            (
                "Three Months Ended July 1, 2031",
                "Three Months Ended July 2, 2030",
                "Change",
                "Year Ended July 1, 2031",
                "Year Ended July 2, 2030",
                "Change",
            ),
            id="change-columns",
        ),
    ],
)
def test_every_column_gets_its_period(heading: str, names: tuple[str, ...]) -> None:
    lines = heading.split("\n")

    assert name_columns(lines, len(names)) == names
    # Another number of values in the rows leaves the columns unclear.
    assert name_columns(lines, len(names) + 1) is None
    assert name_columns(lines, len(names) - 1) is None


@pytest.mark.parametrize(
    ("heading", "count"),
    [
        pytest.param("June 30, March 31, December 31,\n2031 2030", 2, id="more-dates-than-years"),
        pytest.param("June 30, March 31,\n2031", 2, id="one-year-for-two-dates"),
        pytest.param("2031 2030 2031 2030", 4, id="repeated-years-without-a-span"),
        pytest.param("Three Months Ended\n2031 2030 2031 2030", 4, id="one-span-for-two-groups"),
        pytest.param(
            "Three Months Ended Six Months Ended Year Ended\n2031 2030 2031 2030",
            4,
            id="more-spans-than-groups",
        ),
        pytest.param("Change\n2031 2030", 3, id="change-above-the-years"),
        pytest.param("30, June\n2031", 1, id="day-before-month"),
        pytest.param("June\n2031", 1, id="month-without-day"),
        pytest.param("June 30, 2031 Q2'31", 2, id="mixed-kinds"),
        pytest.param("Sales Costs", 2, id="no-period"),
    ],
)
def test_an_unclear_heading_names_no_column(heading: str, count: int) -> None:
    assert name_columns(heading.split("\n"), count) is None


def test_running_text_is_no_label() -> None:
    assert is_sentence("ended June 30, 2031.")
    assert is_sentence("Interest paid to related parties for the three months ended June 30,")
    assert not is_sentence("2nd Qtr. 1st Qtr.")
    assert not is_sentence("In millions, except per share amounts; not audited Q2'31 Q1'31")
    assert is_label_part("31, 2031 Three Months")
    assert is_label_part("2031")
    assert is_label_part("2, August 3,")
    assert not is_label_part("7")
    assert not is_label_part("7 of 9")
    assert not is_label_part("7 of 9 24.11.31, 19:10")
    assert not is_label_part("Halden Works Reports Results of its Fiscal Year 2031")


@pytest.mark.parametrize("line", ["June 30, 2031 " * 20_000, "Q1 " * 50_000, "3 months " * 30_000])
def test_hostile_headings_stay_fast(line: str) -> None:
    started = perf_counter()
    name_columns([line], 3)
    is_sentence(line)
    is_label_part(line)

    assert perf_counter() - started < 5
