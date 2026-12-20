"""Realistic multi-bank statement PDF fixture generator (reportlab).

Generates text-layer PDFs that mimic common North American statement layouts:
  chase       - signed Amount column + Balance, MM/DD dates, $ symbols, summary box
  td          - separate Withdrawals / Deposits columns + Balance, "NOV 03" dates (CAD)
  rbc         - Withdrawals / Deposits / Balance, "3 Nov" dates, multi-line descriptions, 3 pages (CAD)
  bofa        - Deposits and other additions / Withdrawals and other subtractions sections,
                separate columns, MM/DD/YY dates, no running balance
  wellsfargo  - Deposits/Credits + Withdrawals/Debits columns, MM/DD/YYYY? no: M/D dates, multi-page (3)
  bmo         - Debit / Credit / Balance, "Nov. 03" dates, CR/DR suffixes on balances (CAD)
  generic_signed - generic tabular, single signed amount column (negatives in parentheses), DD/MM? no ISO dates
  long4       - 4-page statement (for the 3-page free limit test)
  scanned     - image-only PDF (no text layer)
  empty       - valid PDF with a blank page

All account holders, numbers and merchants are fictional.
Usage: python tests/generate_fixtures.py [outdir]
"""
from __future__ import annotations

import io
import os
import random
import sys
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal

from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

W, H = letter
D = Decimal


@dataclass
class Txn:
    d: date
    desc: str
    debit: Decimal = D("0")
    credit: Decimal = D("0")


@dataclass
class Statement:
    bank: str
    bank_lines: list[str]
    holder: list[str]
    account: str
    start: date
    end: date
    opening: Decimal
    txns: list[Txn]
    currency: str = "USD"
    layout: str = "split"  # split | signed
    sections: bool = False
    multi_line: bool = False
    date_fmt: str = "md"
    pages_target: int = 1
    meta: dict = field(default_factory=dict)

    @property
    def credits(self):
        return sum((t.credit for t in self.txns), D("0"))

    @property
    def debits(self):
        return sum((t.debit for t in self.txns), D("0"))

    @property
    def closing(self):
        return self.opening + self.credits - self.debits


def money(v: Decimal, sym: str = "", paren_neg: bool = False) -> str:
    neg = v < 0
    s = f"{abs(v):,.2f}"
    if neg:
        return f"({sym}{s})" if paren_neg else f"-{sym}{s}"
    return f"{sym}{s}"


def fmt_date(d: date, fmt: str) -> str:
    if fmt == "md":
        return d.strftime("%m/%d")
    if fmt == "mdy2":
        return d.strftime("%m/%d/%y")
    if fmt == "mdy4":
        return d.strftime("%m/%d/%Y")
    if fmt == "mondd":
        return d.strftime("%b %d").upper()
    if fmt == "ddmon":
        return f"{d.day} {d.strftime('%b')}"
    if fmt == "mondot":
        return d.strftime("%b. %d")
    if fmt == "iso":
        return d.isoformat()
    raise ValueError(fmt)


def _mk_txns(seed: int, start: date, n: int, deposits: list[tuple[str, str]], spends: list[tuple[str, str]],
             deposit_every: int = 5) -> list[Txn]:
    rng = random.Random(seed)
    out = []
    day = start + timedelta(days=1)
    for i in range(n):
        if i % deposit_every == 0:
            desc, amt = rng.choice(deposits)
            jitter = D(rng.randrange(0, 40000)) / 100
            out.append(Txn(day, desc, credit=D(amt) + jitter))
        else:
            desc, amt = rng.choice(spends)
            jitter = D(rng.randrange(0, 2500)) / 100
            out.append(Txn(day, desc, debit=D(amt) + jitter))
        if rng.random() < 0.55:
            day = day + timedelta(days=1)
    return out


DEP_US = [("PAYROLL DIRECT DEP ACME LOGISTICS INC", "2410.55"), ("ZELLE FROM JORDAN LEE", "120.00"),
          ("MOBILE DEPOSIT", "385.20"), ("IRS TREAS 310 TAX REF", "612.00")]
