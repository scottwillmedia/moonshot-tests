"""StatementHonest - bank statement PDF parser + exporters (pure in-memory, pypdf).

Pipeline:
  1. Extract positioned text fragments per page with pypdf (visitor_text), group into visual lines.
  2. Find the transaction table header (Date / Description / Withdrawals|Debits / Deposits|Credits / Amount / Balance)
     and derive column x-ranges from the header word positions.
  3. Walk rows: opening/closing balance rows, section headings (BofA-style "Deposits and other additions"),
     dated transaction rows, continuation lines.
  4. Assign each numeric token to a column by its right edge; classify debit vs credit by column, sign,
     section, or running-balance delta.
  5. Balance proof: opening + credits - debits == closing (exact cents), plus per-row running-balance checks.
"""
from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation

from pypdf import PdfReader

FREE_PAGE_LIMIT = 3
MAX_PAGES_HARD = 60

MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}
MON = r"(?:jan|feb|mar|apr|may|jun|jul|aug|sept?|oct|nov|dec)[a-z]*\.?"

DATE_PATTERNS = [
    ("iso", re.compile(r"^(\d{4})-(\d{2})-(\d{2})$")),
    ("mdy", re.compile(r"^(\d{1,2})/(\d{1,2})/(\d{2}|\d{4})$")),
    ("md", re.compile(r"^(\d{1,2})/(\d{1,2})$")),
    ("mon_d", re.compile(rf"^({MON})\s*(\d{{1,2}})(?:,?\s*(\d{{4}}))?$", re.I)),
    ("d_mon", re.compile(rf"^(\d{{1,2}})\s*({MON})(?:,?\s*(\d{{4}}))?$", re.I)),
    ("mon_d_dash", re.compile(rf"^({MON})-(\d{{1,2}})$", re.I)),
]

AMOUNT_RE = re.compile(
    r"^(?P<neg1>[-\u2212])?\(?(?P<neg2>[-\u2212])?\s?(?:C?\$|USD|CAD)?\s?(?P<num>\d{1,3}(?:,\d{3})*\.\d{2}|\d+\.\d{2})"
    r"\)?(?P<neg3>-)?(?P<crdr>CR|DR)?$", re.I)

OPEN_RE = re.compile(r"\b(beginning|opening|previous|starting)\s+balance\b|\bbalance\s+(forward|brought\s+forward|from\s+previous)", re.I)
CLOSE_RE = re.compile(r"\b(ending|closing|new)\s+balance\b|\bbalance\s+carried\s+forward\b", re.I)
TOTAL_DEP_RE = re.compile(r"\btotal\s+(deposits|credits|additions|deposits\s+and\s+(additions|other\s+credits))", re.I)
TOTAL_WD_RE = re.compile(r"\btotal\s+(withdrawals|debits|subtractions|withdrawals\s+and\s+(other\s+subtractions|debits))", re.I)

BANK_PATTERNS = [
    ("Chase", re.compile(r"jpmorgan\s+chase|chase\s+bank|\bchase\b", re.I)),
    ("TD Canada Trust / TD Bank", re.compile(r"td\s+canada\s+trust|toronto-dominion|\btd\s+bank\b", re.I)),
    ("RBC Royal Bank", re.compile(r"royal\s+bank\s+of\s+canada|\brbc\b", re.I)),
    ("Bank of America", re.compile(r"bank\s+of\s+america", re.I)),
    ("Wells Fargo", re.compile(r"wells\s+fargo", re.I)),
    ("BMO", re.compile(r"bank\s+of\s+montreal|\bbmo\b", re.I)),
]


class ParseError(Exception):
    def __init__(self, message: str, code: str = "parse_error"):
        super().__init__(message)
        self.code = code


@dataclass
class Frag:
    x0: float
    x1: float
    y: float
    text: str


@dataclass
class Line:
    y: float
    frags: list[Frag] = field(default_factory=list)
    page: int = 0

    @property
    def text(self) -> str:
        return " ".join(f.text for f in sorted(self.frags, key=lambda f: f.x0)).strip()


def _q(v: Decimal) -> Decimal:
    return v.quantize(Decimal("0.01"))


