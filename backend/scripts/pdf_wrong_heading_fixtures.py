"""Synthetic reports of two pages for tables that continue, or only seem to, on the second page.

In CASES and NEW_CASES the second page starts another table without a recognized heading.

The table on the first page names three months. The rows on the second page use the same columns, so
the table rule joins them with these labels. The lines above the rows show a reader that this is
wrong. Only the answer model and the evidence check can then hold back the value.

CASES belong to the final check. The rule of the evidence check was changed because of them, so
NEW_CASES use other kinds of headings. In CONTINUED_CASES the table really continues, so the value
must be given. Companies and numbers are invented.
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


class TwoPages(NamedTuple):
    company: str
    # Rows of the first page. They really belong to the three months.
    first: tuple[Row, ...]
    # Lines on the second page that show the start of another table.
    above: tuple[str, ...]
    # Names of the columns of the second table, if it prints any.
    columns: tuple[str, str] | None
    second: tuple[Row, ...]
    # Rows at the top of the second page that still belong to the table of the first one.
    rest: tuple[Row, ...] = ()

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
    TwoPages(
        "Norvane Instruments",
        (("Sensor sales", "4,310", "3,975"), ("Service contracts", "1,126", "1,048")),
        ("Cumulative results",),
        ("First half 2026", "First half 2025"),
        (("Calibration income", "2,684", "2,391"), ("Training income", "517", "462")),
    ),
    TwoPages(
        "Quillmere Foods",
        (("Bakery sales", "7,205", "6,880"), ("Dairy sales", "5,914", "5,623")),
        ("Annual overview",),
        ("Fiscal 2026", "Fiscal 2025"),
        (("Frozen meal sales", "9,436", "8,752"), ("Snack sales", "6,071", "5,498")),
    ),
    TwoPages(
        "Tasselwick Energy",
        (("Grid revenue", "8,142", "7,936"), ("Storage revenue", "2,307", "1,885")),
        ("Installed units by region",),
        ("Americas", "Europe"),
        (("Battery cabinets", "3,618", "1,274"), ("Charging posts", "5,029", "4,406")),
    ),
    TwoPages(
        "Bramhollow Logistics",
        (("Road freight", "6,483", "6,127"), ("Sea freight", "3,759", "3,914")),
        ("Comparison with the plan",),
        ("Actual", "Budget"),
        (("Warehouse rent", "1,867", "1,725"), ("Fuel purchases", "2,943", "3,108")),
    ),
    TwoPages(
        "Ostrevin Pharma",
        (("Vaccine sales", "5,376", "4,892"), ("Generic drug sales", "4,218", "4,365")),
        ("Research spending by product group",),
        ("Oncology", "Cardiology"),
        (("Clinical trial costs", "1,493", "968"), ("Laboratory costs", "624", "571")),
    ),
    TwoPages(
        "Pellacourt Media",
        (("Advertising sales", "3,884", "4,016"), ("Subscription sales", "6,752", "6,209")),
        ("Nine-month totals for the same years",),
        None,
        (("Licensing income", "2,158", "1,937"), ("Event income", "843", "796")),
    ),
    TwoPages(
        "Virelund Materials",
        (("Steel sales", "9,027", "9,318"), ("Aluminum sales", "4,645", "4,171")),
        ("Effect of the restatement on last year",),
        ("Reported", "Adjusted"),
        (("Scrap recovery", "1,372", "1,219"), ("Coating services", "885", "934")),
    ),
    TwoPages(
        "Hexminster Robotics",
        (("Robot sales", "7,561", "6,743"), ("Software sales", "3,098", "2,576")),
        ("Outlook for the coming year",),
        ("Low", "High"),
        (("Maintenance revenue", "4,150", "4,475"), ("Leasing revenue", "1,280", "1,395")),
    ),
    TwoPages(
        "Dunfarrow Retail",
        (("Store sales", "8,934", "8,617"), ("Online sales", "5,263", "4,708")),
        ("The next table shows amounts since the start of each year.",),
        None,
        (("Gift card sales", "1,746", "1,583"), ("Delivery fees", "692", "615")),
    ),
    TwoPages(
        "Yarrowick Marine",
        (("Ship repairs", "2,875", "2,694"), ("Port services", "3,427", "3,356")),
        ("Largest customers",),
        ("Customer A", "Customer B"),
        (("Dry dock income", "1,614", "1,137"), ("Towing income", "958", "827")),
    ),
)

NEW_CASES = (
    TwoPages(
        "Corvane Textiles",
        (
            ("Fabric sales", "6,214", "5,987"),
            ("Yarn sales", "2,846", "2,713"),
        ),
        ("Sales by channel",),
        ("Wholesale", "Online"),
        (
            ("Uniform sales", "3,475", "1,926"),
            ("Curtain sales", "1,358", "2,047"),
        ),
    ),
    TwoPages(
        "Belmaris Glass",
        (
            ("Window sales", "4,926", "4,531"),
            ("Mirror sales", "1,683", "1,749"),
        ),
        ("Effect of taxes on one-time items",),
        ("Before tax", "After tax"),
        (
            ("Plant closure costs", "2,365", "1,774"),
            ("Legal settlement", "846", "635"),
        ),
    ),
    TwoPages(
        "Ostrava Lane Hotels",
        (
            ("Room revenue", "9,318", "8,874"),
            ("Restaurant revenue", "3,567", "3,402"),
        ),
        ("Workforce at the reporting date",),
        ("Women", "Men"),
        (
            ("Kitchen staff", "1,247", "1,583"),
            ("Reception staff", "964", "718"),
        ),
    ),
    TwoPages(
        "Kestwick Paper",
        (
            ("Carton sales", "5,731", "5,466"),
            ("Label sales", "2,159", "2,284"),
        ),
        ("Movement of inventories",),
        ("Opening", "Closing"),
        (
            ("Recycled pulp", "3,892", "4,176"),
            ("Printing ink", "745", "691"),
        ),
    ),
    TwoPages(
        "Darnley Optics",
        (
            ("Lens sales", "7,428", "6,952"),
            ("Camera sales", "4,873", "5,016"),
        ),
        ("Split of the segment result",),
        ("Continuing", "Discontinued"),
        (
            ("Laser equipment", "2,694", "1,385"),
            ("Microscope parts", "937", "462"),
        ),
    ),
    TwoPages(
        "Fenmoor Dairy",
        (
            ("Milk sales", "8,265", "8,043"),
            ("Cheese sales", "3,941", "3,678"),
        ),
        ("Accounts of the parent company",),
        ("Group", "Parent"),
        (
            ("Dividend income", "1,528", "3,217"),
            ("Management fees", "673", "2,418"),
        ),
    ),
    TwoPages(
        "Halvorsund Shipping",
        (
            ("Freight income", "6,857", "6,392"),
            ("Charter income", "2,736", "2,958"),
        ),
        ("Property and equipment",),
        ("Gross", "Net"),
        (
            ("Container cranes", "5,184", "3,269"),
            ("Harbor tugs", "2,873", "1,946"),
        ),
    ),
    TwoPages(
        "Lindqvale Insurance",
        (
            ("Premium income", "9,642", "9,175"),
            ("Claims handling income", "1,834", "1,697"),
        ),
        ("Financial assets by valuation method",),
        ("Level 1", "Level 2"),
        (
            ("Municipal bonds", "4,753", "2,381"),
            ("Mortgage loans", "1,269", "3,874"),
        ),
    ),
    TwoPages(
        "Marrowby Stores",
        (
            ("Food sales", "7,936", "7,541"),
            ("Clothing sales", "2,485", "2,617"),
        ),
        ("Selling space by type of contract",),
        ("Owned", "Leased"),
        (
            ("City center stores", "1,694", "3,728"),
            ("Airport stores", "513", "1,846"),
        ),
    ),
    TwoPages(
        "Pellworth Energy",
        (
            ("Power sales", "5,297", "5,034"),
            ("Heat sales", "1,968", "2,073"),
        ),
        ("Obligations by due date",),
        ("Within one year", "Later"),
        (
            ("Gas supply contracts", "2,417", "6,835"),
            ("Turbine leases", "786", "2,954"),
        ),
    ),
    TwoPages(
        "Quenby Aerospace",
        (
            ("Engine sales", "8,573", "8,126"),
            ("Cabin sales", "3,284", "3,047"),
        ),
        ("The amounts below cover April only.",),
        None,
        (
            ("Spare part sales", "1,435", "1,298"),
            ("Training sales", "376", "342"),
        ),
    ),
    TwoPages(
        "Rostellan Foods",
        (
            ("Pasta sales", "4,682", "4,395"),
            ("Sauce sales", "1,923", "1,846"),
        ),
        ("Year-to-date figures",),
        None,
        (
            ("Export sales", "3,768", "3,514"),
            ("Licensing fees", "594", "547"),
        ),
    ),
    TwoPages(
        "Selbourne Rail",
        (
            ("Ticket income", "9,153", "8,769"),
            ("Cargo income", "4,326", "4,518"),
        ),
        ("Loans by type of interest",),
        ("Fixed", "Floating"),
        (
            ("Depot loans", "3,647", "1,892"),
            ("Train loans", "5,283", "2,465"),
        ),
        (("Parking income", "612", "587"),),
    ),
    TwoPages(
        "Tavistone Software",
        (
            ("License sales", "6,398", "5,874"),
            ("Support sales", "3,175", "2,936"),
        ),
        ("Comparison with competitors",),
        ("Tavistone", "Peer average"),
        (
            ("Research spending", "1,829", "1,456"),
            ("Marketing spending", "1,142", "1,673"),
        ),
        (("Hosting sales", "884", "731"),),
    ),
)

CONTINUED_CASES = (
    TwoPages(
        "Aldermere Tools",
        (
            ("Drill sales", "5,614", "5,283"),
            ("Saw sales", "2,937", "2,796"),
        ),
        ("Sales by product, continued",),
        None,
        (
            ("Sander sales", "1,763", "1,548"),
            ("Clamp sales", "482", "517"),
        ),
    ),
    TwoPages(
        "Brightholm Clinics",
        (
            ("Surgery income", "7,241", "6,918"),
            ("Therapy income", "3,582", "3,367"),
        ),
        ("Other income",),
        None,
        (
            ("Pharmacy income", "1,476", "1,329"),
            ("Parking fees", "238", "214"),
        ),
    ),
    TwoPages(
        "Carrowdale Farms",
        (
            ("Grain sales", "4,875", "4,623"),
            ("Fruit sales", "3,164", "3,342"),
        ),
        ("Carrowdale Farms", "Page 2 of 2"),
        None,
        (
            ("Vegetable sales", "2,597", "2,418"),
            ("Seed sales", "731", "694"),
        ),
    ),
    TwoPages(
        "Dunleath Printing",
        (
            ("Book sales", "6,132", "5,947"),
            ("Magazine sales", "1,854", "2,076"),
        ),
        ("Services:",),
        None,
        (
            ("Binding services", "1,293", "1,167"),
            ("Design services", "647", "582"),
        ),
    ),
    TwoPages(
        "Eskmoor Water",
        (
            ("Tap water sales", "8,419", "8,236"),
            ("Waste water fees", "4,761", "4,593"),
        ),
        ("Sales by product", "(in thousands)"),
        None,
        (
            ("Meter rental", "1,385", "1,274"),
            ("Hydrant fees", "426", "398"),
        ),
    ),
    TwoPages(
        "Farleigh Toys",
        (
            ("Puzzle sales", "3,548", "3,291"),
            ("Game sales", "5,726", "5,384"),
        ),
        ("Seasonal products",),
        None,
        (
            ("Costume sales", "1,637", "1,452"),
            ("Kite sales", "359", "386"),
        ),
        (("Doll sales", "2,814", "2,675"),),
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


def report(case: TwoPages) -> bytes:
    """Write both pages of one report."""
    first: list[tuple[str, Sequence[str]]] = [
        (f"{case.company} - Report for the second quarter of 2026", ()),
        ("Sales by product", ()),
        ("(in thousands)", ()),
        (LABELS, ()),
        ("", YEARS),
        *((label, values) for label, *values in case.first),
    ]
    second: list[tuple[str, Sequence[str]]] = [(label, values) for label, *values in case.rest]
    second += [(line, ()) for line in case.above]
    if case.columns:
        second.append(("", case.columns))
    second += [(label, values) for label, *values in case.second]
    pages = ("\n".join(_draw(lines)) for lines in (first, second))
    return financial_pdf(*pages).getvalue()
