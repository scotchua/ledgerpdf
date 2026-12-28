#!/usr/bin/env python3
"""Build the synthetic scanned financial pages used by the OCR accuracy gate.

Every name, account and figure is invented here from a seeded generator. Each
page is typeset, rendered to pixels, then damaged the way a scanner or fax
damages paper. The PDF holds only that picture, so the app has to use OCR.

The checked-in PDFs and labels are the corpus. This script documents how they
were made; rendering uses the fonts PDFium finds, so a rebuild on another
machine can give different bytes. Rebuilding the scored pages changes the
measuring stick and needs new hashes, new measurements and review.

    python tools/ocr-accuracy/build_corpus.py tuning
    python tools/ocr-accuracy/build_corpus.py tuning-2
    python tools/ocr-accuracy/build_corpus.py tuning-3
    python tools/ocr-accuracy/build_corpus.py tuning-4
    python tools/ocr-accuracy/build_corpus.py scored
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from decimal import Decimal
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import random
import sys
import time

import numpy as np
from PIL import Image, ImageFilter
import pypdfium2 as pdfium
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfgen import canvas

HERE = Path(__file__).resolve().parent
PAGE_W, PAGE_H = 612.0, 792.0
CENT = Decimal("0.01")


@dataclass(frozen=True)
class Scan:
    """How one page was scanned. Angles are degrees counter-clockwise."""

    dpi: int = 200
    skew: float = 0.0
    ink: int = 20
    paper: int = 250
    blur: float = 0.4
    noise: float = 3.0
    speckle: float = 0.0
    shadow: int = 0
    jpeg: int = 55
    fax: bool = False


# The splits never share names, seeds or figures.
WORDS = {
    "tuning": {
        "companies": ["Alder Ridge Millwork LLC", "Pinecone Transit Co", "Harbor Lantern Supply"],
        "parties": ["Bramble Tools", "Cinder Freight", "Dovetail Media", "Elkhorn Paper", "Foxglove Labs",
                    "Granite Signs", "Hollow Oak Foods", "Ivory Lane Print", "Juniper Rentals", "Kestrel Fuel",
                    "Larkspur Dental", "Mossback Tile", "Nettle Farms", "Orchard Gate", "Quarry Lift"],
        "bank": "Tidewater Example Bank",
    },
    "tuning-2": {
        "companies": ["Copper Basin Outfitters Inc", "Silver Heron Marine LLC", "Blue Mesa Cabinetry",
                      "Willow Fork Dairy Co"],
        "parties": ["Amberline Glass", "Birchwood Audio", "Cobalt Roofing", "Dunmore Textiles", "Everfield Seed",
                    "Fallow Creek Inn", "Gilded Anchor", "Highmark Steel", "Indigo Press", "Jasper Welding",
                    "Kingfisher Boats", "Lowland Timber", "Marigold Bakery", "Northgate Pumps", "Osprey Couriers",
                    "Prairie Optics", "Redstone Quarry", "Saffron Catering", "Thistle Uniforms", "Umber Pottery"],
        "bank": "Meridian Sample Bank",
    },
    "tuning-3": {
        "companies": ["Tamarack Bay Outfitting LLC", "Golden Plover Shipwrights Inc", "Red Alder Joinery",
                      "Clover Hill Creamery Co"],
        "parties": ["Abbot Lane Linens", "Bluestem Garden", "Crescent Hardware", "Driftwood Cafe", "Emberglow Candles",
                    "Fernhill Vet", "Glasshouse Florist", "Hazelwood Audio", "Ironbark Fencing", "Jubilee Party Hire",
                    "Kettle Pond Farm", "Lighthouse Signs", "Meadowlark Books", "Nimbus Aviation", "Old Mill Paper",
                    "Pebble Beach Tile", "Quillfeather Pens", "Riverstone Masonry", "Sundial Clocks", "Timberline Ski"],
        "bank": "Evergreen Specimen Bank",
    },
    "tuning-4": {
        "companies": ["Basalt Point Fabrication Inc", "Snowberry Lane Bakehouse LLC", "Whitecap Ferry Repair",
                      "Juniper Flats Orchard Co"],
        "parties": ["Acorn Street Press", "Brass Kettle Cafe", "Cedar Hollow Lumber", "Duskwood Lighting", "Egret Marine",
                    "Flagstone Paving", "Grayling Tackle", "Huckleberry Jams", "Inkwell Stationers", "Jade Garden Spa",
                    "Knotted Pine Decor", "Lupine Landscaping", "Millrace Plumbing", "North Fork Feed", "Otter Creek Canoes",
                    "Partridge Uniform", "Quartzite Counters", "Rusty Gate Antiques", "Shoreline Electric", "Tidepool Toys"],
        "bank": "Larch Valley Example Bank",
    },
    "scored": {
        "companies": ["Ferncliff Boat Works LLC", "Sagebrush Window Co", "Marble Creek Outfitters Inc",
                      "Hawthorn Street Bindery"],
        "parties": ["Aspen Lock and Key", "Bellweather Farms", "Chestnut Upholstery", "Dogwood Day Care", "Eastgate Fasteners",
                    "Frostline Cooling", "Goldfinch Yarns", "Harvest Moon Deli", "Islander Kayaks", "Jackpine Drilling",
                    "Kiln and Clay", "Longshore Net Works", "Mulberry Framing", "Nightingale Pianos", "Outpost Saddlery",
                    "Peregrine Surveys", "Quiet Harbor Yoga", "Rosewood Millinery", "Stonebridge Vending", "Teasel Botanicals"],
        "bank": "Cottonwood Specimen Bank",
    },
}

ACCOUNTS = [
    ("1010", "Cash - Operating", 1), ("1020", "Cash - Payroll", 1), ("1100", "Accounts Receivable", 1),
    ("1150", "Allowance for Doubtful Accounts", -1), ("1200", "Inventory", 1), ("1300", "Prepaid Insurance", 1),
    ("1500", "Equipment", 1), ("1510", "Vehicles", 1), ("1590", "Accumulated Depreciation", -1),
    ("2000", "Accounts Payable", -1), ("2100", "Accrued Payroll", -1), ("2150", "Sales Tax Payable", -1),
    ("2300", "Line of Credit", -1), ("2500", "Note Payable - Vehicle", -1), ("3000", "Member Capital", -1),
    ("3100", "Member Distributions", 1), ("4000", "Sales - Products", -1), ("4010", "Sales - Service", -1),
    ("4090", "Returns and Allowances", 1), ("5000", "Cost of Goods Sold", 1), ("5100", "Freight In", 1),
    ("6000", "Salaries and Wages", 1), ("6050", "Payroll Taxes", 1), ("6100", "Rent", 1), ("6150", "Utilities", 1),
    ("6200", "Insurance Expense", 1), ("6250", "Repairs and Maintenance", 1), ("6300", "Office Supplies", 1),
    ("6350", "Professional Fees", 1), ("6400", "Travel and Meals", 1), ("6500", "Depreciation Expense", 1),
    ("6600", "Interest Expense", 1), ("6700", "Bank Charges", 1),
]


def money(value: Decimal, *, cents: bool, negative: str, dollar: bool = False) -> str:
    """Print a figure the way a ledger does."""
    body = f"{abs(value):,.2f}" if cents else f"{abs(value):,.0f}"
    sign = "$" if dollar else ""
    if value >= 0:
        return sign + body
    if negative == "parens":
        return f"({sign}{body})"
    if negative == "trailing":
        return f"{sign}{body}-"
    return f"-{sign}{body}"


class Sheet:
    """A page being typeset, with a label for everything printed on it."""

    def __init__(self, font: str, size: float) -> None:
        self.buffer = BytesIO()
        self.canvas = canvas.Canvas(self.buffer, pagesize=(PAGE_W, PAGE_H), invariant=1)
        self.font, self.size = font, size
        self.bold = {"Helvetica": "Helvetica-Bold", "Times-Roman": "Times-Bold", "Courier": "Courier-Bold"}[font]
        self.cells: list[dict] = []

    def put(self, x: float, y: float, text: str, *, right: bool = False, bold: bool = False,
            size: float | None = None, value: Decimal | None = None) -> None:
        """Print at a baseline measured down from the top of the page."""
        font, size = self.bold if bold else self.font, size or self.size
        width = pdfmetrics.stringWidth(text, font, size)
        x0 = x - width if right else x
        self.canvas.setFont(font, size)
        self.canvas.drawString(x0, PAGE_H - y, text)
        cell = {"text": text, "box": [round(v, 2) for v in (x0, y - size * 0.75, x0 + width, y + size * 0.22)]}
        if value is not None:
            cell["amount"] = str(value)
        self.cells.append(cell)

    def amount(self, x: float, y: float, value: Decimal, *, bold: bool = False, **style) -> None:
        self.put(x, y, money(value, **style), right=True, bold=bold, value=value)

    def rule(self, x0: float, x1: float, y: float, width: float = 0.6) -> None:
        self.canvas.setLineWidth(width)
        self.canvas.line(x0, PAGE_H - y, x1, PAGE_H - y)

    def box(self, x0: float, y0: float, x1: float, y1: float) -> None:
        self.canvas.setLineWidth(0.6)
        self.canvas.rect(x0, PAGE_H - y1, x1 - x0, y1 - y0)

    def pdf(self) -> bytes:
        self.canvas.showPage()
        self.canvas.save()
        return self.buffer.getvalue()


def figure(rng: random.Random, low: int, high: int, cents: bool = True) -> Decimal:
    """Spread sizes evenly across magnitudes so small and large figures both appear."""
    whole = int(round(10 ** rng.uniform(np.log10(low), np.log10(high))))
    return Decimal(whole) + (Decimal(rng.randrange(100)) * CENT if cents else 0)


def trial_balance(s: Sheet, rng: random.Random, words: dict, negative: str) -> None:
    s.put(54, 50, rng.choice(words["companies"]), bold=True, size=s.size + 3)
    s.put(54, 66, "Trial Balance")
    s.put(54, 80, f"As of December 31, {rng.choice((2024, 2025))}")
    s.put(54, 104, "Account", bold=True)
    s.put(440, 104, "Debit", right=True, bold=True)
    s.put(545, 104, "Credit", right=True, bold=True)
    s.rule(54, 545, 108)
    y, step = 122, s.size * 1.7
    totals = {1: Decimal(0), -1: Decimal(0)}
    rows = [(code, name, side, figure(rng, 90, 900000)) for code, name, side in ACCOUNTS]
    for _code, _name, side, value in rows:
        totals[side] += value
    # The last account absorbs the difference so the page foots.
    gap = totals[1] - totals[-1]
    plug = -1 if gap > 0 else 1
    rows.append(("9000", "Suspense", plug, abs(gap)))
    totals[plug] += abs(gap)
    for code, name, side, value in rows:
        s.put(54, y, code)
        s.put(96, y, name)
        s.amount(440 if side > 0 else 545, y, value, cents=True, negative=negative)
        y += step
    s.rule(360, 545, y - step * 0.55)
    s.put(96, y + 3, "Total", bold=True)
    s.amount(440, y + 3, totals[1], cents=True, negative=negative, dollar=True, bold=True)
    s.amount(545, y + 3, totals[-1], cents=True, negative=negative, dollar=True, bold=True)


def statement(s: Sheet, rng: random.Random, words: dict, negative: str) -> None:
    s.put(54, 56, rng.choice(words["companies"]), bold=True, size=s.size + 3)
    s.put(54, 72, "Statement of Operations")
    s.put(54, 86, "For the years ended December 31")
    for x, label in ((430, "2025"), (540, "2024")):
        s.put(x, 110, label, right=True, bold=True)
    s.rule(54, 540, 114)
    y, step = 132.0, s.size * 1.75

    def line(label: str, pair, *, total: bool = False, dollar: bool = False) -> None:
        nonlocal y
        if total:
            s.rule(370, 540, y - s.size * 1.05)
        s.put(54 if total else 70, y, label, bold=total)
        for x, value in zip((430, 540), pair):
            s.amount(x, y, value, cents=False, negative=negative, dollar=dollar, bold=total)
        y += step

    def block(heading: str, labels, low: int, high: int, sign: int = 1):
        nonlocal y
        s.put(54, y, heading, bold=True)
        y += step
        pairs = [[sign * figure(rng, low, high, False) for _ in range(2)] for _ in labels]
        for index, (label, pair) in enumerate(zip(labels, pairs)):
            line(label, pair, dollar=index == 0)
        sums = [sum(p[i] for p in pairs) for i in range(2)]
        line(f"Total {heading.lower()}", sums, total=True)
        return sums

    sales = block("Revenue", ("Product sales", "Service fees", "Rental income"), 40000, 2500000)
    costs = block("Operating expenses", ("Cost of goods sold", "Salaries and wages", "Payroll taxes", "Occupancy",
                                         "Insurance", "Depreciation", "Professional fees", "Office expense"), 800, 600000)
    line("Income (loss) from operations", [a - b for a, b in zip(sales, costs)], total=True)
    other = block("Other income and expense", ("Interest expense", "Loss on sale of equipment", "Bad debt"), 300, 90000, -1)
    line("Net income (loss)", [a - b + c for a, b, c in zip(sales, costs, other)], total=True, dollar=True)


def bank_statement(s: Sheet, rng: random.Random, words: dict, negative: str) -> None:
    s.put(54, 50, words["bank"], bold=True, size=s.size + 4)
    s.put(54, 66, rng.choice(words["companies"]))
    s.put(380, 50, "Business Checking")
    s.put(380, 64, f"Account ending {rng.randrange(1000, 9999)}")
    month = rng.randrange(1, 13)
    s.put(54, 96, "Date", bold=True)
    s.put(100, 96, "Description", bold=True)
    s.put(430, 96, "Amount", right=True, bold=True)
    s.put(545, 96, "Balance", right=True, bold=True)
    s.rule(54, 545, 100)
    balance = figure(rng, 8000, 90000)
    y, step = 116.0, s.size * 1.8
    s.put(100, y, "Beginning balance")
    s.amount(545, y, balance, cents=True, negative=negative, dollar=True)
    day = 1
    for _ in range(int((710 - y) / step) - 1):
        y += step
        day = min(28, day + rng.randrange(0, 3))
        out = rng.random() < 0.62
        value = figure(rng, 4, 14000) * (-1 if out else 1)
        balance += value
        who = rng.choice(words["parties"])
        how = rng.choice(("Check", "ACH Debit", "Card Purchase") if out else ("Deposit", "Wire In"))
        s.put(54, y, f"{month:02d}/{day:02d}")
        s.put(100, y, f"{how} {who}")
        s.amount(430, y, value, cents=True, negative=negative)
        s.amount(545, y, balance, cents=True, negative=negative)
    y += step
    s.put(100, y, "Ending balance", bold=True)
    s.amount(545, y, balance, cents=True, negative=negative, dollar=True, bold=True)


def invoice(s: Sheet, rng: random.Random, words: dict, negative: str) -> None:
    s.put(54, 60, rng.choice(words["companies"]), bold=True, size=s.size + 5)
    s.put(545, 60, "INVOICE", right=True, bold=True, size=s.size + 5)
    s.put(545, 78, f"Number {rng.randrange(10000, 99999)}", right=True)
    s.put(545, 92, f"Date {rng.randrange(1, 13):02d}/{rng.randrange(1, 29):02d}/2025", right=True)
    s.put(54, 100, "Bill to")
    s.put(54, 114, rng.choice(words["parties"]))
    top = 146.0
    for x, label, right in ((60, "Qty", False), (100, "Description", False), (440, "Unit price", True), (540, "Amount", True)):
        s.put(x, top, label, right=right, bold=True)
    y, step, total = top + 20, s.size * 2.0, Decimal(0)
    items = ["Hex bolts, zinc", "Oak trim, 8 ft", "Site visit", "Install labor", "Wire spool", "Safety gloves",
             "Primer, gallon", "Delivery", "Disposal fee", "Shop drawings", "Rental, lift", "Hardware kit"]
    rng.shuffle(items)
    for item in items:
        quantity, price = rng.randrange(1, 60), figure(rng, 2, 900)
        extended = quantity * price
        total += extended
        s.put(60, y, str(quantity))
        s.put(100, y, item)
        s.amount(440, y, price, cents=True, negative=negative)
        s.amount(540, y, extended, cents=True, negative=negative)
        y += step
    s.box(54, top - 12, 545, y - step * 0.5)
    credit = -figure(rng, 20, 700)
    tax = (total * Decimal("0.065")).quantize(CENT)
    for label, value in (("Subtotal", total), ("Credit applied", credit), ("Sales tax", tax), ("Amount due", total + credit + tax)):
        last = label == "Amount due"
        y += step * 0.6
        s.put(350, y, label, bold=last)
        s.amount(540, y, value, cents=True, negative=negative, dollar=last, bold=last)
        y += step * 0.4


FORM_LINES = [
    "Gross receipts or sales", "Returns and allowances", "Balance. Subtract line 2 from line 1", "Cost of goods sold",
    "Gross profit. Subtract line 4 from line 3", "Ordinary income (loss) from other entities", "Net farm profit (loss)",
    "Net gain (loss) from sale of assets", "Other income (loss)", "Total income (loss)", "Salaries and wages",
    "Guaranteed payments to partners", "Repairs and maintenance", "Bad debts", "Rent", "Taxes and licenses", "Interest",
    "Depreciation", "Retirement plans", "Employee benefit programs", "Other deductions", "Total deductions",
    "Ordinary business income (loss)",
]


def tax_form(s: Sheet, rng: random.Random, words: dict, negative: str) -> None:
    s.put(54, 50, "Schedule X", bold=True, size=s.size + 6)
    s.put(170, 50, "Sample Income and Deductions Worksheet", bold=True, size=s.size + 2)
    s.put(170, 64, "Not an official form. For testing only.")
    s.put(54, 86, f"Name {rng.choice(words['companies'])}")
    s.put(480, 86, "Year 2025")
    v: list[Decimal] = []
    for number in range(1, len(FORM_LINES) + 1):
        if number == 1:
            v.append(figure(rng, 400000, 3000000, False))
        elif number == 3:
            v.append(v[0] - v[1])
        elif number == 5:
            v.append(v[2] - v[3])
        elif 6 <= number <= 9:
            v.append(figure(rng, 100, 60000, False) * rng.choice((1, -1)))
        elif number == 10:
            v.append(sum(v[4:9]))
        elif number == 22:
            v.append(sum(v[10:21]))
        elif number == 23:
            v.append(v[9] - v[21])
        else:
            v.append(figure(rng, 50, 90000, False))
    y, step = 116.0, 25.0
    for number, (label, value) in enumerate(zip(FORM_LINES, v), start=1):
        s.put(60, y, str(number), bold=True)
        s.put(82, y, label)
        s.put(424, y, str(number))
        s.rule(54, 545, y + 8)
        s.amount(540, y, value, cents=False, negative=negative)
        y += step
    bottom = y - step + 8
    s.box(54, 100, 545, bottom)
    for x in (415, 445):
        s.canvas.line(x, PAGE_H - 100, x, PAGE_H - bottom)


def aging(s: Sheet, rng: random.Random, words: dict, negative: str) -> None:
    s.put(54, 50, rng.choice(words["companies"]), bold=True, size=s.size + 3)
    s.put(54, 64, "Receivables Aging Summary")
    columns = (232, 300, 366, 432, 484, 552)
    for x, label in zip(columns, ("Current", "1 to 30", "31 to 60", "61 to 90", "Over 90", "Total")):
        s.put(x, 90, label, right=True, bold=True)
    s.rule(54, 552, 94)
    y, step = 108.0, s.size * 2.1
    sums = [Decimal(0)] * 6
    for who in words["parties"]:
        row = [figure(rng, 15, 60000 if i < 4 else 2500) if rng.random() < 0.6 else None for i in range(5)]
        if rng.random() < 0.3:
            row[0] = -figure(rng, 15, 900)
        if all(v is None for v in row):
            row[0] = figure(rng, 15, 60000)
        row.append(sum(v for v in row if v is not None))
        s.put(54, y, who)
        for index, (x, value) in enumerate(zip(columns, row)):
            if value is None:
                continue
            sums[index] += value
            s.amount(x, y, value, cents=True, negative=negative)
        y += step
    s.rule(170, 552, y - step * 0.6)
    s.put(54, y + 2, "Total", bold=True)
    for x, value in zip(columns, sums):
        s.amount(x, y + 2, value, cents=True, negative=negative, bold=True)


# name, layout, font, type size, negative style, scan
PAGES = {
    "tuning": [
        ("trial-balance-1", trial_balance, "Helvetica", 9.0, "parens", Scan(200, 0.4)),
        ("trial-balance-2", trial_balance, "Times-Roman", 8.0, "parens", Scan(200, -0.9, ink=95, paper=225, noise=6)),
        ("statement-1", statement, "Times-Roman", 10.0, "parens", Scan(200, -0.6, blur=0.7)),
        ("statement-2", statement, "Helvetica", 9.0, "parens", Scan(200, 0.8, speckle=0.0008, fax=True)),
        ("bank-1", bank_statement, "Helvetica", 8.0, "minus", Scan(200, 0.5, noise=8)),
        ("bank-2", bank_statement, "Courier", 8.5, "trailing", Scan(200, -0.5, shadow=45)),
        ("invoice-1", invoice, "Helvetica", 9.5, "parens", Scan(150, 1.1)),
        ("invoice-2", invoice, "Times-Roman", 10.0, "minus", Scan(200, -1.2, ink=80, paper=215, jpeg=45)),
        ("tax-form-1", tax_form, "Helvetica", 8.0, "parens", Scan(200, 0.3)),
        ("tax-form-2", tax_form, "Courier", 9.0, "parens", Scan(200, -0.7, fax=True)),
        ("aging-1", aging, "Helvetica", 7.0, "parens", Scan(300, 0.4, noise=5)),
        ("aging-2", aging, "Times-Roman", 7.5, "minus", Scan(200, -0.4, ink=60, paper=235)),
    ],
    "tuning-2": [
        ("trial-balance-a", trial_balance, "Helvetica", 9.0, "parens", Scan(200, -0.3)),
        ("trial-balance-b", trial_balance, "Times-Roman", 9.0, "parens", Scan(200, 0.7, noise=7, blur=0.6)),
        ("trial-balance-c", trial_balance, "Courier", 8.5, "parens", Scan(200, -0.5, fax=True, speckle=0.0006)),
        ("trial-balance-d", trial_balance, "Helvetica", 7.5, "parens", Scan(300, 1.0, ink=100, paper=220, noise=5)),
        ("statement-a", statement, "Helvetica", 10.0, "parens", Scan(200, 0.5)),
        ("statement-b", statement, "Times-Roman", 9.5, "parens", Scan(200, -0.8, ink=90, paper=220, noise=5)),
        ("statement-c", statement, "Times-Roman", 10.5, "parens", Scan(200, 0.6, fax=True)),
        ("statement-d", statement, "Courier", 9.0, "parens", Scan(150, -0.4, blur=0.3)),
        ("bank-a", bank_statement, "Helvetica", 8.5, "minus", Scan(200, -0.6)),
        ("bank-b", bank_statement, "Times-Roman", 8.5, "minus", Scan(200, 0.9, shadow=50, noise=4)),
        ("bank-c", bank_statement, "Courier", 8.0, "trailing", Scan(200, 0.3, noise=8)),
        ("bank-d", bank_statement, "Helvetica", 8.0, "parens", Scan(200, -1.0, fax=True, speckle=0.0008)),
        ("invoice-a", invoice, "Helvetica", 10.0, "parens", Scan(200, 1.2, ink=70, paper=225)),
        ("invoice-b", invoice, "Times-Roman", 10.5, "minus", Scan(150, -0.5)),
        ("invoice-c", invoice, "Courier", 9.0, "parens", Scan(200, 0.8, jpeg=40, noise=6)),
        ("invoice-d", invoice, "Helvetica", 9.0, "minus", Scan(200, -0.7, fax=True)),
        ("tax-form-a", tax_form, "Helvetica", 8.5, "parens", Scan(200, 0.5, noise=5)),
        ("tax-form-b", tax_form, "Times-Roman", 9.0, "parens", Scan(200, -0.6, ink=85, paper=215)),
        ("tax-form-c", tax_form, "Helvetica", 7.5, "minus", Scan(300, 0.9, shadow=40)),
        ("tax-form-d", tax_form, "Courier", 8.5, "parens", Scan(200, -0.3, fax=True, speckle=0.0005)),
        ("aging-a", aging, "Helvetica", 7.5, "parens", Scan(200, 0.3)),
        ("aging-b", aging, "Times-Roman", 7.0, "parens", Scan(300, -0.7, noise=6)),
        ("aging-c", aging, "Helvetica", 6.5, "minus", Scan(300, 0.5, ink=80, paper=225)),
        ("aging-d", aging, "Times-Roman", 8.0, "parens", Scan(200, -0.4, fax=True)),
    ],
}
# tuning-2, -3 and -4 were scored sets until the engine failed on them. Each
# replacement keeps every type size and scan setting, so it is no easier. The
# proportional fonts and the direction of tilt trade places between sets.
_SWAP = {"Helvetica": "Times-Roman", "Times-Roman": "Helvetica"}
PAGES["tuning-3"] = [
    (name[:-1] + "efgh"["abcd".index(name[-1])], layout, _SWAP.get(font, font), size, negative, replace(scan, skew=-scan.skew))
    for name, layout, font, size, negative, scan in PAGES["tuning-2"]
]
PAGES["tuning-4"] = [
    (name[:-1] + "jkmn"["abcd".index(name[-1])], layout, font, size, negative, replace(scan, skew=-scan.skew))
    for name, layout, font, size, negative, scan in PAGES["tuning-2"]
]
PAGES["scored"] = [
    (name[:-1] + "pqrs"["abcd".index(name[-1])], layout, _SWAP.get(font, font), size, negative, scan)
    for name, layout, font, size, negative, scan in PAGES["tuning-2"]
]
SEEDS = {"tuning": 41000, "tuning-2": 97000, "tuning-3": 153000, "tuning-4": 211000, "scored": 269000}


def scan_page(pdf: bytes, scan: Scan, seed: int) -> bytes:
    """Render the page, damage it and wrap the picture in a PDF with no text layer."""
    rng = np.random.default_rng(seed)
    document = pdfium.PdfDocument(pdf)
    image = document[0].render(scale=scan.dpi / 72).to_pil().convert("L")
    document.close()
    image = image.rotate(scan.skew, resample=Image.Resampling.BICUBIC, fillcolor=255)
    image = image.filter(ImageFilter.GaussianBlur(scan.blur * scan.dpi / 200))
    a = np.asarray(image, dtype=np.float32) / 255.0
    a = scan.ink + a * (scan.paper - scan.ink)
    if scan.shadow:
        a = a - scan.shadow * np.linspace(1.0, 0.0, a.shape[1], dtype=np.float32)[None, :] ** 2
    a = a + rng.normal(0, scan.noise, a.shape)
    if scan.fax:
        a = np.where(a < (scan.ink + scan.paper) / 2, 0.0, 255.0)
    if scan.speckle:
        a[rng.random(a.shape) < scan.speckle] = 0
    out = Image.fromarray(np.clip(a, 0, 255).astype(np.uint8))
    if scan.fax:
        out = out.convert("1", dither=Image.Dither.NONE)
    stamp = time.gmtime(0)
    buffer = BytesIO()
    options = {} if scan.fax else {"quality": scan.jpeg}
    out.save(buffer, format="PDF", resolution=scan.dpi, creationDate=stamp, modDate=stamp, **options)
    return buffer.getvalue()


def build(split: str) -> None:
    folder = HERE / "corpus" / split
    folder.mkdir(parents=True, exist_ok=True)
    pages = []
    for index, (name, layout, font, size, negative, scan) in enumerate(PAGES[split]):
        seed = SEEDS[split] + index
        sheet = Sheet(font, size)
        layout(sheet, random.Random(seed), WORDS[split], negative)
        data = scan_page(sheet.pdf(), scan, seed)
        (folder / f"{name}.pdf").write_bytes(data)
        pages.append({
            "id": name,
            "kind": layout.__name__,
            "sha256": sha256(data).hexdigest(),
            "font": font,
            "typeSize": size,
            "scan": vars(scan),
            "cells": sheet.cells,
        })
    text = json.dumps({"split": split, "pageSize": [PAGE_W, PAGE_H], "pages": pages}, indent=1)
    (folder / "labels.json").write_text(text + "\n", encoding="utf-8", newline="\n")
    amounts = sum("amount" in c for p in pages for c in p["cells"])
    characters = sum(len(c["text"]) for p in pages for c in p["cells"])
    print(f"{split}: {len(pages)} pages, {amounts} amounts, {characters} characters")


if __name__ == "__main__":
    if len(sys.argv) != 2 or sys.argv[1] not in PAGES:
        raise SystemExit("usage: build_corpus.py tuning|tuning-2|tuning-3|tuning-4|scored")
    build(sys.argv[1])