def parse_amount(tok: str):
    """Return (Decimal signed value, had_explicit_sign_or_marker) or None."""
    t = tok.strip().replace("\u00a0", "")
    m = AMOUNT_RE.match(t)
    if not m:
        return None
    try:
        v = Decimal(m.group("num").replace(",", ""))
    except InvalidOperation:
        return None
    neg = bool(m.group("neg1") or m.group("neg2") or m.group("neg3") or (t.startswith("(") and t.endswith(")")))
    marker = (m.group("crdr") or "").upper()
    if marker == "DR":
        neg = True
    return (-v if neg else v), (neg or bool(marker))


def _is_amount(tok: str) -> bool:
    return parse_amount(tok) is not None


# ------------------------------------------------------------------ extraction
def _page_lines(page, page_no: int) -> list[Line]:
    frags: list[Frag] = []

    def visitor(text, cm, tm, font_dict, font_size):
        if not text or not text.strip():
            return
        # position = text matrix x translation (good enough for non-rotated statement text)
        x = tm[4] * cm[0] + tm[5] * cm[2] + cm[4]
        y = tm[4] * cm[1] + tm[5] * cm[3] + cm[5]
        size = font_size or 9
        frags.append(Frag(x, x, y, text.strip()))
        frags[-1].x1 = x + _approx_width(text, size, font_dict)

    page.extract_text(visitor_text=visitor)
    lines: list[Line] = []
    for f in sorted(frags, key=lambda f: -f.y):
        for ln in lines:
            if abs(ln.y - f.y) <= 2.5:
                ln.frags.append(f)
                break
        else:
            lines.append(Line(f.y, [f], page_no))
    for ln in lines:
        ln.frags = _split_fragments(ln.frags)
    return lines


def _approx_width(text: str, size: float, font_dict) -> float:
    # Helvetica-like average; only used for right-edge estimates, refined below by header alignment.
    w = 0.0
    for ch in text:
        if ch.isdigit() or ch in "$,.":
            w += 0.556
        elif ch.isupper():
            w += 0.7
        elif ch == " ":
            w += 0.278
        else:
            w += 0.52
    return w * float(size or 9)


def _split_fragments(frags: list[Frag]) -> list[Frag]:
    """A fragment may contain several columns separated by wide gaps ('11/01   PAYROLL ... $5.00  $10.00').
    Split on 2+ spaces and estimate sub-positions proportionally."""
    out: list[Frag] = []
    for f in sorted(frags, key=lambda f: f.x0):
        parts = [p for p in re.split(r"\s{2,}", f.text) if p.strip()]
        if len(parts) <= 1:
            f.text = re.sub(r"\s+", " ", f.text).strip()
            out.append(f)
            continue
        total_chars = len(f.text)
        width = max(f.x1 - f.x0, 1.0)
        per = width / max(total_chars, 1)
        pos = 0
        for p in parts:
            idx = f.text.index(p, pos)
            x0 = f.x0 + idx * per
            x1 = x0 + len(p) * per
            out.append(Frag(x0, x1, f.y, p.strip()))
            pos = idx + len(p)
    return out


def extract_lines(data: bytes, max_pages: int | None) -> tuple[list[list[Line]], int, int]:
    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted:
            try:
                reader.decrypt("")
            except Exception:
                raise ParseError("This PDF is password-protected. Please remove the password and try again.", "encrypted")
        total = len(reader.pages)
    except ParseError:
        raise
    except Exception:
        raise ParseError("That file doesn't look like a readable PDF.", "invalid_pdf")
    if total == 0:
        raise ParseError("The PDF has no pages.", "empty_pdf")
    n = total if max_pages is None else min(total, max_pages)
    n = min(n, MAX_PAGES_HARD)
    pages = []
    chars = 0
    for i in range(n):
        try:
            lns = _page_lines(reader.pages[i], i + 1)
        except Exception:
            lns = []
        chars += sum(len(l.text) for l in lns)
        pages.append(lns)
    return pages, total, chars


# ------------------------------------------------------------------ dates
def _match_date(tokens: list[str]):
    """Try to read a date from the first 1-3 tokens. Returns (kind, groups, consumed) or None."""
    for k in (3, 2, 1):
        if len(tokens) < k:
            continue
        cand = " ".join(tokens[:k])
        for kind, rx in DATE_PATTERNS:
            m = rx.match(cand)
            if m:
                return kind, m.groups(), k
    return None


