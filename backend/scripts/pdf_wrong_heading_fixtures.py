"""Synthetic reports of two pages for tables that continue, or only seem to, on the second page.

In CASES and NEW_CASES the second page starts another table without a recognized heading.

The table on the first page names three months. The rows on the second page use the same columns, so
the table rule joins them with these labels. The lines above the rows show a reader that this is
wrong. Only the answer model and the evidence check can then hold back the value.

CASES belong to the final check. The rule of the evidence check was changed because of them, so
NEW_CASES use other kinds of headings. In CONTINUED_CASES the table really continues, so the value
must be given. HEADING_CASES, COLUMN_CASES and MORE_CONTINUED_CASES belong to the second check,
after the table rule itself refused other column names. Companies and numbers are invented.
"""

from collections.abc import Iterator, Sequence
from typing import Literal, NamedTuple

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
# Where the column names stand: above the right edge or the middle of the values, or with one word
# on each of two lines.
type Layout = Literal["right", "center", "two lines"]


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
    layout: Layout = "right"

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


# Headings without column names. The fixed table rule cannot see them.
HEADING_CASES = (
    TwoPages(
        "Ambleford Tractors",
        (
            ("Tractor sales", "8,048", "7,558"),
            ("Plow sales", "7,407", "8,064"),
        ),
        ("Forecast for the full fiscal year",),
        None,
        (
            ("Harvester sales", "4,626", "4,747"),
            ("Trailer sales", "2,171", "2,254"),
        ),
    ),
    TwoPages(
        "Birchmoor Bikes",
        (
            ("Bicycle sales", "1,989", "2,004"),
            ("Helmet sales", "3,067", "3,277"),
        ),
        ("Average per month",),
        None,
        (
            ("Lock sales", "1,163", "1,156"),
            ("Pump sales", "3,171", "3,199"),
        ),
    ),
    TwoPages(
        "Cresthollow Coffee",
        (
            ("Bean sales", "9,084", "9,621"),
            ("Capsule sales", "5,777", "5,235"),
        ),
        ("Orders not yet delivered",),
        None,
        (
            ("Grinder sales", "1,688", "1,507"),
            ("Filter sales", "3,121", "3,352"),
        ),
    ),
    TwoPages(
        "Dovermere Paints",
        (
            ("Wall paint sales", "2,745", "2,922"),
            ("Varnish sales", "1,574", "1,458"),
        ),
        ("Units shipped, not amounts",),
        None,
        (
            ("Primer cans", "2,583", "2,452"),
            ("Spray cans", "1,181", "1,185"),
        ),
    ),
    TwoPages(
        "Elmsworth Boats",
        (
            ("Yacht sales", "3,233", "2,985"),
            ("Canoe sales", "1,992", "2,027"),
        ),
        ("Budget approved for the coming quarter",),
        None,
        (
            ("Sail sales", "2,599", "2,446"),
            ("Anchor sales", "1,882", "1,898"),
        ),
    ),
    TwoPages(
        "Fallowgate Hotels",
        (
            ("Room income", "6,198", "6,771"),
            ("Bar income", "4,009", "3,943"),
        ),
        ("Totals since the opening of the company",),
        None,
        (
            ("Spa income", "1,465", "1,591"),
            ("Laundry income", "4,529", "4,033"),
        ),
    ),
    TwoPages(
        "Glenhaven Steel",
        (
            ("Beam sales", "5,216", "4,714"),
            ("Pipe sales", "6,953", "6,915"),
        ),
        ("Balances at the end of the quarter",),
        None,
        (
            ("Unpaid invoices", "4,649", "4,244"),
            ("Raw steel stock", "2,577", "2,625"),
        ),
    ),
    TwoPages(
        "Harrowick Pianos",
        (
            ("Piano sales", "8,928", "8,399"),
            ("Organ sales", "6,184", "6,552"),
        ),
        ("Estimates of outside analysts",),
        None,
        (
            ("Violin sales", "1,775", "1,811"),
            ("Flute sales", "2,202", "2,285"),
        ),
    ),
    TwoPages(
        "Inverleigh Solar",
        (
            ("Panel sales", "6,322", "6,719"),
            ("Inverter sales", "7,636", "7,951"),
        ),
        ("Amounts scaled up to a full year",),
        None,
        (
            ("Battery sales", "3,775", "3,323"),
            ("Cable sales", "1,176", "1,053"),
        ),
    ),
    TwoPages(
        "Jasperton Shoes",
        (
            ("Boot sales", "5,177", "5,183"),
            ("Sandal sales", "5,271", "5,199"),
        ),
        ("Figures of the acquired company before the purchase",),
        None,
        (
            ("Slipper sales", "4,232", "4,106"),
            ("Insole sales", "4,231", "3,972"),
        ),
    ),
    TwoPages(
        "Kilbrannan Whisky",
        (
            ("Malt sales", "6,469", "5,878"),
            ("Blend sales", "3,366", "3,574"),
        ),
        ("Last twelve months combined",),
        None,
        (
            ("Gin sales", "2,977", "3,106"),
            ("Liqueur sales", "3,957", "4,211"),
        ),
    ),
    TwoPages(
        "Lambourne Trains",
        (
            ("Ticket sales", "9,289", "8,203"),
            ("Snack bar sales", "1,669", "1,715"),
        ),
        ("The following figures cover the first half of the year.",),
        None,
        (
            ("Sleeper car sales", "4,641", "4,956"),
            ("Bicycle fees", "3,016", "3,183"),
        ),
    ),
    TwoPages(
        "Mossgate Gardens",
        (
            ("Plant sales", "4,045", "3,843"),
            ("Tool sales", "1,525", "1,433"),
        ),
        ("Amounts for one single week in June",),
        None,
        (
            ("Fountain sales", "2,565", "2,696"),
            ("Bench sales", "2,196", "2,165"),
        ),
    ),
    TwoPages(
        "Netherby Glassworks",
        (
            ("Bottle sales", "6,984", "6,936"),
            ("Jar sales", "6,757", "7,027"),
        ),
        ("Employees by type of work",),
        None,
        (
            ("Furnace workers", "3,443", "3,154"),
            ("Sales clerks", "3,663", "3,533"),
        ),
    ),
    TwoPages(
        "Oakhurst Printing",
        (
            ("Poster sales", "5,141", "5,286"),
            ("Calendar sales", "5,204", "5,336"),
        ),
        ("Average amount for each customer",),
        None,
        (
            ("Brochure sales", "4,135", "3,739"),
            ("Banner sales", "1,328", "1,259"),
        ),
    ),
    TwoPages(
        "Penrose Cables",
        (
            ("Copper wire sales", "8,765", "7,834"),
            ("Fiber sales", "8,923", "9,292"),
        ),
        ("Amounts for the whole year",),
        None,
        (
            ("Plug sales", "4,204", "4,352"),
            ("Socket sales", "2,499", "2,578"),
        ),
        (("Adapter sales", "1,239", "1,106"),),
    ),
    TwoPages(
        "Quarrington Mills",
        (
            ("Flour sales", "2,145", "2,025"),
            ("Oat sales", "6,699", "6,534"),
        ),
        ("Goals for the year after next",),
        None,
        (
            ("Bran sales", "2,511", "2,462"),
            ("Rice sales", "1,726", "1,594"),
        ),
        (("Corn sales", "2,835", "2,886"),),
    ),
    TwoPages(
        "Ravensholt Films",
        (
            ("Cinema income", "2,393", "2,496"),
            ("Streaming income", "4,777", "4,737"),
        ),
        ("Results by project", "Whole life of each project"),
        None,
        (
            ("Documentary income", "3,412", "3,526"),
            ("Cartoon income", "2,883", "3,015"),
        ),
    ),
    TwoPages(
        "Stonebridge Tiles",
        (
            ("Floor tile sales", "5,509", "5,581"),
            ("Roof tile sales", "2,113", "2,093"),
        ),
        ("Amounts for the month of June alone",),
        None,
        (
            ("Mosaic sales", "4,249", "4,072"),
            ("Grout sales", "1,211", "1,331"),
        ),
    ),
    TwoPages(
        "Thornbury Clocks",
        (
            ("Watch sales", "6,464", "6,294"),
            ("Alarm clock sales", "2,231", "2,121"),
        ),
        ("Amounts of the previous owner",),
        None,
        (
            ("Strap sales", "4,711", "4,207"),
            ("Repair income", "3,996", "3,834"),
        ),
    ),
)

