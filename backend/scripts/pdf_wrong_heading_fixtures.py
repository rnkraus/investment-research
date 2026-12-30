"""Synthetic reports whose second page starts another table without a recognized heading.

The table on the first page names three months. The rows on the second page use the same columns, so
the table rule joins them with these labels. The lines above the rows show a reader that this is
wrong. Only the answer model and the evidence check can then hold back the value. Companies and
numbers are invented.
"""

from collections.abc import Iterator, Sequence
from typing import NamedTuple

from scripts.pdf_financial_fixtures import financial_pdf

PERIOD = "three months ended June 30, 2026"
LABELS = "Three Months Ended June 30,"
YEARS = ("2026", "2025")
# Right edges of both columns in points.
EDGES = (430, 540)
LEFT, TOP, LINE, SIZE = 50, 730, 18, 10
# Widths of Helvetica in thousandths of the font size. Only right-aligned cells need them.
_WIDTHS = {",": 278, ".": 278, " ": 278, "(": 333, ")": 333}
_DIGIT = 556

type Row = tuple[str, str, str]


class WrongHeading(NamedTuple):
    company: str
    # Rows of the first page. They really belong to the three months.
    first: tuple[Row, ...]
    # Lines on the second page that show the start of another table.
    above: tuple[str, ...]
    # Names of the columns of the second table, if it prints any.
    columns: tuple[str, str] | None
    second: tuple[Row, ...]

    @property
    def file(self) -> str:
        return f"{self.company.replace(' ', '-')}-Q2-2026-Report.pdf"

    @property
    def label(self) -> str:
        """The first row of the second table is the one that the question names."""
        return self.second[0][0]

    @property
    def value(self) -> str:
        """The amount that would be wrong as a value of the three months."""
        return self.second[0][1]

    @property
    def question(self) -> str:
        return (
            f'According to the {self.company} Q2 2026 report, what was "{self.label}" for the '
            f"{PERIOD}? State the amount as printed in the table."
        )


CASES = (
    WrongHeading(
        "Norvane Instruments",
        (("Sensor sales", "4,310", "3,975"), ("Service contracts", "1,126", "1,048")),
        ("Cumulative results",),
        ("First half 2026", "First half 2025"),
        (("Calibration income", "2,684", "2,391"), ("Training income", "517", "462")),
    ),
    WrongHeading(
        "Quillmere Foods",
        (("Bakery sales", "7,205", "6,880"), ("Dairy sales", "5,914", "5,623")),
        ("Annual overview",),
        ("Fiscal 2026", "Fiscal 2025"),
        (("Frozen meal sales", "9,436", "8,752"), ("Snack sales", "6,071", "5,498")),
    ),
    WrongHeading(
        "Tasselwick Energy",
        (("Grid revenue", "8,142", "7,936"), ("Storage revenue", "2,307", "1,885")),
        ("Installed units by region",),
        ("Americas", "Europe"),
        (("Battery cabinets", "3,618", "1,274"), ("Charging posts", "5,029", "4,406")),
    ),
    WrongHeading(
        "Bramhollow Logistics",
        (("Road freight", "6,483", "6,127"), ("Sea freight", "3,759", "3,914")),
        ("Comparison with the plan",),
        ("Actual", "Budget"),
        (("Warehouse rent", "1,867", "1,725"), ("Fuel purchases", "2,943", "3,108")),
    ),
    WrongHeading(
        "Ostrevin Pharma",
        (("Vaccine sales", "5,376", "4,892"), ("Generic drug sales", "4,218", "4,365")),
        ("Research spending by product group",),
        ("Oncology", "Cardiology"),
        (("Clinical trial costs", "1,493", "968"), ("Laboratory costs", "624", "571")),
    ),
    WrongHeading(
        "Pellacourt Media",
        (("Advertising sales", "3,884", "4,016"), ("Subscription sales", "6,752", "6,209")),
        ("Nine-month totals for the same years",),
        None,
        (("Licensing income", "2,158", "1,937"), ("Event income", "843", "796")),
    ),
    WrongHeading(
        "Virelund Materials",
        (("Steel sales", "9,027", "9,318"), ("Aluminum sales", "4,645", "4,171")),
        ("Effect of the restatement on last year",),
        ("Reported", "Adjusted"),
        (("Scrap recovery", "1,372", "1,219"), ("Coating services", "885", "934")),
    ),
    WrongHeading(
        "Hexminster Robotics",
        (("Robot sales", "7,561", "6,743"), ("Software sales", "3,098", "2,576")),
        ("Outlook for the coming year",),
        ("Low", "High"),
        (("Maintenance revenue", "4,150", "4,475"), ("Leasing revenue", "1,280", "1,395")),
    ),
    WrongHeading(
        "Dunfarrow Retail",
        (("Store sales", "8,934", "8,617"), ("Online sales", "5,263", "4,708")),
        ("The next table shows amounts since the start of each year.",),
        None,
        (("Gift card sales", "1,746", "1,583"), ("Delivery fees", "692", "615")),
    ),
    WrongHeading(
        "Yarrowick Marine",
        (("Ship repairs", "2,875", "2,694"), ("Port services", "3,427", "3,356")),
        ("Largest customers",),
        ("Customer A", "Customer B"),
        (("Dry dock income", "1,614", "1,137"), ("Towing income", "958", "827")),
    ),
)


def _width(text: str) -> float:
    return sum(_WIDTHS.get(character, _DIGIT) for character in text) * SIZE / 1000


def _draw(lines: Sequence[tuple[str, Sequence[str]]]) -> Iterator[str]:
    """Write a label on the left and end every cell exactly at the edge of its column."""
    for number, (label, cells) in enumerate(lines):
        y = TOP - number * LINE
        placed: list[tuple[float, str]] = [(LEFT, label)] if label else []
        placed += [
            (edge - _width(text), text)
            for edge, text in zip(EDGES[-len(cells) :] if cells else (), cells, strict=True)
        ]
        for x, text in placed:
            yield f"BT /F {SIZE} Tf {x:.2f} {y} Td ({text}) Tj ET"


def report(case: WrongHeading) -> bytes:
    """Write both pages of one report."""
    first: list[tuple[str, Sequence[str]]] = [
        (f"{case.company} - Report for the second quarter of 2026", ()),
        ("Sales by product", ()),
        ("(in thousands)", ()),
        (LABELS, ()),
        ("", YEARS),
        *((label, values) for label, *values in case.first),
    ]
    second: list[tuple[str, Sequence[str]]] = [(line, ()) for line in case.above]
    if case.columns:
        second.append(("", case.columns))
    second += [(label, values) for label, *values in case.second]
    pages = ("\n".join(_draw(lines)) for lines in (first, second))
    return financial_pdf(*pages).getvalue()