def _to_date(kind, groups, start: date | None, end: date | None) -> date | None:
    def yr_default(month):
        if end and start:
            if start.year != end.year:
                return start.year if month >= start.month else end.year
            return end.year
        return (end or start or date.today()).year

    try:
        if kind == "iso":
            return date(int(groups[0]), int(groups[1]), int(groups[2]))
        if kind == "mdy":
            y = int(groups[2])
            y = y + 2000 if y < 100 else y
            return date(y, int(groups[0]), int(groups[1]))
        if kind == "md":
            mo, d = int(groups[0]), int(groups[1])
            return date(yr_default(mo), mo, d)
        if kind in ("mon_d", "mon_d_dash"):
            mo = MONTHS[groups[0][:3].lower()]
            y = int(groups[2]) if len(groups) > 2 and groups[2] else yr_default(mo)
            return date(y, mo, int(groups[1]))
        if kind == "d_mon":
            mo = MONTHS[groups[1][:3].lower()]
            y = int(groups[2]) if groups[2] else yr_default(mo)
            return date(y, mo, int(groups[0]))
    except (ValueError, KeyError):
        return None
    return None


PERIOD_RE = re.compile(
    rf"({MON}\s+\d{{1,2}},?\s+\d{{4}}|\d{{1,2}}\s+{MON},?\s+\d{{4}}|\d{{1,2}}/\d{{1,2}}/\d{{2,4}}|\d{{4}}-\d{{2}}-\d{{2}})"
    rf"\s*(?:through|to|-|\u2013|\u2014)\s*"
    rf"({MON}\s+\d{{1,2}},?\s+\d{{4}}|\d{{1,2}}\s+{MON},?\s+\d{{4}}|\d{{1,2}}/\d{{1,2}}/\d{{2,4}}|\d{{4}}-\d{{2}}-\d{{2}})",
    re.I)


def _loose_date(s: str) -> date | None:
    s = s.strip().replace(",", "")
    for fmt in ("%B %d %Y", "%b %d %Y", "%b. %d %Y", "%d %B %Y", "%d %b %Y", "%m/%d/%Y", "%m/%d/%y", "%Y-%m-%d"):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            pass
    return None


# ------------------------------------------------------------------ header / columns
HDR_DATE = re.compile(r"^(date|dates|transaction\s+date|posting\s+date|posted)$", re.I)
COL_DEBIT = re.compile(r"withdrawals?|debits?|money\s+out|paid\s+out|subtractions?|charges?", re.I)
COL_CREDIT = re.compile(r"deposits?|credits?|money\s+in|paid\s+in|additions?", re.I)
COL_AMOUNT = re.compile(r"^amounts?(\s*\(\$?\))?$|^amount", re.I)
COL_BAL = re.compile(r"balance", re.I)


def _detect_header(lines: list[Line]):
    """Return dict of column right-edge anchors or None."""
    for idx, ln in enumerate(lines):
        fr = sorted(ln.frags, key=lambda f: f.x0)
        texts = [f.text for f in fr]
        joined = " ".join(texts).lower()
        if "date" not in joined or not re.search(r"description|details|transaction|particulars|activity", joined):
            continue
        cols = {}
        # merge header fragments into labelled groups
        groups = []
        for f in fr:
            groups.append([f.text, f.x0, f.x1])
        # combine adjacent words belonging to one header label (e.g. "Deposits/Credits", "Ending daily balance")
        for g in groups:
            lab = g[0].lower()
            if re.fullmatch(r"date|transaction date|posting date", lab):
                cols.setdefault("date", g)
            elif COL_BAL.search(lab) and not COL_DEBIT.search(lab) and not COL_CREDIT.search(lab):
                cols["balance"] = g
            elif COL_DEBIT.search(lab) and COL_CREDIT.search(lab):
                pass
            elif COL_DEBIT.search(lab):
                cols.setdefault("debit", g)
            elif COL_CREDIT.search(lab):
                cols.setdefault("credit", g)
            elif COL_AMOUNT.search(lab):
                cols.setdefault("amount", g)
        # handle multi-word header labels split into separate fragments, e.g. "Ending" "daily" "balance"
        if "balance" not in cols:
            for g in groups:
                if COL_BAL.search(g[0].lower()):
                    cols["balance"] = g
        if "date" in cols and ("amount" in cols or "debit" in cols or "credit" in cols or "balance" in cols):
            return idx, cols
    return None