SPEND_US = [("POS DEBIT STARBUCKS #1123 SEATTLE WA", "5.45"), ("AMAZON MKTPL*RT4Y2 AMZN.COM/BILL WA", "23.19"),
            ("SHELL OIL 57442118 HOUSTON TX", "41.07"), ("CHECK #1042", "250.00"),
            ("AUTOPAY CHASE CREDIT CRD EPAY", "315.60"), ("KROGER #4412", "86.33"),
            ("COMCAST CABLE COMM ACH PMT", "89.99"), ("MONTHLY SERVICE FEE", "12.00"),
            ("VENMO PAYMENT 1042331", "40.00"), ("ATM WITHDRAWAL 004412", "100.00")]
DEP_CA = [("PAYROLL DEP NORTHWIND MAPLE LTD", "1980.40"), ("E-TRANSFER FROM MARIE TREMBLAY", "75.00"),
          ("MOBILE DEPOSIT", "240.15"), ("CANADA GST/HST CREDIT", "124.50")]
SPEND_CA = [("TIM HORTONS #2214 TORONTO ON", "4.85"), ("LOBLAWS #1044", "112.47"),
            ("PRESTO FARE TORONTO TRANSIT", "3.35"), ("HYDRO ONE BILL PAYMENT", "94.12"),
            ("PETRO-CANADA 33219", "52.60"), ("INTERAC E-TRANSFER TO ALEX CHEN", "60.00"),
            ("MONTHLY PLAN FEE", "16.95"), ("ROGERS COMMUNICATIONS", "78.25"),
            ("SHOPPERS DRUG MART #0881", "27.14"), ("ATM WITHDRAWAL 000931", "80.00")]


