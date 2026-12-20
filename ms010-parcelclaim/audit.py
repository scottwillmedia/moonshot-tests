"""ParcelClaim audit engine: parse FedEx/UPS billing CSVs and find refundable charges.

Pure functions, no disk I/O. Rules are based on the carrier pages checked on Dec 19, 2026:
- FedEx Money-Back Guarantee page (fedex.com/en-us/service-guide/money-back-guarantee.html):
  covered services effective Feb 12, 2026; A.M. commitments of 12 p.m. or earlier extended
  90 minutes from Nov 21, 2026 to Jan 4, 2027; all other services suspended.
- UPS Service Guarantee: Next Day Air Early / Next Day Air / Next Day Air Saver /
  2nd Day Air A.M. / Worldwide Express family; Ground, 2nd Day Air, 3 Day Select suspended.
"""
from __future__ import annotations

import csv
import io
import re
from datetime import date, datetime, time, timedelta

MAX_ROWS = 50000

FEDEX_HOLIDAY_START = date(2026, 11, 21)
FEDEX_HOLIDAY_END = date(2027, 1, 4)
HOLIDAY_EXTENSION_MIN = 90
CLAIM_WINDOW_DAYS = 15

# Last season FedEx suspended the MBG for shipments on/after Dec 1, 2025. If FedEx announces a
# suspension this season, add (start, end_or_None) tuples here. Empty = no suspension announced.
FEDEX_SUSPENSIONS: list[tuple[date, date | None]] = []


def _norm(s: str) -> str:
    s = (s or "").lower().replace("\u00ae", "").replace("\u2122", "")
    s = re.sub(r"\ba\.?\s?m\b\.?", "am", s)
    s = re.sub(r"\bp\.?\s?m\b\.?", "pm", s)
    return re.sub(r"[^a-z0-9]+", " ", s).strip()


def classify_service(carrier: str, service: str) -> tuple[str, str]:
    """Return (kind, label). kind is guaranteed | suspended | unknown."""
    s = _norm(service)
    if not s:
        return "unknown", service
    if carrier == "UPS":
        if "ground" in s or "surepost" in s or "mail innovation" in s:
            return "suspended", "UPS Ground services are not covered by the UPS Service Guarantee"
        if "3 day select" in s or "three day select" in s:
            return "suspended", "UPS 3 Day Select guarantee is suspended"
        if "2nd day air" in s or "2 day air" in s or "second day air" in s:
            if re.search(r"\bam\b", s):
                return "guaranteed", "UPS 2nd Day Air A.M."
            return "suspended", "UPS 2nd Day Air (non-A.M.) guarantee is suspended"
        if "next day air" in s or "worldwide express" in s or "worldwide saver" in s or "express plus" in s:
            return "guaranteed", service.strip()
        if "standard" in s or "expedited" in s:
            return "suspended", "UPS Standard/Expedited are not guaranteed air services"
        return "unknown", service.strip()
    if "ground" in s or "home delivery" in s or "smartpost" in s or "economy" in s:
        return "suspended", "FedEx Ground / Home Delivery guarantee is suspended until further notice"
    if "express saver" in s:
        return "suspended", "FedEx Express Saver guarantee is suspended until further notice"
    if "2day" in s or "2 day" in s:
        if re.search(r"\bam\b", s):
            return "guaranteed", "FedEx 2Day A.M."
        return "suspended", "FedEx 2Day (non-A.M.) guarantee is suspended until further notice"
    if ("overnight" in s or "international first" in s or "international priority" in s
            or "1day freight" in s or "1 day freight" in s):
        return "guaranteed", service.strip()
    return "unknown", service.strip()