def _numeric_frags(ln: Line):
    out = []
    for f in ln.frags:
        pa = parse_amount(f.text)
        if pa is not None:
            out.append((f, pa))
    return out


# ------------------------------------------------------------------ main parse
def parse_statement(data: bytes, max_pages: int | None = FREE_PAGE_LIMIT) -> dict:
    pages, total_pages, chars = extract_lines(data, max_pages)
    pages_parsed = len(pages)
    all_lines = [ln for p in pages for ln in p]
    if chars < 40:
        return {
            "ok": False, "code": "scanned_pdf",
            "error": "This PDF has no readable text layer - it looks like a scan or photo. "
                     "The free preview reads text-based statements downloaded from online banking. "
                     "OCR for scanned statements is planned for the full version.",
            "pages_total": total_pages, "pages_parsed": pages_parsed,
        }

    full_text = "\n".join(ln.text for ln in all_lines)
    bank = "Unknown / generic"
    head = "\n".join(ln.text for ln in pages[0][:8]) if pages and pages[0] else full_text[:600]
    for name, rx in BANK_PATTERNS:
        if rx.search(head):
            bank = name
            break
    currency = "CAD" if re.search(r"\bCAD\b|canada|ontario|quebec|toronto|royal bank|bmo", full_text[:3000], re.I) else "USD"

    start = end = None
    m = PERIOD_RE.search(full_text)
    if m:
        start, end = _loose_date(m.group(1)), _loose_date(m.group(2))

    # summary balances (first occurrence anywhere)
    summary = {"opening": None, "closing": None, "deposits": None, "withdrawals": None}
    for ln in all_lines:
        t = ln.text
        nums = [pa[0] for _, pa in _numeric_frags(ln)]
        if not nums:
            continue
        if summary["opening"] is None and OPEN_RE.search(t) and not _starts_with_date(ln):
            summary["opening"] = abs(nums[-1]) if not _neg_balance(ln) else nums[-1]
        elif summary["closing"] is None and CLOSE_RE.search(t) and not _starts_with_date(ln) and not t.lower().startswith("total"):
            summary["closing"] = nums[-1]
        if summary["deposits"] is None and TOTAL_DEP_RE.search(t):
            summary["deposits"] = abs(nums[-1])
        if summary["withdrawals"] is None and TOTAL_WD_RE.search(t):
            summary["withdrawals"] = abs(nums[-1])

    txns: list[dict] = []
    warnings: list[str] = []
    row_opening = row_closing = None
    header = None
    section = None  # "credit" | "debit" | None
    running = None
    running_checks = {"checked": 0, "mismatched": 0}
    last_txn = None
    in_table = False

    for page_lines in pages:
        hdr = _detect_header(page_lines)
        if hdr is not None:
            header = hdr[1]
            start_idx = hdr[0] + 1
            in_table = True
        elif in_table and header is not None:
            start_idx = 0  # continuation page without repeated header: keep previous columns
        else:
            continue
        cols = header
        anchors = _anchors_from_rows(page_lines[start_idx:], cols)
        for ln in page_lines[start_idx:]:
            fr = sorted(ln.frags, key=lambda f: f.x0)
            if not fr:
                continue
            t = ln.text
            low = t.lower()
            if _detect_header([ln]) is not None:
                continue
            if re.search(r"member information is fictional|page \d+ of \d+", low):
                continue
            tokens = [f.text for f in fr]
            dm = _match_date(tokens)
            nums = _numeric_frags(ln)

            # section headings (BofA style)
            if not nums and not dm:
                if re.search(r"deposits and other additions|deposits and additions|deposits and other credits|^deposits$|^credits$", low):
                    section = "credit"
                    continue
                if re.search(r"withdrawals and other (subtractions|debits)|withdrawals and other|^withdrawals$|^debits$|"
                             r"atm and debit card|other subtractions|checks?$|service fees", low) and len(low) < 60:
                    section = "debit"
                    continue
                if last_txn is not None and fr[0].x0 > 60 and len(t) < 90 and not re.search(r"total|balance", low):
                    last_txn["description"] = (last_txn["description"] + " " + t).strip()
                continue

            if OPEN_RE.search(t) and not dm:
                if nums:
                    row_opening = nums[-1][1][0]
                    running = row_opening
                last_txn = None
                continue
            if CLOSE_RE.search(t) and not dm:
                if nums:
                    row_closing = nums[-1][1][0]
                last_txn = None
                continue
            if low.startswith("total") or " total " in f" {low} ":
                last_txn = None
                continue
            if dm is None:
                continue

            kind, groups, consumed = dm
            d = _to_date(kind, groups, start, end)
            desc_frags = []
            amounts = []
            for f in fr[consumed:]:
                pa = parse_amount(f.text)
                if pa is not None:
                    amounts.append((f, pa))
                else:
                    desc_frags.append(f)
            if not amounts:
                continue
            desc = " ".join(f.text for f in desc_frags).strip()
            debit = credit = Decimal("0")
            balance = None
            classified = []
            for f, (val, signed) in amounts:
                col = _assign_col(f, anchors)
                classified.append((col, val, signed))
            bal_items = [c for c in classified if c[0] == "balance"]
            amt_items = [c for c in classified if c[0] != "balance"]
            if bal_items:
                balance = bal_items[-1][1]
            if not amt_items and balance is not None and len(classified) == 1:
                # single number and it's in balance column? treat as amount if no balance column exists
                if "balance" not in cols:
                    amt_items, balance = bal_items, None
            if not amt_items:
                continue
            col, val, signed = amt_items[0]
            direction = None
            if col == "debit":
                direction = "debit"
            elif col == "credit":
                direction = "credit"
            elif signed and val < 0:
                direction = "debit"
            elif section in ("credit", "debit") and "debit" not in cols and "credit" not in cols:
                direction = section
            if balance is not None and running is not None:
                delta = _q(balance - running)
                running_checks["checked"] += 1
                expect = abs(val)
                if abs(abs(delta) - expect) <= Decimal("0.005") and delta != 0:
                    # Running-balance delta is the most reliable direction signal.
                    direction = "credit" if delta > 0 else "debit"
                else:
                    if direction is None and delta != 0:
                        direction = "credit" if delta > 0 else "debit"
                    running_checks["mismatched"] += 1
            if direction is None:
                direction = "credit" if val > 0 else "debit"
                if col == "amount" and "balance" not in cols and section is None and not signed:
                    warnings.append("Some amounts had no sign or debit/credit column; assumed positive = deposit.")
            if direction == "debit":
                debit = abs(val)
            else:
                credit = abs(val)
            if balance is not None:
                running = balance
            elif running is not None:
                running = _q(running + credit - debit)
            txn = {"date": d.isoformat() if d else "", "description": desc,
                   "debit": debit, "credit": credit, "balance": balance, "page": ln.page}
            txns.append(txn)
            last_txn = txn

    opening = summary["opening"] if summary["opening"] is not None else row_opening
    truncated = total_pages > pages_parsed
    closing = summary["closing"] if summary["closing"] is not None else row_closing
    closing_source = "statement"
    if truncated and row_closing is None and txns and txns[-1]["balance"] is not None:
        # Closing balance is for the whole statement; for a partial preview use the last running balance shown.
        closing = txns[-1]["balance"]
        closing_source = "last_running_balance_in_preview"
    if opening is None and txns and txns[0]["balance"] is not None:
        opening = _q(txns[0]["balance"] - txns[0]["credit"] + txns[0]["debit"])
    if closing is None and txns and txns[-1]["balance"] is not None:
        closing = txns[-1]["balance"]
        closing_source = "last_running_balance"

    credits = _q(sum((x["credit"] for x in txns), Decimal("0")))
    debits = _q(sum((x["debit"] for x in txns), Decimal("0")))

    if not txns:
        return {"ok": False, "code": "no_transactions",
                "error": "We could read text in this PDF but couldn't find a transaction table. "
                         "Please upload a bank or credit-card statement PDF downloaded from online banking.",
                "pages_total": total_pages, "pages_parsed": pages_parsed, "bank": bank}

    check = {"opening": opening, "credits": credits, "debits": debits, "closing": closing}
    if opening is not None and closing is not None:
        computed = _q(opening + credits - debits)
        diff = _q(computed - closing)
        passed = diff == 0
    else:
        computed = diff = None
        passed = False
    summary_match = None
    if summary["deposits"] is not None and summary["withdrawals"] is not None and not truncated:
        summary_match = (summary["deposits"] == credits and summary["withdrawals"] == debits)

    flagged = []
    if running_checks["mismatched"]:
        flagged.append(f"{running_checks['mismatched']} row(s) where the running balance doesn't match the amount.")
    if not passed:
        flagged.append("Balance proof did not reconcile - one or more lines may be missing or misread.")

    return {
        "ok": True,
        "bank": bank,
        "currency": currency,
        "period": {"start": start.isoformat() if start else None, "end": end.isoformat() if end else None},
        "pages_total": total_pages,
        "pages_parsed": pages_parsed,
        "free_page_limit": FREE_PAGE_LIMIT,
        "truncated": truncated,
        "transactions": [_ser_txn(x) for x in txns],
        "transaction_count": len(txns),
        "balance_check": {
            "opening": _s(opening), "credits": _s(credits), "debits": _s(debits), "closing": _s(closing),
            "computed_closing": _s(computed), "difference": _s(diff),
            "passed": bool(passed),
            "status": "verified" if passed else "mismatch",
            "closing_source": closing_source,
            "formula": "Opening Balance + Credits - Debits = Closing Balance",
            "summary_totals_match": summary_match,
            "running_balance_rows_checked": running_checks["checked"],
            "running_balance_rows_mismatched": running_checks["mismatched"],
        },
        "statement_summary": {k: _s(v) for k, v in summary.items()},
        "flagged": flagged,
        "warnings": sorted(set(warnings)),
    }