def mk_rbc():
    base = _mk_txns(3, date(2026, 9, 25), 58, DEP_CA, SPEND_CA, deposit_every=6)
    out = []
    for i, t in enumerate(base):
        out.append(Txn(date(2026, 9, 25) + timedelta(days=min(30, i // 2 + 1)), t.desc, t.debit, t.credit))
    return out


def statements() -> dict[str, Statement]:
    s = {}
    s["chase"] = Statement(
        "Chase", ["JPMorgan Chase Bank, N.A.", "P O Box 182051", "Columbus, OH 43218-2051"],
        ["MORGAN ELLIS", "418 LINDEN AVE APT 3", "SEATTLE WA 98104"], "000000123456789",
        date(2026, 10, 31), date(2026, 11, 30), D("3284.17"),
        _mk_txns(1, date(2026, 10, 31), 24, DEP_US, SPEND_US), layout="signed", date_fmt="md")
    s["td"] = Statement(
        "TD Canada Trust", ["TD Canada Trust", "P.O. Box 1, Toronto-Dominion Centre", "Toronto, Ontario M5K 1A2"],
        ["PRIYA SANDHU", "77 QUEEN ST W UNIT 1204", "TORONTO ON  M5H 2M5"], "1234-5678901",
        date(2026, 10, 30), date(2026, 11, 30), D("5120.88"),
        _mk_txns(2, date(2026, 10, 30), 22, DEP_CA, SPEND_CA), currency="CAD", layout="split", date_fmt="mondd")
    s["rbc"] = Statement(
        "RBC Royal Bank", ["Royal Bank of Canada", "P.O. Bag Service 2650", "Calgary AB  T2P 2M7"],
        ["LUCAS GAGNON", "210 RUE SAINTE-CATHERINE", "MONTREAL QC  H2X 1Y4"], "01234-567-8",
        date(2026, 9, 25), date(2026, 10, 26), D("2210.05"),
        mk_rbc(), currency="CAD",
        layout="split", date_fmt="ddmon", multi_line=True, pages_target=3)
    s["bofa"] = Statement(
        "Bank of America", ["Bank of America, N.A.", "P.O. Box 15284", "Wilmington, DE 19850"],
        ["DANA WHITFIELD", "905 MAPLE RIDGE DR", "CHARLOTTE NC 28202"], "0035 1234 5678",
        date(2026, 10, 22), date(2026, 11, 19), D("1875.62"),
        _mk_txns(4, date(2026, 10, 22), 26, DEP_US, SPEND_US), layout="sections", sections=True, date_fmt="mdy2")
    s["wellsfargo"] = Statement(
        "Wells Fargo", ["Wells Fargo Bank, N.A.", "P.O. Box 6995", "Portland, OR 97228-6995"],
        ["HARPER NGUYEN", "1520 SE DIVISION ST", "PORTLAND OR 97202"], "9876543210",
        date(2026, 10, 1), date(2026, 10, 31), D("7460.30"),
        _mk_txns(5, date(2026, 10, 1), 48, DEP_US, SPEND_US, deposit_every=7), layout="split",
        date_fmt="md", pages_target=3)
    s["bmo"] = Statement(
        "BMO", ["BMO Bank of Montreal", "P.O. Box 150, Station A", "Toronto, ON  M5W 2B3"],
        ["OWEN MACLEOD", "55 SPRING GARDEN RD", "HALIFAX NS  B3J 1G1"], "0123-4567-890",
        date(2026, 10, 29), date(2026, 11, 28), D("980.00"),
        _mk_txns(6, date(2026, 10, 29), 20, DEP_CA, SPEND_CA), currency="CAD", layout="split", date_fmt="mondot")
    s["generic_signed"] = Statement(
        "Generic", ["Northshore Community Credit Union", "Member statements"],
        ["CASEY RIVERA", "12 HARBOUR RD", "VICTORIA BC  V8W 1A1"], "CU-4455667",
        date(2026, 11, 1), date(2026, 11, 30), D("640.10"),
        _mk_txns(7, date(2026, 11, 1), 18, DEP_CA, SPEND_CA), currency="CAD", layout="signed_paren", date_fmt="iso")
    s["long4"] = Statement(
        "Wells Fargo", ["Wells Fargo Bank, N.A.", "P.O. Box 6995", "Portland, OR 97228-6995"],
        ["HARPER NGUYEN", "1520 SE DIVISION ST", "PORTLAND OR 97202"], "9876543210",
        date(2026, 9, 1), date(2026, 9, 30), D("3100.00"),
        _mk_txns(8, date(2026, 9, 1), 150, DEP_US, SPEND_US, deposit_every=6), layout="split",
        date_fmt="md", pages_target=4)
    return s


class Doc:
    def __init__(self, buf):
        self.c = canvas.Canvas(buf, pagesize=letter)
        self.c.setTitle("Statement")

    def text(self, x, y, s, size=9, font="Helvetica", right=False):
        self.c.setFont(font, size)
        if right:
            self.c.drawRightString(x, y, s)
        else:
            self.c.drawString(x, y, s)

    def line(self, x1, y, x2):
        self.c.setLineWidth(0.5)
        self.c.line(x1, y, x2, y)


def _header(doc: Doc, st: Statement, page_no: int):
    y = H - 50
    doc.text(40, y, st.bank_lines[0], 14, "Helvetica-Bold")
    for i, l in enumerate(st.bank_lines[1:]):
        doc.text(40, y - 14 - 11 * i, l, 8)
    doc.text(W - 40, y, "Statement of Account" if st.currency == "CAD" else "Checking Account Statement", 11,
             "Helvetica-Bold", right=True)
    period = f"{st.start.strftime('%B %d, %Y')} through {st.end.strftime('%B %d, %Y')}"
    doc.text(W - 40, y - 15, period, 8, right=True)
    doc.text(W - 40, y - 26, f"Page {page_no}", 8, right=True)
    y -= 60
    for l in st.holder:
        doc.text(50, y, l, 9)
        y -= 11
    doc.text(330, y + 33, f"Account number: {st.account}", 9)
    doc.text(330, y + 22, f"Currency: {st.currency}", 9)
    return y - 14


def _summary(doc: Doc, st: Statement, y):
    rows_l = {
        "Chase": ("Beginning Balance", "Ending Balance"),
        "Bank of America": ("Beginning balance", "Ending balance"),
        "Wells Fargo": ("Beginning balance", "Ending balance"),
    }.get(st.bank, ("Opening balance", "Closing balance"))
    dep_l = "Deposits and Additions" if st.bank == "Chase" else "Total deposits"
    wd_l = "Withdrawals" if st.bank == "Chase" else "Total withdrawals"
    sym = "$" if st.currency == "USD" else ""
    doc.line(40, y, W - 40)
    y -= 14
    doc.text(45, y, rows_l[0], 9, "Helvetica-Bold")
    doc.text(250, y, money(st.opening, sym), 9, right=True)
    y -= 12
    doc.text(45, y, dep_l, 9)
    doc.text(250, y, money(st.credits, sym), 9, right=True)
    y -= 12
    doc.text(45, y, wd_l, 9)
    doc.text(250, y, money(st.debits, sym), 9, right=True)
    y -= 12
    doc.text(45, y, rows_l[1], 9, "Helvetica-Bold")
    doc.text(250, y, money(st.closing, sym), 9, right=True)
    y -= 8
    doc.line(40, y, W - 40)
    return y - 22


def _columns(st: Statement):
    """Return list of (label, right_x) for numeric columns."""
    if st.layout in ("signed", "signed_paren"):
        return [("Amount", 455), ("Balance", 555)]
    if st.layout == "sections":
        return None
    if st.bank == "Wells Fargo":
        return [("Deposits/Credits", 400), ("Withdrawals/Debits", 480), ("Ending daily balance", 565)]
    if st.bank == "TD Canada Trust":
        return [("Withdrawals", 410), ("Deposits", 480), ("Balance", 555)]
    if st.bank == "BMO":
        return [("Debit", 410), ("Credit", 480), ("Balance", 555)]
    return [("Withdrawals ($)", 410), ("Deposits ($)", 480), ("Balance ($)", 555)]


def _table_header(doc: Doc, st: Statement, y):
    doc.text(42, y, "Date", 8, "Helvetica-Bold")
    doc.text(100, y, "Description", 8, "Helvetica-Bold")
    if st.layout == "sections":
        doc.text(555, y, "Amount", 8, "Helvetica-Bold", right=True)
    else:
        for lab, rx in _columns(st):
            doc.text(rx, y, lab, 8, "Helvetica-Bold", right=True)
    doc.line(40, y - 4, W - 40)
    return y - 16


def _footer(doc: Doc, st: Statement):
    doc.text(40, 30, "Member information is fictional sample data generated for testing.", 7)
    doc.c.showPage()


def render(st: Statement) -> bytes:
    buf = io.BytesIO()
    doc = Doc(buf)
    sym = "$" if st.currency == "USD" else ""
    rows = []  # drawable rows: ("bal", label, amount) | ("sec", label) | ("txn", txn, balance, cont)
    bal = st.opening
    if st.layout == "sections":
        rows.append(("sec", "Deposits and other additions"))
        for t in st.txns:
            if t.credit:
                rows.append(("txn", t, None, False))
        rows.append(("total", "Total deposits and other additions", st.credits))
        rows.append(("sec", "Withdrawals and other subtractions"))
        rows.append(("sec2", "ATM and debit card subtractions"))
        for t in st.txns:
            if t.debit:
                rows.append(("txn", t, None, False))
        rows.append(("total", "Total withdrawals and other subtractions", st.debits))
    else:
        rows.append(("open", "Beginning Balance" if st.bank in ("Chase", "Wells Fargo") else "Opening Balance",
                     st.opening))
        for t in st.txns:
            bal = bal + t.credit - t.debit
            rows.append(("txn", t, bal, False))
            if st.multi_line:
                rows.append(("cont", "REF " + str(abs(hash(t.desc)) % 10**8).zfill(8) + " " + t.d.strftime("%j"), None, True))
        rows.append(("close", "Ending Balance" if st.bank in ("Chase", "Wells Fargo") else "Closing Balance",
                     st.closing))

    page = 1
    y = _header(doc, st, page)
    y = _summary(doc, st, y)
    doc.text(42, y, "Transaction Detail" if st.bank != "Chase" else "TRANSACTION DETAIL", 10, "Helvetica-Bold")
    y -= 16
    y = _table_header(doc, st, y)
    bottom = 55
    for r in rows:
        if y < bottom:
            _footer(doc, st)
            page += 1
            y = _header(doc, st, page)
            y = _table_header(doc, st, y)
        kind = r[0]
        if kind == "sec":
            doc.text(42, y, r[1], 9, "Helvetica-Bold")
        elif kind == "sec2":
            doc.text(50, y, r[1], 8, "Helvetica-Oblique")
        elif kind == "total":
            doc.text(60, y, r[1], 8, "Helvetica-Bold")
            doc.text(555, y, money(r[2], sym), 8, "Helvetica-Bold", right=True)
            y -= 6
        elif kind in ("open", "close"):
            doc.text(100, y, r[1], 8, "Helvetica-Bold")
            rx = _columns(st)[-1][1]
            doc.text(rx, y, money(r[2], sym), 8, "Helvetica-Bold", right=True)
        elif kind == "cont":
            doc.text(100, y, r[1], 8)
        else:
            t, rb = r[1], r[2]
            doc.text(42, y, fmt_date(t.d, st.date_fmt), 8)
            doc.text(100, y, t.desc, 8)
            if st.layout == "sections":
                doc.text(555, y, money(t.credit or t.debit, sym), 8, right=True)
            elif st.layout == "signed":
                amt = t.credit - t.debit
                doc.text(455, y, money(amt, sym), 8, right=True)
                doc.text(555, y, money(rb, sym), 8, right=True)
            elif st.layout == "signed_paren":
                amt = t.credit - t.debit
                doc.text(455, y, money(amt, "", paren_neg=True), 8, right=True)
                doc.text(555, y, money(rb), 8, right=True)
            else:
                cols = _columns(st)
                debit_first = st.bank != "Wells Fargo"  # Wells Fargo lists Deposits/Credits before Withdrawals/Debits
                if t.debit:
                    doc.text(cols[0 if debit_first else 1][1], y, money(t.debit, sym), 8, right=True)
                if t.credit:
                    doc.text(cols[1 if debit_first else 0][1], y, money(t.credit, sym), 8, right=True)
                b = money(rb, sym)
                if st.bank == "BMO":
                    b = f"{rb:,.2f}"
                doc.text(cols[2][1], y, b, 8, right=True)
        y -= 12
    if st.layout == "sections":
        y -= 10
        doc.text(42, y, "Ending balance", 9, "Helvetica-Bold")
        doc.text(555, y, money(st.closing, sym), 9, "Helvetica-Bold", right=True)
    _footer(doc, st)
    doc.c.save()
    return buf.getvalue()


def scanned_pdf(source: bytes) -> bytes:
    """Rasterize a text PDF into an image-only PDF (simulates a scan)."""
    import pypdfium2 as pdfium
    src = pdfium.PdfDocument(source)
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=letter)
    from reportlab.lib.utils import ImageReader
    for i in range(len(src)):
        img = src[i].render(scale=1.6).to_pil()
        c.drawImage(ImageReader(img), 0, 0, W, H)
        c.showPage()
    c.save()
    return buf.getvalue()


def empty_pdf() -> bytes:
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=letter)
    c.showPage()
    c.save()
    return buf.getvalue()


def build_all(outdir: str) -> dict[str, dict]:
    os.makedirs(outdir, exist_ok=True)
    meta = {}
    sts = statements()
    for name, st in sts.items():
        data = render(st)
        with open(os.path.join(outdir, f"{name}.pdf"), "wb") as fh:
            fh.write(data)
        meta[name] = {"bank": st.bank, "opening": str(st.opening), "closing": str(st.closing),
                      "credits": str(st.credits), "debits": str(st.debits), "txns": len(st.txns),
                      "currency": st.currency}
    with open(os.path.join(outdir, "scanned.pdf"), "wb") as fh:
        fh.write(scanned_pdf(render(sts["chase"])))
    with open(os.path.join(outdir, "empty.pdf"), "wb") as fh:
        fh.write(empty_pdf())
    return meta


if __name__ == "__main__":
    out = sys.argv[1] if len(sys.argv) > 1 else os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures")
    import json
    print(json.dumps(build_all(out), indent=1))