def fedex_holiday_extension_applies(service: str, commit_t: time | None, residential: bool | None) -> bool:
    """FedEx extends A.M. commitments (<= 12:00) by 90 min, Nov 21 2026 - Jan 4 2027, on listed
    services. Standard Overnight is not listed. Residential 1:30 p.m. commitments *may* be extended."""
    s = _norm(service)
    if "standard overnight" in s:
        return False
    listed = ("first overnight" in s or "priority overnight" in s
              or (("2day" in s or "2 day" in s) and bool(re.search(r"\bam\b", s)))
              or "international first" in s or "international priority" in s
              or "1day freight" in s or "1 day freight" in s)
    if not listed or commit_t is None:
        return False
    if commit_t <= time(12, 0):
        return True
    if residential and commit_t == time(13, 30):
        return True
    return False


def in_suspension(ship: date | None) -> bool:
    if ship is None:
        return False
    for start, end in FEDEX_SUSPENSIONS:
        if ship >= start and (end is None or ship <= end):
            return True
    return False


ALIASES: dict[str, list[str]] = {
    "tracking": ["express or ground tracking id", "tracking number", "tracking id", "tracking no", "tracking",
                 "air waybill number", "air waybill no", "lead shipment number", "shipment tracking number"],
    "carrier": ["carrier", "carrier name", "shipping carrier"],
    "service": ["service type", "service level", "service", "service name", "shipping service"],
    "ship_date": ["shipment date", "ship date", "transaction date", "pickup date", "shipped date", "date shipped"],
    "invoice_date": ["invoice date", "bill date", "billing date"],
    "invoice_number": ["invoice number", "invoice no", "invoice"],
    "commit_date": ["committed delivery date", "commitment date", "scheduled delivery date", "promised delivery date",
                    "guaranteed delivery date", "commit date", "delivery commitment date", "estimated delivery date"],
    "commit_time": ["committed delivery time", "commitment time", "scheduled delivery time", "promised delivery time",
                    "guaranteed delivery time", "commit time", "delivery commitment time", "committed time"],
    "commit_dt": ["committed delivery", "commitment datetime", "scheduled delivery", "promised delivery",
                  "committed delivery datetime"],
    "actual_date": ["pod delivery date", "actual delivery date", "delivery date", "delivered date", "date delivered"],
    "actual_time": ["pod delivery time", "actual delivery time", "delivery time", "delivered time", "time delivered"],
    "actual_dt": ["actual delivery", "delivered at", "delivery datetime", "actual delivery datetime"],
    "net": ["net charge amount", "net charge", "net amount", "billed charge", "billed amount", "total charge",
            "charge amount", "amount"],
    "transport": ["transportation charge amount", "transportation charge", "freight charge", "base charge"],
    "status": ["shipment status", "status", "package status", "delivery status"],
    "void": ["void indicator", "voided", "void", "is void"],
    "address_type": ["address type", "recipient address type", "delivery address type", "residential indicator",
                     "residential/commercial", "commercial/residential"],
    "account": ["bill to account number", "account number", "payer account", "shipper number"],
}

DATE_FORMATS = ["%Y-%m-%d", "%m/%d/%Y", "%m/%d/%y", "%Y%m%d", "%d-%b-%Y", "%d-%b-%y", "%b %d, %Y", "%Y/%m/%d",
                "%m-%d-%Y"]


def parse_date(v: str | None) -> date | None:
    if v is None:
        return None
    v = str(v).strip()
    if not v:
        return None
    if "T" in v or (" " in v and ":" in v):
        v = re.split(r"[T ]", v, 1)[0]
    for f in DATE_FORMATS:
        try:
            return datetime.strptime(v, f).date()
        except ValueError:
            pass
    return None


def parse_time(v: str | None) -> time | None:
    if v is None:
        return None
    v = str(v).strip().upper().replace(".", "")
    if not v:
        return None
    m = re.fullmatch(r"(\d{1,2}):(\d{2})(?::\d{2})?\s*(AM|PM)?", v)
    if m:
        h, mi, ap = int(m.group(1)), int(m.group(2)), m.group(3)
    else:
        m2 = re.fullmatch(r"(\d{3,4})\s*(AM|PM)?", v)
        if m2:
            digits = m2.group(1).zfill(4)
            h, mi, ap = int(digits[:2]), int(digits[2:]), m2.group(2)
        else:
            m3 = re.fullmatch(r"(\d{1,2})\s*(AM|PM)", v)
            if not m3:
                return None
            h, mi, ap = int(m3.group(1)), 0, m3.group(2)
    if ap == "PM" and h < 12:
        h += 12
    if ap == "AM" and h == 12:
        h = 0
    if h > 23 or mi > 59:
        return None
    return time(h, mi)