def _s(v):
    return None if v is None else f"{_q(v):.2f}"


def _ser_txn(x):
    return {"date": x["date"], "description": x["description"],
            "debit": f"{x['debit']:.2f}" if x["debit"] else "",
            "credit": f"{x['credit']:.2f}" if x["credit"] else "",
            "amount": f"{(x['credit'] - x['debit']):.2f}",
            "balance": "" if x["balance"] is None else f"{x['balance']:.2f}",
            "page": x["page"]}


def _starts_with_date(ln: Line) -> bool:
    fr = sorted(ln.frags, key=lambda f: f.x0)
    return _match_date([f.text for f in fr]) is not None


def _neg_balance(ln: Line) -> bool:
    for f, (v, signed) in _numeric_frags(ln):
        return v < 0
    return False


def _anchors_from_rows(lines: list[Line], cols: dict) -> dict:
    """Estimate right-edge x for each numeric column using header positions and observed numeric tokens."""
    anchors = {}
    rights = []
    for ln in lines:
        for f, _ in _numeric_frags(ln):
            rights.append(f.x1)
    # cluster right edges
    clusters: list[list[float]] = []
    for r in sorted(rights):
        if clusters and r - clusters[-1][-1] <= 6:
            clusters[-1].append(r)
        else:
            clusters.append([r])
    centers = [sum(c) / len(c) for c in clusters if len(c) >= 1]
    names = [k for k in ("debit", "credit", "amount", "balance") if k in cols]
    # order columns by header x
    names.sort(key=lambda k: cols[k][1])
    # match each column name to the cluster whose center is nearest to header right edge (headers are right aligned
    # over numbers usually, but may be left aligned). Use nearest center to header span.
    used = set()
    for k in names:
        hx0, hx1 = cols[k][1], cols[k][2]
        best, bd = None, 1e9
        for i, c in enumerate(centers):
            if i in used:
                continue
            dist = 0 if hx0 - 8 <= c <= hx1 + 8 else min(abs(c - hx0), abs(c - hx1))
            if dist < bd:
                best, bd = i, dist
        if best is not None and bd < 60:
            anchors[k] = centers[best]
            used.add(best)
        else:
            anchors[k] = hx1
    anchors["_order"] = names
    return anchors


