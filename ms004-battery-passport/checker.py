"""Validation, scoring, GS1 Digital Link and JSON-LD generation for the Annex XIII checker."""
from __future__ import annotations

import datetime as _dt
import io
import json
import re
from urllib.parse import quote

import segno

from annex13 import AUTH, CATEGORIES, FIELDS, LEGIT, PUBLIC, TIER_LABELS

DEADLINE = _dt.date(2027, 2, 18)
STATUSES = {"original", "repurposed", "re-used", "reused", "remanufactured", "waste"}
CF_CLASSES = list("ABCDEFG")

CATEGORY_ALIASES = {
    "ev": "EV", "electric vehicle": "EV", "electric vehicle battery": "EV", "electric_vehicle": "EV",
    "lmt": "LMT", "light means of transport": "LMT", "light means of transport battery": "LMT",
    "e-bike": "LMT", "ebike": "LMT", "e-scooter": "LMT",
    "ind": "IND", "industrial": "IND", "industrial >2 kwh": "IND", "industrial >2kwh": "IND",
    "industrial battery >2 kwh": "IND", "industrial_gt_2kwh": "IND", "industrial > 2 kwh": "IND",
    "industrial >2 kwh": "IND",
}


def gtin_check_ok(g: str) -> bool:
    if not re.fullmatch(r"\d{8}|\d{12}|\d{13}|\d{14}", g):
        return False
    digits = [int(c) for c in g]
    body, check = digits[:-1], digits[-1]
    total = 0
    for i, d in enumerate(reversed(body)):
        total += d * (3 if i % 2 == 0 else 1)
    return (10 - total % 10) % 10 == check


def gtin14(g: str) -> str:
    return g.zfill(14)


def _is_empty(v) -> bool:
    if v is None:
        return True
    if isinstance(v, str) and not v.strip():
        return True
    if isinstance(v, (list, dict)) and len(v) == 0:
        return True
    return False


def _num(v):
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    if isinstance(v, str):
        s = v.strip().replace(",", ".").replace("%", "")
        m = re.match(r"^[-+]?\d*\.?\d+", s)
        if m:
            try:
                return float(m.group(0))
            except ValueError:
                return None
    return None


def normalize_category(v):
    if _is_empty(v):
        return None
    s = str(v).strip().lower().replace("–", "-")
    if s in CATEGORY_ALIASES:
        return CATEGORY_ALIASES[s]
    if s.upper() in CATEGORIES:
        return s.upper()
    return None