def split_dt(v: str | None) -> tuple[date | None, time | None]:
    if not v:
        return None, None
    v = str(v).strip()
    parts = re.split(r"[T ]", v, 1)
    d = parse_date(parts[0])
    t = parse_time(parts[1]) if len(parts) > 1 else None
    return d, t


def parse_money(v: str | None) -> float | None:
    if v is None:
        return None
    s = str(v).strip()
    if not s:
        return None
    neg = (s.startswith("(") and s.endswith(")")) or s.startswith("-") or s.endswith("-")
    s = re.sub(r"[^0-9.]", "", s)
    if not s or s == ".":
        return None
    try:
        x = float(s)
    except ValueError:
        return None
    return -x if neg else x


def _hkey(h: str) -> str:
    return re.sub(r"\s+", " ", (h or "").replace("\ufeff", "").strip().lower().replace("_", " "))


def map_headers(headers: list[str]) -> dict[str, list[int]]:
    out: dict[str, list[int]] = {}
    keys = [_hkey(h) for h in headers]
    for field, names in ALIASES.items():
        for name in names:
            idx = [i for i, k in enumerate(keys) if k == name]
            if idx:
                out[field] = idx[:1]
                break
    out["pair_desc"] = [i for i, k in enumerate(keys)
                        if k in ("tracking id charge description", "air waybill charge label")]
    out["pair_amt"] = [i for i, k in enumerate(keys)
                       if k in ("tracking id charge amount", "air waybill charge amount")]
    out["charge_desc"] = [i for i, k in enumerate(keys) if k == "charge description"]
    out["charge_class"] = [i for i, k in enumerate(keys)
                           if k in ("charge classification code", "charge category code")]
    return out


class CsvError(ValueError):
    pass


def decode_csv(data: bytes) -> str:
    for enc in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    raise CsvError("Could not read this file as text. Please upload a CSV export.")


def read_rows(data: bytes) -> tuple[list[str], list[list[str]]]:
    text = decode_csv(data)
    if not text.strip():
        raise CsvError("The file is empty.")
    try:
        delim = csv.Sniffer().sniff(text[:8192], delimiters=",;\t|").delimiter
    except csv.Error:
        delim = ","
    rows = [r for r in csv.reader(io.StringIO(text), delimiter=delim) if any(c.strip() for c in r)]
    if len(rows) < 2:
        raise CsvError("The file needs a header row and at least one shipment row.")
    hdr_i = None
    for i, r in enumerate(rows[:5]):
        if "tracking" in map_headers(r):
            hdr_i = i
            break
    if hdr_i is None:
        raise CsvError("No tracking-number column found. Expected a column like 'Express or Ground Tracking ID' "
                       "(FedEx) or 'Tracking Number' (UPS). UPS 250-column billing files without a header row "
                       "are not supported yet; export with headers or add a header row.")
    body = rows[hdr_i + 1:]
    if len(body) > MAX_ROWS:
        raise CsvError(f"Too many rows ({len(body):,}). The free audit handles up to {MAX_ROWS:,} rows.")
    return rows[hdr_i], body


def detect_file_carrier(headers: list[str]) -> str:
    keys = " ".join(_hkey(h) for h in headers)
    if "express or ground tracking id" in keys or "tracking id charge" in keys or "pod delivery" in keys:
        return "FedEx"
    if "lead shipment number" in keys or "charge classification" in keys or "charge category" in keys:
        return "UPS"
    return ""


def _get(row: list[str], idxs: list[int] | None) -> str:
    if not idxs:
        return ""
    for i in idxs:
        if i < len(row) and row[i].strip():
            return row[i].strip()
    return ""