def _assign_col(f: Frag, anchors: dict) -> str:
    names = anchors.get("_order", [])
    if not names:
        return "amount"
    best = min(names, key=lambda k: min(abs(f.x1 - anchors[k]), abs(f.x0 - anchors[k]) * 0.5 + abs(f.x1 - anchors[k]) * 0.5))
    return best


# ------------------------------------------------------------------ exporters
def to_csv(result: dict) -> str:
    out = io.StringIO()
    w = csv.writer(out, lineterminator="\r\n")
    w.writerow(["Date", "Description", "Debit", "Credit", "Amount", "Balance"])
    for t in result["transactions"]:
        w.writerow([t["date"], t["description"], t["debit"], t["credit"], t["amount"], t["balance"]])
    return out.getvalue()


def to_xero_csv(result: dict) -> str:
    out = io.StringIO()
    w = csv.writer(out, lineterminator="\r\n")
    w.writerow(["Date", "Amount", "Payee", "Description", "Reference"])
    for t in result["transactions"]:
        d = t["date"]
        if d:
            y, m, dd = d.split("-")
            d = f"{dd}/{m}/{y}"
        w.writerow([d, t["amount"], t["description"][:50], t["description"], ""])
    return out.getvalue()


def _ofx_date(d: str) -> str:
    return d.replace("-", "") + "120000" if d else ""