def validate_field(f: dict, v):
    """Return (status, normalized, message). status in ok / missing / invalid."""
    kind = f["kind"]
    if _is_empty(v):
        return "missing", None, "Not provided"
    if kind == "category":
        c = normalize_category(v)
        return ("ok", c, "") if c else ("invalid", None, "Must be EV, LMT or Industrial >2 kWh")
    if kind == "text":
        s = v if isinstance(v, str) else json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else str(v)
        return ("ok", s.strip(), "") if len(s.strip()) >= 2 else ("invalid", None, "Too short to be meaningful")
    if kind == "list":
        if isinstance(v, list):
            items = [str(x).strip() for x in v if str(x).strip()]
        else:
            items = [x.strip() for x in re.split(r"[;,]", str(v)) if x.strip()]
        return ("ok", items, "") if items else ("missing", None, "Not provided")
    if kind == "gtin":
        g = re.sub(r"\s", "", str(v))
        if not re.fullmatch(r"\d+", g):
            return "invalid", None, "GTIN must contain digits only"
        if len(g) not in (8, 12, 13, 14):
            return "invalid", None, "GTIN must be 8, 12, 13 or 14 digits"
        if not gtin_check_ok(g):
            return "invalid", None, "GTIN check digit is invalid"
        return "ok", g, ""
    if kind == "serial":
        s = str(v).strip()
        if len(s) > 20:
            return "invalid", None, "GS1 serial (AI 21) allows at most 20 characters"
        if not re.fullmatch(r"[A-Za-z0-9!\"%&'()*+,\-./:;<=>?_]+", s):
            return "invalid", None, "Serial contains characters not allowed in GS1 AI 21"
        return "ok", s, ""
    if kind == "month":
        s = str(v).strip()
        m = re.fullmatch(r"(\d{4})[-/.](\d{1,2})(?:[-/.]\d{1,2})?", s) or None
        if m:
            y, mo = int(m.group(1)), int(m.group(2))
        else:
            m2 = re.fullmatch(r"(\d{1,2})[-/.](\d{4})", s)
            if not m2:
                return "invalid", None, "Use month and year, e.g. 2026-11"
            mo, y = int(m2.group(1)), int(m2.group(2))
        if not (1 <= mo <= 12 and 1990 <= y <= 2100):
            return "invalid", None, "Invalid month or year"
        return "ok", f"{y:04d}-{mo:02d}", ""
    if kind in ("number", "percent"):
        n = _num(v)
        if n is None:
            return "invalid", None, "Must be a number"
        if kind == "percent" and not (0 <= n <= 100):
            return "invalid", None, "Percentage must be between 0 and 100"
        if kind == "number" and "min" in f and n < f["min"]:
            return "invalid", None, f"Must be >= {f['min']}"
        if n == 0 and kind == "number" and f["key"] in ("rated_capacity_ah", "voltage_nominal_v", "weight_kg"):
            return "invalid", None, "Must be greater than 0"
        return "ok", n, ""
    if kind == "url":
        s = str(v).strip()
        if re.fullmatch(r"https?://[^\s/$.?#].[^\s]*", s, re.I):
            return "ok", s, ""
        return "invalid", None, "Must be a full http(s) URL"
    if kind == "bool":
        if isinstance(v, bool):
            return "ok", v, ""
        s = str(v).strip().lower()
        if s in ("yes", "true", "1", "y", "present", "marked"):
            return "ok", True, ""
        if s in ("no", "false", "0", "n", "absent", "not marked"):
            return "invalid", False, "Separate collection symbol is required on the battery from 18 Aug 2025 (Art. 13(4))"
        return "invalid", None, "Answer yes or no"
    if kind == "cfclass":
        s = str(v).strip().upper().replace("CLASS", "").strip()
        if s in CF_CLASSES:
            return "ok", s, ""
        return "invalid", None, "Performance class must be a letter such as A-E"
    if kind == "status":
        s = str(v).strip().lower()
        if s in STATUSES:
            return "ok", "re-used" if s == "reused" else s, ""
        return "invalid", None, "Must be original, repurposed, re-used, remanufactured or waste"
    return "ok", v, ""


def applicable(f: dict, category: str | None) -> bool:
    ap = f.get("applies", "all")
    if ap == "all" or category is None:
        return True
    return category in ap