def _carrier_of(explicit: str, tracking: str, service: str, file_carrier: str) -> str:
    e = explicit.lower()
    if "ups" in e:
        return "UPS"
    if "fedex" in e or "fed ex" in e:
        return "FedEx"
    if tracking.upper().startswith("1Z"):
        return "UPS"
    s = _norm(service)
    if "next day air" in s or "2nd day air" in s or "3 day select" in s or "worldwide" in s:
        return "UPS"
    if "overnight" in s or "fedex" in s or "2day" in s or "home delivery" in s:
        return "FedEx"
    return file_carrier or "FedEx"


SURCHARGE_WORDS = ("surcharge", "fuel", "fee", "correction", "residential", "delivery area", "peak", "demand",
                   "handling", "signature", "saturday", "tax", "gst", "hst", "duty", "duties", "brokerage",
                   "discount", "credit", "adjustment")


def _is_base_desc(desc: str) -> bool:
    d = _norm(desc)
    return bool(d) and not any(w in d for w in SURCHARGE_WORDS)


def _new_shipment(tracking: str, carrier: str) -> dict:
    return {"tracking": tracking, "carrier": carrier, "service": "", "rows": [], "charges": [],
            "net": 0.0, "transport": None, "ship_date": None, "invoice_date": None, "invoice_number": "",
            "commit_date": None, "commit_time": None, "actual_date": None, "actual_time": None,
            "voided": False, "address_type": "", "account": "", "occurrences": [], "residential_charged": False}