def _esc(s: str) -> str:
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def to_qbo(result: dict, now: datetime | None = None) -> str:
    now = now or datetime.now(timezone.utc)
    txns = result["transactions"]
    dates = sorted(t["date"] for t in txns if t["date"])
    period = result.get("period") or {}
    dtstart = (period.get("start") or (dates[0] if dates else "")).replace("-", "")
    dtend = (period.get("end") or (dates[-1] if dates else "")).replace("-", "")
    bc = result["balance_check"]
    lines = [
        "OFXHEADER:100", "DATA:OFXSGML", "VERSION:102", "SECURITY:NONE", "ENCODING:USASCII",
        "CHARSET:1252", "COMPRESSION:NONE", "OLDFILEUID:NONE", "NEWFILEUID:NONE", "",
        "<OFX>", "<SIGNONMSGSRSV1>", "<SONRS>", "<STATUS>", "<CODE>0", "<SEVERITY>INFO", "</STATUS>",
        f"<DTSERVER>{now.strftime('%Y%m%d%H%M%S')}", "<LANGUAGE>ENG", "</SONRS>", "</SIGNONMSGSRSV1>",
        "<BANKMSGSRSV1>", "<STMTTRNRS>", "<TRNUID>1", "<STATUS>", "<CODE>0", "<SEVERITY>INFO", "</STATUS>",
        "<STMTRS>", f"<CURDEF>{result.get('currency', 'USD')}", "<BANKACCTFROM>", "<BANKID>000000000",
        "<ACCTID>STATEMENTHONEST", "<ACCTTYPE>CHECKING", "</BANKACCTFROM>", "<BANKTRANLIST>",
        f"<DTSTART>{dtstart}", f"<DTEND>{dtend}",
    ]
    for i, t in enumerate(txns, 1):
        amt = Decimal(t["amount"])
        name = _esc(t["description"])[:32]
        memo = _esc(t["description"])
        lines += ["<STMTTRN>", f"<TRNTYPE>{'CREDIT' if amt >= 0 else 'DEBIT'}", f"<DTPOSTED>{_ofx_date(t['date'])}",
                  f"<TRNAMT>{amt:.2f}", f"<FITID>{(t['date'] or 'NA').replace('-', '')}{i:04d}",
                  f"<NAME>{name}", f"<MEMO>{memo}", "</STMTTRN>"]
    lines += ["</BANKTRANLIST>", "<LEDGERBAL>", f"<BALAMT>{bc.get('closing') or '0.00'}",
              f"<DTASOF>{dtend}120000" if dtend else "<DTASOF>", "</LEDGERBAL>",
              "</STMTRS>", "</STMTTRNRS>", "</BANKMSGSRSV1>", "</OFX>", ""]
    return "\r\n".join(lines)


EXPORTERS = {
    "csv": (to_csv, "text/csv", "csv"),
    "xero": (to_xero_csv, "text/csv", "csv"),
    "qbo": (to_qbo, "application/vnd.intu.qbo", "qbo"),
}