def check(data: dict) -> dict:
    if not isinstance(data, dict):
        raise ValueError("Payload must be a JSON object")
    # Accept a nested {"battery": {...}} wrapper
    if "battery" in data and isinstance(data["battery"], dict) and not any(k in data for k in ("gtin", "battery_category")):
        data = data["battery"]
    category = normalize_category(data.get("battery_category"))
    results = []
    normalized = {}
    tier_stats = {t: {"applicable": 0, "ok": 0, "weight_total": 0.0, "weight_ok": 0.0} for t in (PUBLIC, LEGIT, AUTH)}
    for f in FIELDS:
        if not applicable(f, category):
            continue
        status, norm, msg = validate_field(f, data.get(f["key"]))
        if status == "ok":
            normalized[f["key"]] = norm
        st = tier_stats[f["tier"]]
        st["applicable"] += 1
        st["weight_total"] += f["weight"]
        if status == "ok":
            st["ok"] += 1
            st["weight_ok"] += f["weight"]
        results.append({
            "key": f["key"], "label": f["label"], "tier": f["tier"], "tier_label": TIER_LABELS[f["tier"]],
            "ref": f["ref"], "status": status, "message": msg, "weight": f["weight"],
        })

    # Cross-field checks
    cross = []
    vmin, vnom, vmax = (normalized.get(k) for k in ("voltage_min_v", "voltage_nominal_v", "voltage_max_v"))
    if vmin is not None and vnom is not None and vmin > vnom:
        cross.append("Minimum voltage is higher than nominal voltage")
    if vmax is not None and vnom is not None and vmax < vnom:
        cross.append("Maximum voltage is lower than nominal voltage")
    if category == "IND":
        cap = normalized.get("rated_capacity_ah")
        if cap is not None and vnom is not None and cap * vnom / 1000.0 <= 2.0:
            cross.append("Rated energy (Ah x nominal V) is <= 2 kWh; industrial batteries need a passport only above 2 kWh (Art. 77(1))")

    total_w = sum(s["weight_total"] for s in tier_stats.values())
    ok_w = sum(s["weight_ok"] for s in tier_stats.values())
    score = round(100.0 * ok_w / total_w) if total_w else 0
    tiers = {}
    for t, s in tier_stats.items():
        tiers[t] = {
            "label": TIER_LABELS[t],
            "fields_applicable": s["applicable"],
            "fields_ok": s["ok"],
            "score": round(100.0 * s["weight_ok"] / s["weight_total"]) if s["weight_total"] else 100,
            "missing": [r for r in results if r["tier"] == t and r["status"] != "ok"],
        }
    public_missing = [r for r in results if r["tier"] == PUBLIC and r["status"] != "ok"]
    id_ok = "gtin" in normalized and "serial_number" in normalized
    days_left = (DEADLINE - _dt.date.today()).days
    return {
        "score": score,
        "category": category,
        "category_label": CATEGORIES.get(category) if category else None,
        "deadline": DEADLINE.isoformat(),
        "days_to_deadline": days_left,
        "fields_checked": len(results),
        "fields_ok": sum(1 for r in results if r["status"] == "ok"),
        "tiers": tiers,
        "checklist": [r for r in results if r["status"] != "ok"],
        "results": results,
        "cross_field_warnings": cross,
        "public_complete": not public_missing,
        "identifier_ready": id_ok,
        "ready_for_feb_2027": score == 100 and not cross,
        "unknown_keys": sorted(k for k in data.keys() if k not in {f["key"] for f in FIELDS}),
        "_normalized": normalized,
    }


def digital_link(base_url: str, gtin: str, serial: str) -> str:
    return f"{base_url.rstrip('/')}/01/{gtin14(gtin)}/21/{quote(serial, safe='')}"


def gs1_canonical(gtin: str, serial: str) -> str:
    return f"https://id.gs1.org/01/{gtin14(gtin)}/21/{quote(serial, safe='')}"


def qr_svg(url: str) -> str:
    q = segno.make(url, error="m", micro=False)
    buf = io.BytesIO()
    q.save(buf, kind="svg", scale=8, border=4, xmldecl=False, svgns=True, omitsize=False)
    return buf.getvalue().decode("utf-8")


def qr_png(url: str, scale: int = 10) -> bytes:
    q = segno.make(url, error="m", micro=False)
    buf = io.BytesIO()
    q.save(buf, kind="png", scale=scale, border=4)
    return buf.getvalue()


def _pv(value, unit=None):
    d = {"@type": "schema:PropertyValue", "value": value}
    if unit:
        d["unitText"] = unit
    return d