def audit_csv(data: bytes, as_of: date | None = None, source: str = "upload") -> dict:
    as_of = as_of or date.today()
    headers, rows = read_rows(data)
    m = map_headers(headers)
    file_carrier = detect_file_carrier(headers)
    ups_long = bool(m["charge_class"]) or (bool(m["charge_desc"]) and "service" not in m and not m["pair_amt"])

    shipments: dict[str, dict] = {}
    order: list[str] = []
    skipped = 0

    for n, row in enumerate(rows, start=2):
        tracking = re.sub(r"\s+", "", _get(row, m.get("tracking")))
        if not tracking or not re.search(r"\d", tracking):
            skipped += 1
            continue
        charge_desc = _get(row, m.get("charge_desc"))
        service_raw = _get(row, m.get("service"))
        carrier = _carrier_of(_get(row, m.get("carrier")), tracking, service_raw or charge_desc, file_carrier)
        sh = shipments.get(tracking)
        if sh is None:
            sh = shipments[tracking] = _new_shipment(tracking, carrier)
            order.append(tracking)
        sh["rows"].append(n)
        inv = _get(row, m.get("invoice_number"))

        if ups_long:
            desc = charge_desc or service_raw
            cls = _get(row, m.get("charge_class")).upper()
            amount = parse_money(_get(row, m.get("net"))) or 0.0
            sh["net"] += amount
            is_frt = cls.startswith("FRT") or (not cls and _is_base_desc(desc))
            if is_frt:
                if not sh["service"] and desc:
                    sh["service"] = desc
                sh["transport"] = (sh["transport"] or 0.0) + amount
                sh["occurrences"].append({"row": n, "amount": amount, "invoice": inv})
            elif desc:
                sh["charges"].append({"desc": desc, "amount": amount, "row": n})
            if "void" in desc.lower():
                sh["voided"] = True
        else:
            net = parse_money(_get(row, m.get("net")))
            tr = parse_money(_get(row, m.get("transport")))
            pairs = []
            for di, ai in zip(m["pair_desc"], m["pair_amt"]):
                d = row[di].strip() if di < len(row) else ""
                a = parse_money(row[ai]) if ai < len(row) else None
                if d:
                    pairs.append({"desc": d, "amount": a or 0.0, "row": n})
            if not pairs and charge_desc and m.get("service"):
                pairs.append({"desc": charge_desc, "amount": 0.0, "row": n})
            if service_raw and not sh["service"]:
                sh["service"] = service_raw
            if net is None:
                net = (tr or 0.0) + sum(p["amount"] for p in pairs)
            sh["net"] += net
            if tr is not None:
                sh["transport"] = (sh["transport"] or 0.0) + tr
            sh["charges"].extend(pairs)
            sh["occurrences"].append({"row": n, "amount": net, "invoice": inv})

        sd = parse_date(_get(row, m.get("ship_date")))
        if sd and not sh["ship_date"]:
            sh["ship_date"] = sd
        idt = parse_date(_get(row, m.get("invoice_date")))
        if idt and not sh["invoice_date"]:
            sh["invoice_date"] = idt
        if inv and not sh["invoice_number"]:
            sh["invoice_number"] = inv
        cd = parse_date(_get(row, m.get("commit_date")))
        ct = parse_time(_get(row, m.get("commit_time")))
        if not cd and m.get("commit_dt"):
            cd2, ct2 = split_dt(_get(row, m.get("commit_dt")))
            cd, ct = cd2, ct or ct2
        if cd and not sh["commit_date"]:
            sh["commit_date"] = cd
        if ct and not sh["commit_time"]:
            sh["commit_time"] = ct
        ad = parse_date(_get(row, m.get("actual_date")))
        at = parse_time(_get(row, m.get("actual_time")))
        if not ad and m.get("actual_dt"):
            ad2, at2 = split_dt(_get(row, m.get("actual_dt")))
            ad, at = ad2, at or at2
        if ad and not sh["actual_date"]:
            sh["actual_date"] = ad
        if at and not sh["actual_time"]:
            sh["actual_time"] = at
        st = _get(row, m.get("status")).lower()
        vd = _get(row, m.get("void")).lower()
        if re.search(r"\bvoid|\bcancel", st) or vd in ("y", "yes", "true", "1", "void", "voided"):
            sh["voided"] = True
        atype = _get(row, m.get("address_type"))
        if atype and not sh["address_type"]:
            sh["address_type"] = atype
        acct = _get(row, m.get("account"))
        if acct and not sh["account"]:
            sh["account"] = acct

    if not shipments:
        raise CsvError("No shipment rows with tracking numbers were found.")

    detected_cols = {k: headers[v[0]] for k, v in m.items()
                     if v and k not in ("pair_desc", "pair_amt", "charge_desc", "charge_class")}
    has_commit = "commit_date" in m or "commit_dt" in m
    has_actual = "actual_date" in m or "actual_dt" in m
    warnings: list[str] = []
    if not (has_commit and has_actual):
        warnings.append("This file has no committed and/or actual delivery date columns, so late-delivery refunds "
                        "can't be checked. Duplicate-billing and fee checks still ran. Carrier invoice exports often "
                        "leave out delivery commitments: add 'Committed Delivery Date', 'Committed Delivery Time', "
                        "'Actual Delivery Date' and 'Actual Delivery Time' from tracking to check late deliveries.")
    elif "commit_time" not in m and "commit_dt" not in m:
        warnings.append("No committed delivery time column found: a shipment only counts as late if it was delivered "
                        "on a later day than committed.")

    items: list[dict] = []
    excluded: list[dict] = []
    review: list[dict] = []
    not_late = 0

    for trk in order:
        sh = shipments[trk]
        carrier = sh["carrier"]
        service = sh["service"]
        base = sh["transport"] if sh["transport"] not in (None, 0.0) else sh["net"]
        common = {"tracking": trk, "carrier": carrier, "service": service,
                  "invoice_number": sh["invoice_number"], "rows": sh["rows"]}

        occ = [o for o in sh["occurrences"] if o["amount"] > 0]
        if len(occ) > 1 and not sh["voided"]:
            extra = round(sum(o["amount"] for o in occ[1:]), 2)
            if extra > 0:
                invs = sorted({o["invoice"] for o in occ if o["invoice"]})
                plural = "s" if len(occ) > 2 else ""
                invtxt = f" (invoices {', '.join(invs)})" if len(invs) > 1 else ""
                items.append({**common, "category": "duplicate", "amount": extra, "deadline": None, "days_left": None,
                              "reason": f"Tracking number billed {len(occ)} times{invtxt}; the extra "
                                        f"charge{plural} total ${extra:,.2f}."})

        if sh["voided"] and sh["net"] > 0.005:
            items.append({**common, "category": "fee_error", "subtype": "voided_billed", "amount": round(sh["net"], 2),
                          "deadline": None, "days_left": None,
                          "reason": f"Shipment is marked voided/cancelled but ${sh['net']:,.2f} was billed."})

        for c in sh["charges"]:
            d = _norm(c["desc"])
            if "residential" in d and c["amount"] > 0:
                sh["residential_charged"] = True
                at_ = _norm(sh["address_type"])
                if at_.startswith("commercial") or at_ in ("business", "c", "com", "no", "n", "false"):
                    items.append({**common, "category": "fee_error", "subtype": "residential_on_commercial",
                                  "amount": round(c["amount"], 2), "deadline": None, "days_left": None,
                                  "reason": f"Residential surcharge of ${c['amount']:,.2f} billed, but the delivery "
                                            f"address is marked commercial."})
            if "address correction" in d and c["amount"] > 0:
                review.append({**common, "category": "review", "subtype": "address_correction",
                               "amount": round(c["amount"], 2),
                               "reason": f"Address correction fee of ${c['amount']:,.2f}. Dispute it if the address you "
                                         f"entered was correct; carrier-caused corrections can be refunded."})

        if sh["voided"] or not (sh["commit_date"] and sh["actual_date"]):
            continue
        kind, label = classify_service(carrier, service)
        commit_t = sh["commit_time"]
        notes: list[str] = []
        saver = carrier == "UPS" and "next day air saver" in _norm(service)
        if saver:
            commit_t = time(23, 59)
            notes.append("UPS Next Day Air Saver is guaranteed to 11:59 p.m.")
        commit_dt = datetime.combine(sh["commit_date"], commit_t or time(23, 59))
        actual_dt = datetime.combine(sh["actual_date"], sh["actual_time"] or time(23, 59))
        if commit_t is None:
            late_naive = sh["actual_date"] > sh["commit_date"]
        else:
            late_naive = actual_dt > commit_dt
        adjusted = commit_dt
        at_ = _norm(sh["address_type"])
        res_flag = None
        if at_:
            res_flag = at_.startswith("res") or at_ in ("y", "yes", "r", "true") or sh["residential_charged"]
        elif sh["residential_charged"]:
            res_flag = True
        if (carrier == "FedEx" and commit_t is not None
                and FEDEX_HOLIDAY_START <= sh["actual_date"] <= FEDEX_HOLIDAY_END
                and fedex_holiday_extension_applies(service, commit_t, res_flag)):
            adjusted = commit_dt + timedelta(minutes=HOLIDAY_EXTENSION_MIN)
            notes.append(f"FedEx holiday rule: the commitment moves 90 minutes later, to {adjusted:%H:%M} "
                         f"(deliveries Nov 21, 2026 to Jan 4, 2027).")
        late = late_naive if commit_t is None else actual_dt > adjusted
        timing = (f"Committed {commit_dt:%b %d}" + (f" {commit_dt:%H:%M}" if commit_t else "")
                  + (f" (holiday-adjusted {adjusted:%H:%M})" if adjusted != commit_dt else "")
                  + f", delivered {actual_dt:%b %d}"
                  + (f" {actual_dt:%H:%M}" if sh["actual_time"] else "") + ".")
        if not late_naive and not late:
            not_late += 1
            continue
        if late_naive and not late:
            excluded.append({**common, "category": "excluded", "subtype": "holiday_adjusted_on_time", "amount": 0.0,
                             "potential": round(max(base, 0.0), 2),
                             "reason": "Arrived after the printed commitment but before the holiday-extended "
                                       "commitment, so it counts as on time. " + timing + " " + " ".join(notes)})
            continue
        if kind == "suspended":
            excluded.append({**common, "category": "excluded", "subtype": "service_not_guaranteed", "amount": 0.0,
                             "potential": round(max(base, 0.0), 2),
                             "reason": f"Late, but not refundable: {label}. " + timing})
            continue
        if kind == "unknown":
            review.append({**common, "category": "review", "subtype": "unknown_service", "amount": 0.0,
                           "reason": "Late, but the service type wasn't recognised, so guarantee coverage is unknown. "
                                     + timing})
            continue
        if carrier == "FedEx" and in_suspension(sh["ship_date"]):
            excluded.append({**common, "category": "excluded", "subtype": "mbg_suspended", "amount": 0.0,
                             "potential": round(max(base, 0.0), 2),
                             "reason": "Late, but shipped while the FedEx Money-Back Guarantee was suspended. " + timing})
            continue
        if carrier == "FedEx":
            anchor = sh["invoice_date"] or sh["ship_date"]
            anchor_label = "invoice date" if sh["invoice_date"] else "ship date"
        else:
            anchor = sh["commit_date"]
            anchor_label = "scheduled delivery date"
        deadline = anchor + timedelta(days=CLAIM_WINDOW_DAYS) if anchor else None
        days_left = (deadline - as_of).days if deadline else None
        amt = round(max(base, 0.0), 2)
        rec = {**common, "amount": amt, "deadline": deadline.isoformat() if deadline else None, "days_left": days_left,
               "committed": commit_dt.isoformat(timespec="minutes"),
               "adjusted_commitment": adjusted.isoformat(timespec="minutes"),
               "delivered": actual_dt.isoformat(timespec="minutes"),
               "reason": (timing + (" " + " ".join(notes) if notes else "")).strip()}
        if deadline is not None and days_left is not None and days_left < 0:
            excluded.append({**rec, "category": "expired", "subtype": "window_closed", "amount": 0.0, "potential": amt,
                             "reason": rec["reason"] + f" The 15-day filing window from the {anchor_label} "
                                       f"({anchor:%b %d}) closed on {deadline:%b %d, %Y}."})
        else:
            if deadline:
                plural = "s" if days_left != 1 else ""
                rec["reason"] += (f" File by {deadline:%b %d, %Y} (15 days from the {anchor_label}, {anchor:%b %d}; "
                                  f"{days_left} day{plural} left).")
            items.append({**rec, "category": "late_guaranteed"})

    def total(cat: str) -> float:
        return round(sum(i["amount"] for i in items if i["category"] == cat), 2)

    cats = {
        "late_guaranteed": {"label": "Late guaranteed express",
                            "count": sum(i["category"] == "late_guaranteed" for i in items),
                            "amount": total("late_guaranteed")},
        "duplicate": {"label": "Duplicate billing", "count": sum(i["category"] == "duplicate" for i in items),
                      "amount": total("duplicate")},
        "fee_error": {"label": "Fee / surcharge errors", "count": sum(i["category"] == "fee_error" for i in items),
                      "amount": total("fee_error")},
        "expired_excluded": {"label": "Expired / excluded (not claimable)", "count": len(excluded),
                             "amount": round(sum(e.get("potential", 0.0) for e in excluded), 2)},
    }
    recoverable = round(sum(i["amount"] for i in items), 2)
    late_items = [i for i in items if i["category"] == "late_guaranteed" and i["days_left"] is not None]
    open_days = sorted(i["days_left"] for i in late_items)
    urgent = [i for i in late_items if i["days_left"] <= 3]
    carriers = sorted({shipments[t]["carrier"] for t in order})
    claims = {c: build_claim_text(c, [i for i in items if i["carrier"] == c], as_of) for c in carriers}
    claims = {c: t for c, t in claims.items() if t}
    return {
        "as_of": as_of.isoformat(),
        "source": source,
        "carriers": carriers,
        "shipments": len(order),
        "rows": len(rows),
        "skipped_rows": skipped,
        "not_late": not_late,
        "recoverable_total": recoverable,
        "categories": cats,
        "items": items,
        "excluded": excluded,
        "review": review,
        "review_total": round(sum(r["amount"] for r in review), 2),
        "urgency": {
            "soonest_days_left": open_days[0] if open_days else None,
            "soonest_deadline": min((i["deadline"] for i in late_items), default=None),
            "claims_due_within_3_days": len(urgent),
            "amount_due_within_3_days": round(sum(i["amount"] for i in urgent), 2),
        },
        "claim_text": claims,
        "claim_text_all": "\n\n".join(claims[c] for c in sorted(claims)),
        "detected_columns": detected_cols,
        "warnings": warnings,
        "rules": RULES_SUMMARY,
        "privacy": "Processed in memory only. Your CSV is never written to disk or stored.",
    }