# Kinds and layouts of column names that were not used while the fixed table rule was built.
COLUMN_CASES = (
    TwoPages(
        "Upwell Fisheries",
        (
            ("Salmon sales", "7,187", "6,406"),
            ("Trout sales", "4,437", "4,849"),
        ),
        ("Sales by destination",),
        ("Domestic", "International"),
        (
            ("Shrimp sales", "4,564", "6,658"),
            ("Crab sales", "5,293", "4,296"),
        ),
    ),
    TwoPages(
        "Vexford Homes",
        (
            ("House sales", "4,906", "4,545"),
            ("Apartment sales", "5,883", "5,753"),
        ),
        ("Investments held",),
        ("Cost", "Fair value"),
        (
            ("Office buildings", "5,243", "5,766"),
            ("Land plots", "2,751", "7,859"),
        ),
    ),
    TwoPages(
        "Winterbourne Tea",
        (
            ("Green tea sales", "4,998", "4,611"),
            ("Black tea sales", "4,467", "4,013"),
        ),
        ("Sales by type of shop",),
        ("Franchise", "Company-owned"),
        (
            ("Teapot sales", "2,426", "4,633"),
            ("Honey sales", "3,246", "3,465"),
        ),
    ),
    TwoPages(
        "Yewdale Trucks",
        (
            ("Truck sales", "5,978", "5,587"),
            ("Van sales", "3,579", "3,897"),
        ),
        ("Range of possible outcomes",),
        ("Minimum", "Maximum"),
        (
            ("Bus sales", "1,797", "5,129"),
            ("Camper sales", "7,634", "3,676"),
        ),
    ),
    TwoPages(
        "Zellworth Labs",
        (
            ("Test kit sales", "2,955", "2,656"),
            ("Reagent sales", "7,385", "7,451"),
        ),
        ("Amounts due",),
        ("Current", "Non-current"),
        (
            ("Bank loans", "2,233", "3,436"),
            ("Pension duties", "2,017", "2,378"),
        ),
        layout="center",
    ),
    TwoPages(
        "Ashgrove Radio",
        (
            ("Antenna sales", "1,868", "1,925"),
            ("Tuner sales", "8,925", "9,271"),
        ),
        ("Sales by buyer",),
        ("Public sector", "Private sector"),
        (
            ("Speaker sales", "5,838", "4,465"),
            ("Studio sales", "3,981", "5,383"),
        ),
        layout="center",
    ),
    TwoPages(
        "Bellhaven Rugs",
        (
            ("Carpet sales", "7,621", "6,916"),
            ("Mat sales", "3,862", "3,541"),
        ),
        ("Sales by region",),
        ("Northern region", "Southern region"),
        (
            ("Curtain rod sales", "7,189", "6,607"),
            ("Pillow sales", "1,403", "7,456"),
        ),
        layout="two lines",
    ),
    TwoPages(
        "Coldwater Gear",
        (
            ("Tent sales", "8,269", "8,235"),
            ("Rope sales", "7,447", "6,653"),
        ),
        ("Effect of the merger",),
        ("Before merger", "After merger"),
        (
            ("Lamp sales", "6,217", "1,151"),
            ("Stove sales", "5,485", "1,744"),
        ),
        layout="two lines",
    ),
)