def build_jsonld(result: dict, passport_url: str | None, canonical: str | None) -> dict:
    n = result["_normalized"]
    cat = result.get("category")

    def g(k):
        return n.get(k)

    public = {
        "batteryCategory": CATEGORIES.get(cat) if cat else None,
        "manufacturer": {
            "@type": "schema:Organization",
            "name": g("manufacturer_name"),
            "identifier": g("manufacturer_identifier"),
            "address": g("manufacturer_postal_address"),
            "contactPoint": g("eu_operator_contact"),
        },
        "modelIdentifier": g("model_identifier"),
        "manufacturingPlace": g("manufacturing_place"),
        "manufacturingDate": g("manufacturing_date"),
        "weight": _pv(g("weight_kg"), "kg"),
        "chemistry": g("chemistry"),
        "hazardousSubstances": g("hazardous_substances"),
        "criticalRawMaterials": g("critical_raw_materials"),
        "usableExtinguishingAgent": g("extinguishing_agent"),
        "carbonFootprint": {
            "totalKgCO2ePerKWh": g("carbon_footprint_total"),
            "performanceClass": g("carbon_footprint_performance_class"),
            "studyUrl": g("carbon_footprint_study_url"),
        },
        "dueDiligenceReportUrl": g("due_diligence_report_url"),
        "recycledContent": {
            "cobaltPercent": g("recycled_content_cobalt_pct"),
            "lithiumPercent": g("recycled_content_lithium_pct"),
            "nickelPercent": g("recycled_content_nickel_pct"),
            "leadPercent": g("recycled_content_lead_pct"),
        },
        "renewableContentSharePercent": g("renewable_content_share_pct"),
        "ratedCapacity": _pv(g("rated_capacity_ah"), "Ah"),
        "voltage": {"minimumV": g("voltage_min_v"), "nominalV": g("voltage_nominal_v"), "maximumV": g("voltage_max_v")},
        "originalPowerCapability": _pv(g("original_power_w"), "W"),
        "expectedLifetime": {"cycles": g("expected_lifetime_cycles"), "referenceTest": g("lifetime_reference_test")},
        "temperatureRangeNotInUse": g("temperature_range_not_in_use"),
        "commercialWarrantyCalendarLife": g("commercial_warranty_period"),
        "roundTripEfficiency": {"initialPercent": g("round_trip_efficiency_initial_pct"),
                                "at50PercentCycleLifePercent": g("round_trip_efficiency_50pct_cycle_life_pct")},
        "internalResistance": g("internal_resistance"),
        "cycleLifeTestCRate": g("c_rate_cycle_life_test"),
        "separateCollectionSymbolMarked": g("separate_collection_symbol"),
        "euDeclarationOfConformity": g("eu_declaration_of_conformity"),
        "wasteBatteryInformation": g("waste_battery_information"),
    }
    if cat == "EV" or "capacity_threshold_exhaustion_pct" in n:
        public["capacityThresholdForExhaustionPercent"] = g("capacity_threshold_exhaustion_pct")

    doc = {
        "@context": {
            "schema": "https://schema.org/",
            "bp": "https://example.org/vocab/eu-battery-passport#",
            "gs1": "https://gs1.org/voc/",
        },
        "@type": ["bp:BatteryPassport", "schema:Product"],
        "@id": passport_url or "urn:battery-passport:unidentified",
        "bp:regulation": "Regulation (EU) 2023/1542",
        "bp:legalBasis": "Article 77 and Annex XIII",
        "bp:mandatoryFrom": DEADLINE.isoformat(),
        "bp:generatedAt": _dt.datetime.now(_dt.timezone.utc).replace(microsecond=0).isoformat(),
        "bp:disclaimer": ("Draft readiness export produced by a free checker. Not an official EU registry record, "
                          "not a conformity assessment and not legal advice. The 'bp' vocabulary is a descriptive "
                          "mapping of Annex XIII and is not an official EU data model."),
        "bp:readinessScore": result["score"],
        "schema:productID": (f"01{gtin14(g('gtin'))}" if g("gtin") else None),
        "schema:serialNumber": g("serial_number"),
        "gs1:digitalLink": canonical,
        "bp:uniqueIdentifier": passport_url,
        "bp:publicInformation": public,
        "bp:legitimateInterestInformation": {
            "bp:accessNote": "Annex XIII points 2 and 4: only for persons with a legitimate interest and the Commission. Not served publicly by this tool.",
            "detailedComposition": g("detailed_composition"),
            "sparePartsAndSources": g("spare_parts_sources"),
            "dismantlingInformation": g("dismantling_information"),
            "safetyMeasures": g("safety_measures"),
            "individualBatteryStatus": g("battery_status"),
            "stateOfHealth": g("state_of_health"),
        },
        "bp:authorityInformation": {
            "bp:accessNote": "Annex XIII point 3: only for notified bodies, market surveillance authorities and the Commission.",
            "complianceTestReports": g("compliance_test_reports"),
        },
        "bp:missingFields": [{"field": c["key"], "tier": c["tier"], "ref": c["ref"], "status": c["status"]}
                             for c in result["checklist"]],
    }
    return doc