RULES_SUMMARY = [
    "Guaranteed services: FedEx First/Priority/Standard Overnight, FedEx 2Day A.M. and the FedEx International "
    "Priority family; UPS Next Day Air Early, Next Day Air, Next Day Air Saver, 2nd Day Air A.M. and the UPS "
    "Worldwide Express family.",
    "Not covered (suspended until further notice): FedEx Ground, Home Delivery, FedEx 2Day and Express Saver; "
    "UPS Ground, UPS 2nd Day Air and 3 Day Select.",
    "FedEx holiday rule: A.M. commitments of 12:00 p.m. or earlier are extended by 90 minutes for deliveries "
    "Nov 21, 2026 to Jan 4, 2027 (Standard Overnight is not extended).",
    "UPS Next Day Air Saver is treated as guaranteed until 11:59 p.m.",
    "Filing window: FedEx 15 calendar days from the invoice date; UPS generally 15 days from the scheduled "
    "delivery date.",
    "Results are an estimate to help you file. Carriers decide each claim and may deny delays caused by weather, "
    "wrong addresses or other exclusions.",
]


def build_claim_text(carrier: str, items: list[dict], as_of: date) -> str:
    if not items:
        return ""
    portal = ("FedEx Billing Online > invoice > Dispute" if carrier == "FedEx"
              else "UPS Billing Center > invoice > Dispute / request a refund (Guaranteed Service Refund)")
    lines = [f"{carrier} billing dispute / refund request (prepared {as_of:%b %d, %Y})",
             f"Submit at: {portal}",
             "Account number: [your account number]", ""]
    late = [i for i in items if i["category"] == "late_guaranteed"]
    dups = [i for i in items if i["category"] == "duplicate"]
    fees = [i for i in items if i["category"] == "fee_error"]
    n = 1
    if late:
        prog = "Money-Back Guarantee" if carrier == "FedEx" else "Service Guarantee (GSR)"
        lines.append(f"{n}) Late delivery refund requests under the {prog} ({len(late)}):")
        for i in late:
            inv = f", invoice {i['invoice_number']}" if i.get("invoice_number") else ""
            lines.append(f"  - Tracking {i['tracking']} ({i['service']}{inv}): committed "
                         f"{i['adjusted_commitment'].replace('T', ' ')}, delivered "
                         f"{i['delivered'].replace('T', ' ')}. Please credit the transportation charges "
                         f"(${i['amount']:,.2f}).")
        lines.append("")
        n += 1
    if dups:
        lines.append(f"{n}) Duplicate billing ({len(dups)}):")
        for i in dups:
            lines.append(f"  - Tracking {i['tracking']}: billed more than once. Please credit ${i['amount']:,.2f}.")
        lines.append("")
        n += 1
    if fees:
        lines.append(f"{n}) Fee / surcharge corrections ({len(fees)}):")
        for i in fees:
            lines.append(f"  - Tracking {i['tracking']}: {i['reason']} Please credit ${i['amount']:,.2f}.")
        lines.append("")
    tot = round(sum(i["amount"] for i in items), 2)
    lines.append(f"Total requested credit: ${tot:,.2f}")
    lines.append("Thank you.")
    return "\n".join(lines)