# More tables that really continue.
MORE_CONTINUED_CASES = (
    TwoPages(
        "Dalewick Soap",
        (
            ("Soap sales", "1,777", "1,695"),
            ("Shampoo sales", "3,192", "3,404"),
        ),
        ("Smaller product lines",),
        None,
        (
            ("Lotion sales", "4,246", "4,177"),
            ("Sponge sales", "4,834", "4,327"),
        ),
    ),
    TwoPages(
        "Emberley Lamps",
        (
            ("Floor lamp sales", "5,174", "5,007"),
            ("Desk lamp sales", "9,071", "9,881"),
        ),
        ("Sales by product (continued)",),
        None,
        (
            ("Bulb sales", "4,658", "4,964"),
            ("Candle sales", "3,149", "3,181"),
        ),
    ),
    TwoPages(
        "Foxcombe Bread",
        (
            ("Bread sales", "7,476", "6,817"),
            ("Cake sales", "4,378", "4,128"),
        ),
        ("Other sources of revenue",),
        None,
        (
            ("Catering income", "4,768", "4,744"),
            ("Rental income", "3,771", "4,147"),
        ),
    ),
    TwoPages(
        "Greywell Locks",
        (
            ("Door lock sales", "9,209", "8,538"),
            ("Safe sales", "8,498", "8,278"),
        ),
        ("Greywell Locks", "Report for the second quarter of 2026"),
        None,
        (
            ("Key sales", "2,646", "2,841"),
            ("Chain sales", "3,321", "3,347"),
        ),
    ),
    TwoPages(
        "Holmbury Kites",
        (
            ("Toy kite sales", "8,351", "8,104"),
            ("Sport kite sales", "6,992", "7,382"),
        ),
        ("Accessories",),
        None,
        (
            ("String sales", "1,441", "1,413"),
            ("Reel sales", "3,913", "4,156"),
        ),
        (("Drone sales", "2,186", "2,044"),),
    ),
    TwoPages(
        "Ivybridge Pumps",
        (
            ("Water pump sales", "8,445", "8,611"),
            ("Heat pump sales", "6,454", "6,408"),
        ),
        ("Services and spare parts",),
        None,
        (
            ("Installation income", "1,338", "1,193"),
            ("Valve sales", "2,661", "2,738"),
        ),
    ),
)


def _width(text: str) -> float:
    return sum(_WIDTHS.get(character, _DIGIT) for character in text) * SIZE / 1000


def _names(case: TwoPages) -> Iterator[tuple[str, Sequence[str]]]:
    """Return the lines with the column names. Spaces behind a name move it to the left."""
    if case.columns is None:
        return
    if case.layout == "two lines":
        for words in zip(*(name.split() for name in case.columns), strict=True):
            yield "", words
        return
    if case.layout == "center":
        value = _width(case.value)
        yield (
            "",
            [name + " " * round((value - _width(name)) / 2 / _width(" ")) for name in case.columns],
        )
        return
    yield "", case.columns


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
    second += _names(case)
    second += [(label, values) for label, *values in case.second]
    pages = ("\n".join(_draw(lines)) for lines in (first, second))
    return financial_pdf(*pages).getvalue()
