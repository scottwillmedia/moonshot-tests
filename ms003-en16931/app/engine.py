"""MS-003 core engine: parse Stripe / Shopify / UBL input, validate against official
EN 16931 + XRechnung 3.0.2 rules, reconcile 1-cent VAT rounding, emit XRechnung 3.0.2 UBL 2.1."""
from __future__ import annotations

import json
import re
import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

from lxml import etree

BASE = Path(__file__).resolve().parent.parent
SCHEMA_DIR = BASE / "schemas"
XR_CUSTOMIZATION = "urn:cen.eu:en16931:2017#compliant#urn:xeinkauf.de:kosit:xrechnung_3.0"
PEPPOL_PROFILE = "urn:fdc:peppol.eu:2017:poacc:billing:01:1.0"

NS = {
    "ubl": "urn:oasis:names:specification:ubl:schema:xsd:Invoice-2",
    "cac": "urn:oasis:names:specification:ubl:schema:xsd:CommonAggregateComponents-2",
    "cbc": "urn:oasis:names:specification:ubl:schema:xsd:CommonBasicComponents-2",
}
CBC = "{%s}" % NS["cbc"]
CAC = "{%s}" % NS["cac"]
UBL = "{%s}" % NS["ubl"]

TWO = Decimal("0.01")
MAX_INPUT = 2_000_000


class InputError(ValueError):
    pass


def D(x) -> Decimal:
    if x is None or x == "":
        return Decimal("0")
    return Decimal(str(x))


def q2(x: Decimal) -> Decimal:
    return x.quantize(TWO, rounding=ROUND_HALF_UP)


def fmt(x: Decimal | None) -> str:
    return "" if x is None else f"{q2(x):.2f}"


# --------------------------------------------------------------------------- model
@dataclass
class Line:
    id: str
    name: str
    qty: Decimal
    unit: str
    net: Decimal            # BT-131
    unit_price: Decimal     # BT-146
    rate: Decimal
    category: str = "S"
    description: str = ""


@dataclass
class AllowanceCharge:
    is_charge: bool
    amount: Decimal
    reason: str
    rate: Decimal
    category: str = "S"


@dataclass
class Party:
    name: str = ""
    street: str = ""
    city: str = ""
    postcode: str = ""
    country: str = ""
    vat_id: str = ""
    tax_number: str = ""
    email: str = ""
    contact_name: str = ""
    phone: str = ""
    endpoint: str = ""
    endpoint_scheme: str = "EM"


@dataclass
class Invoice:
    source: str
    number: str = ""
    issue_date: str = ""
    due_date: str = ""
    type_code: str = "380"
    currency: str = "EUR"
    buyer_reference: str = ""
    seller: Party = field(default_factory=Party)
    buyer: Party = field(default_factory=Party)
    payment_means_code: str = ""
    iban: str = ""
    bic: str = ""
    account_name: str = ""
    payment_terms: str = ""
    lines: list[Line] = field(default_factory=list)
    doc_ac: list[AllowanceCharge] = field(default_factory=list)
    # declared totals as found in the source (None = not declared)
    declared_tax_total: Decimal | None = None
    declared_tax_exclusive: Decimal | None = None
    declared_tax_inclusive: Decimal | None = None
    declared_payable: Decimal | None = None
    declared_category_tax: dict = field(default_factory=dict)  # (cat, rate) -> tax
    paid: Decimal = Decimal("0")
    notes: list[str] = field(default_factory=list)
    missing_source_fields: list[str] = field(default_factory=list)


# --------------------------------------------------------------------------- detection
def detect_format(text: str) -> str:
    t = text.lstrip("\ufeff \t\r\n")
    if not t:
        raise InputError("Empty input. Paste Stripe Invoice JSON, Shopify Order JSON, or UBL XML.")
    if t.startswith("<"):
        return "ubl"
    if t[0] in "{[":
        try:
            obj = json.loads(t)
        except json.JSONDecodeError as e:
            raise InputError(f"Input looks like JSON but does not parse: {e.msg} (line {e.lineno}).")
        return detect_json(obj)[0]
    raise InputError("Unrecognised input. Paste Stripe Invoice JSON, Shopify Order JSON, or EN 16931 / XRechnung UBL XML.")


def _unwrap(obj):
    # Stripe event envelope / list wrapper
    if isinstance(obj, dict) and obj.get("object") == "event" and isinstance(obj.get("data"), dict):
        obj = obj["data"].get("object", obj)
    if isinstance(obj, dict) and "data" in obj and isinstance(obj["data"], dict) and obj["data"].get("object") == "invoice":
        obj = obj["data"]["object"]
    return obj


def detect_json(obj) -> tuple[str, dict, dict]:
    """Return (format, payload, wrapper_extras)."""
    extras = {}
    if isinstance(obj, dict):
        for k in ("seller", "payment", "buyer_reference", "xrechnung"):
            if k in obj and isinstance(obj.get("invoice") or obj.get("order"), dict):
                extras[k] = obj[k]
        if isinstance(obj.get("invoice"), dict):
            obj = obj["invoice"]
        elif isinstance(obj.get("order"), dict):
            obj = obj["order"]
    obj = _unwrap(obj)
    if isinstance(obj, dict) and isinstance(obj.get("order"), dict) and "line_items" in obj["order"]:
        obj = obj["order"]
    if not isinstance(obj, dict):
        raise InputError("JSON root must be an object.")
    if obj.get("object") == "invoice" or ("lines" in obj and ("number" in obj or "customer_address" in obj or "subtotal" in obj)):
        return "stripe", obj, extras
    if "line_items" in obj or "admin_graphql_api_id" in obj and "order_number" in obj:
        return "shopify", obj, extras
    raise InputError("Could not tell whether this JSON is a Stripe Invoice or a Shopify Order (looked for 'object: invoice' / 'lines' or 'line_items').")


# --------------------------------------------------------------------------- helpers
def _ts_to_date(ts) -> str:
    try:
        return datetime.fromtimestamp(int(ts), tz=timezone.utc).strftime("%Y-%m-%d")
    except Exception:
        return ""


def _iso_date(s) -> str:
    if not s:
        return ""
    s = str(s)
    m = re.match(r"(\d{4}-\d{2}-\d{2})", s)
    return m.group(1) if m else ""


def _cents(v) -> Decimal:
    return (D(v) / Decimal(100))


def _meta(d: dict | None, *keys) -> str:
    if not isinstance(d, dict):
        return ""
    low = {str(k).lower(): v for k, v in d.items()}
    for k in keys:
        v = low.get(k.lower())
        if v not in (None, ""):
            return str(v)
    return ""


# --------------------------------------------------------------------------- Stripe
def parse_stripe(inv: dict, extras: dict | None = None) -> Invoice:
    extras = extras or {}
    md = inv.get("metadata") if isinstance(inv.get("metadata"), dict) else {}
    out = Invoice(source="stripe")
    out.number = str(inv.get("number") or "")
    st = inv.get("status_transitions") or {}
    out.issue_date = _ts_to_date(inv.get("effective_at") or st.get("finalized_at") or inv.get("created"))
    out.due_date = _ts_to_date(inv.get("due_date")) if inv.get("due_date") else ""
    out.currency = str(inv.get("currency") or "eur").upper()
    out.buyer_reference = (str(extras.get("buyer_reference") or "") or _meta(md, "buyer_reference", "leitweg_id", "leitweg-id", "xrechnung_buyer_reference")
                           or str(inv.get("buyer_reference") or ""))
    if not out.buyer_reference:
        for cf in inv.get("custom_fields") or []:
            if isinstance(cf, dict) and re.search(r"leitweg|buyer.?ref|käuferreferenz", str(cf.get("name", "")), re.I):
                out.buyer_reference = str(cf.get("value") or "")
                break

    # seller: from wrapper "seller", invoice metadata, or account_* fields
    s = extras.get("seller") if isinstance(extras.get("seller"), dict) else {}
    s = {**{k[7:]: v for k, v in md.items() if str(k).startswith("seller_")}, **s}
    addr = s.get("address") if isinstance(s.get("address"), dict) else {}
    seller = Party(
        name=str(s.get("name") or inv.get("account_name") or ""),
        street=str(s.get("street") or addr.get("line1") or ""),
        city=str(s.get("city") or addr.get("city") or ""),
        postcode=str(s.get("postcode") or s.get("postal_code") or addr.get("postal_code") or ""),
        country=str(s.get("country") or addr.get("country") or inv.get("account_country") or "").upper(),
        vat_id=str(s.get("vat_id") or "").replace(" ", ""),
        tax_number=str(s.get("tax_number") or ""),
        email=str(s.get("email") or s.get("contact_email") or ""),
        contact_name=str(s.get("contact_name") or s.get("contact") or ""),
        phone=str(s.get("phone") or s.get("contact_phone") or ""),
    )
    seller.endpoint = str(s.get("endpoint") or seller.email)
    out.seller = seller
    if not s:
        out.notes.append("Stripe Invoice objects do not carry the seller's address, contact (BG-6) or bank details; supply them in a \"seller\" object (see samples) or in invoice metadata keys seller_*.")

    # buyer
    ba = inv.get("customer_address") or {}
    vat = ""
    for t in inv.get("customer_tax_ids") or []:
        if isinstance(t, dict) and t.get("value"):
            vat = str(t["value"]).replace(" ", "")
            break
    buyer = Party(
        name=str(inv.get("customer_name") or (ba.get("name") if isinstance(ba, dict) else "") or ""),
        street=str(ba.get("line1") or "") if isinstance(ba, dict) else "",
        city=str(ba.get("city") or "") if isinstance(ba, dict) else "",
        postcode=str(ba.get("postal_code") or "") if isinstance(ba, dict) else "",
        country=str(ba.get("country") or "").upper() if isinstance(ba, dict) else "",
        vat_id=vat,
        email=str(inv.get("customer_email") or ""),
    )
    buyer.endpoint = buyer.email
    out.buyer = buyer

    # payment
    p = extras.get("payment") if isinstance(extras.get("payment"), dict) else {}
    out.iban = str(p.get("iban") or s.get("iban") or _meta(md, "iban", "seller_iban")).replace(" ", "")
    out.bic = str(p.get("bic") or s.get("bic") or "")
    out.account_name = str(p.get("account_name") or seller.name)
    out.payment_means_code = "58" if out.iban else ""
    out.payment_terms = str(p.get("terms") or inv.get("footer") or _meta(md, "payment_terms") or "")
    if not out.payment_terms and out.due_date:
        out.payment_terms = f"Zahlbar bis {out.due_date} ohne Abzug."

    # tax rate lookup
    rates: dict[str, Decimal] = {}
    for tr in inv.get("default_tax_rates") or []:
        if isinstance(tr, dict) and tr.get("id"):
            rates[tr["id"]] = D(tr.get("percentage"))
    inclusive_any = False

    lines_obj = inv.get("lines") or {}
    data = lines_obj.get("data") if isinstance(lines_obj, dict) else lines_obj
    for i, ln in enumerate(data or [], start=1):
        if not isinstance(ln, dict):
            continue
        qty = D(ln.get("quantity") or 1)
        taxes = ln.get("taxes") or []
        tax_amounts = ln.get("tax_amounts") or []
        rate = None
        inclusive = False
        line_tax = Decimal("0")
        for t in taxes:
            if isinstance(t, dict):
                line_tax += _cents(t.get("amount"))
                inclusive = inclusive or t.get("tax_behavior") == "inclusive"
                trd = t.get("tax_rate_details") or {}
                if isinstance(trd.get("tax_rate"), dict) and trd["tax_rate"].get("percentage") is not None:
                    rate = D(trd["tax_rate"]["percentage"])
                elif isinstance(trd.get("tax_rate"), str) and trd["tax_rate"] in rates:
                    rate = rates[trd["tax_rate"]]
        if rate is None:
            for t in tax_amounts:
                if isinstance(t, dict):
                    if not taxes:
                        line_tax += _cents(t.get("amount"))
                    inclusive = inclusive or bool(t.get("inclusive"))
                    tr = t.get("tax_rate")
                    if isinstance(tr, dict) and tr.get("percentage") is not None:
                        rate = D(tr["percentage"])
                    elif isinstance(tr, str) and tr in rates:
                        rate = rates[tr]
        if rate is None and len(rates) == 1:
            rate = next(iter(rates.values()))
        if ln.get("amount_excluding_tax") is not None:
            net = _cents(ln.get("amount_excluding_tax"))
        elif inclusive:
            net = _cents(ln.get("amount")) - line_tax
        else:
            net = _cents(ln.get("amount"))
        # subtract line discounts that Stripe reports separately (amount is before discounts)
        for da in ln.get("discount_amounts") or []:
            if isinstance(da, dict) and ln.get("amount_excluding_tax") is None:
                net -= _cents(da.get("amount"))
        inclusive_any = inclusive_any or inclusive
        if rate is None:
            rate = q2(line_tax / net * 100) if net else Decimal("0")
            out.notes.append(f"Line {i}: VAT rate not present in JSON; inferred {rate}% from tax/net.")
        cat = "S" if rate > 0 else ("AE" if buyer.vat_id and buyer.country and buyer.country != seller.country else "Z")
        unit_price = (net / qty) if qty else net
        out.lines.append(Line(id=str(i), name=str(ln.get("description") or f"Line {i}"), qty=qty, unit="C62",
                              net=q2(net), unit_price=unit_price, rate=rate, category=cat))
    if inclusive_any:
        out.notes.append("Tax-inclusive Stripe prices detected: line nets were derived as gross minus line VAT.")

    # document-level discounts -> allowances
    for da in inv.get("total_discount_amounts") or []:
        pass  # line-level discount_amounts already netted above

    if inv.get("tax") is not None:
        out.declared_tax_total = _cents(inv.get("tax"))
    elif isinstance(inv.get("total_taxes"), list):
        out.declared_tax_total = sum((_cents(t.get("amount")) for t in inv["total_taxes"] if isinstance(t, dict)), Decimal("0"))
    if inv.get("total_excluding_tax") is not None:
        out.declared_tax_exclusive = _cents(inv.get("total_excluding_tax"))
    if inv.get("total") is not None:
        out.declared_tax_inclusive = _cents(inv.get("total"))
    if inv.get("amount_due") is not None:
        out.declared_payable = _cents(inv.get("amount_due"))
    if inv.get("amount_paid"):
        out.paid = _cents(inv.get("amount_paid"))
        if out.declared_payable is not None and inv.get("amount_due") is not None:
            # amount_due excludes already-paid amount
            out.declared_tax_inclusive = out.declared_tax_inclusive
    return out


# --------------------------------------------------------------------------- Shopify
def _shop_money(obj: dict, key: str) -> Decimal | None:
    ss = obj.get(f"{key}_set")
    if isinstance(ss, dict) and isinstance(ss.get("shop_money"), dict) and ss["shop_money"].get("amount") is not None:
        return D(ss["shop_money"]["amount"])
    if obj.get(key) is not None:
        return D(obj.get(key))
    return None


def _note_attr(order: dict, *names) -> str:
    for na in order.get("note_attributes") or []:
        if isinstance(na, dict) and str(na.get("name", "")).strip().lower() in [n.lower() for n in names]:
            return str(na.get("value") or "")
    return ""


def parse_shopify(order: dict, extras: dict | None = None) -> Invoice:
    extras = extras or {}
    out = Invoice(source="shopify")
    out.number = str(order.get("name") or order.get("order_number") or order.get("id") or "")
    out.issue_date = _iso_date(order.get("processed_at") or order.get("created_at"))
    out.currency = str(order.get("currency") or order.get("presentment_currency") or "EUR").upper()
    out.buyer_reference = (str(extras.get("buyer_reference") or "") or _note_attr(order, "buyer_reference", "Leitweg-ID", "leitweg_id", "Buyer reference", "Käuferreferenz")
                           or str(order.get("po_number") or ""))
    md_seller = extras.get("seller") if isinstance(extras.get("seller"), dict) else order.get("seller") if isinstance(order.get("seller"), dict) else {}
    s = md_seller
    addr = s.get("address") if isinstance(s.get("address"), dict) else {}
    seller = Party(
        name=str(s.get("name") or ""), street=str(s.get("street") or addr.get("line1") or ""),
        city=str(s.get("city") or addr.get("city") or ""),
        postcode=str(s.get("postcode") or s.get("postal_code") or addr.get("postal_code") or ""),
        country=str(s.get("country") or addr.get("country") or "").upper(),
        vat_id=str(s.get("vat_id") or "").replace(" ", ""), tax_number=str(s.get("tax_number") or ""),
        email=str(s.get("email") or ""), contact_name=str(s.get("contact_name") or ""), phone=str(s.get("phone") or ""),
    )
    seller.endpoint = str(s.get("endpoint") or seller.email)
    out.seller = seller
    if not s:
        out.notes.append("Shopify Order objects do not carry the merchant's legal address, contact (BG-6) or bank details; supply them in a \"seller\" object (see sample).")

    ba = order.get("billing_address") or {}
    cust = order.get("customer") or {}
    vat = _note_attr(order, "vat_id", "vat_number", "USt-IdNr", "USt-IdNr.", "VAT ID")
    if not vat and isinstance(cust, dict):
        vat = _meta(cust.get("metafields") if isinstance(cust.get("metafields"), dict) else {}, "vat_id")
    buyer = Party(
        name=str(ba.get("company") or "") or " ".join(x for x in [ba.get("first_name"), ba.get("last_name")] if x) or " ".join(x for x in [cust.get("first_name"), cust.get("last_name")] if x),
        street=" ".join(x for x in [ba.get("address1"), ba.get("address2")] if x),
        city=str(ba.get("city") or ""), postcode=str(ba.get("zip") or ""),
        country=str(ba.get("country_code") or "").upper(), vat_id=vat.replace(" ", ""),
        email=str(order.get("email") or order.get("contact_email") or ""),
    )
    buyer.endpoint = buyer.email
    out.buyer = buyer

    p = extras.get("payment") if isinstance(extras.get("payment"), dict) else {}
    out.iban = str(p.get("iban") or s.get("iban") or "").replace(" ", "")
    out.bic = str(p.get("bic") or s.get("bic") or "")
    out.account_name = seller.name
    gateways = [str(g).lower() for g in order.get("payment_gateway_names") or []]
    financial = str(order.get("financial_status") or "")
    if out.iban and financial != "paid":
        out.payment_means_code = "58"
    elif financial == "paid":
        out.payment_means_code = "68" if any("bank" not in g for g in gateways) else "30"
        out.notes.append(f"Order financial_status is 'paid' (gateway: {', '.join(gateways) or 'n/a'}): payment means set to code {out.payment_means_code} (online payment service / already settled).")
    elif out.iban:
        out.payment_means_code = "58"
    terms = order.get("payment_terms")
    if isinstance(terms, dict) and terms.get("payment_terms_name"):
        out.payment_terms = str(terms.get("payment_terms_name"))
        sched = terms.get("payment_schedules") or []
        if sched and isinstance(sched[0], dict) and sched[0].get("due_at"):
            out.due_date = _iso_date(sched[0]["due_at"])
    if not out.payment_terms:
        out.payment_terms = "Bereits bezahlt." if financial == "paid" else str(p.get("terms") or "")

    taxes_included = bool(order.get("taxes_included"))
    if taxes_included:
        out.notes.append("Shopify taxes_included=true: prices are gross; line nets derived as gross minus included VAT.")

    def line_net_and_rate(item, gross_or_net: Decimal):
        tls = item.get("tax_lines") or []
        tax = sum((D(t.get("price")) for t in tls if isinstance(t, dict)), Decimal("0"))
        rate = None
        if tls and isinstance(tls[0], dict) and tls[0].get("rate") is not None:
            rate = D(tls[0]["rate"]) * 100
        net = gross_or_net - tax if taxes_included else gross_or_net
        if rate is None:
            rate = q2(tax / net * 100) if net else Decimal("0")
        return q2(net), q2(rate), tax

    idx = 0
    for item in order.get("line_items") or []:
        if not isinstance(item, dict):
            continue
        idx += 1
        qty = D(item.get("quantity") or 1)
        amount = D(item.get("price")) * qty
        disc = sum((D(da.get("amount")) for da in item.get("discount_allocations") or [] if isinstance(da, dict)), Decimal("0"))
        if not item.get("discount_allocations") and item.get("total_discount"):
            disc = D(item.get("total_discount"))
        net, rate, _ = line_net_and_rate(item, amount - disc)
        cat = "S" if rate > 0 else "Z"
        out.lines.append(Line(id=str(idx), name=str(item.get("title") or item.get("name") or f"Item {idx}"), qty=qty,
                              unit="C62", net=net, unit_price=(net / qty if qty else net), rate=rate, category=cat,
                              description=str(item.get("variant_title") or "")))
    for sh in order.get("shipping_lines") or []:
        if not isinstance(sh, dict):
            continue
        amt = D(sh.get("discounted_price") if sh.get("discounted_price") is not None else sh.get("price"))
        net, rate, _ = line_net_and_rate(sh, amt)
        if net == 0:
            continue
        out.doc_ac.append(AllowanceCharge(True, net, f"Versand: {sh.get('title') or 'Shipping'}", rate, "S" if rate > 0 else "Z"))

    out.declared_tax_total = _shop_money(order, "total_tax")
    subtotal = _shop_money(order, "total_line_items_price")
    total = _shop_money(order, "total_price")
    ship = sum((D(s_.get("discounted_price") if s_.get("discounted_price") is not None else s_.get("price")) for s_ in order.get("shipping_lines") or [] if isinstance(s_, dict)), Decimal("0"))
    if total is not None:
        out.declared_tax_inclusive = total
        if out.declared_tax_total is not None:
            out.declared_tax_exclusive = total - out.declared_tax_total if taxes_included or True else None
        out.declared_payable = Decimal("0") if financial == "paid" else total
        if financial == "paid":
            out.paid = total
    return out


# --------------------------------------------------------------------------- UBL parsing
def _t(el, path: str) -> str:
    if el is None:
        return ""
    f = el.find(path, NS)
    return (f.text or "").strip() if f is not None and f.text else ""


def _dec(el, path: str) -> Decimal | None:
    v = _t(el, path)
    if v == "":
        return None
    try:
        return D(v)
    except Exception:
        return None


def parse_ubl(text: str) -> tuple[Invoice, etree._Element]:
    parser = etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False, huge_tree=False)
    try:
        root = etree.fromstring(text.encode("utf-8"), parser)
    except etree.XMLSyntaxError as e:
        raise InputError(f"XML does not parse: {e}")
    tag = etree.QName(root).localname if isinstance(root.tag, str) else ""
    if tag == "CreditNote":
        raise InputError("UBL CreditNote documents are not supported in this free test tool yet; paste an Invoice.")
    if tag != "Invoice" or not root.tag.startswith(UBL):
        raise InputError("XML root is not a UBL 2.1 Invoice (<ubl:Invoice xmlns:ubl=\"urn:oasis:names:specification:ubl:schema:xsd:Invoice-2\">).")
    inv = Invoice(source="ubl")
    inv.number = _t(root, "cbc:ID")
    inv.issue_date = _t(root, "cbc:IssueDate")
    inv.due_date = _t(root, "cbc:DueDate")
    inv.type_code = _t(root, "cbc:InvoiceTypeCode")
    inv.currency = _t(root, "cbc:DocumentCurrencyCode")
    inv.buyer_reference = _t(root, "cbc:BuyerReference")

    def party(container) -> Party:
        p = Party()
        if container is None:
            return p
        pp = container.find("cac:Party", NS)
        if pp is None:
            return p
        p.name = _t(pp, "cac:PartyLegalEntity/cbc:RegistrationName") or _t(pp, "cac:PartyName/cbc:Name")
        p.street = _t(pp, "cac:PostalAddress/cbc:StreetName")
        p.city = _t(pp, "cac:PostalAddress/cbc:CityName")
        p.postcode = _t(pp, "cac:PostalAddress/cbc:PostalZone")
        p.country = _t(pp, "cac:PostalAddress/cac:Country/cbc:IdentificationCode")
        for pts in pp.findall("cac:PartyTaxScheme", NS):
            scheme = _t(pts, "cac:TaxScheme/cbc:ID")
            if scheme == "VAT":
                p.vat_id = _t(pts, "cbc:CompanyID")
            elif scheme == "FC":
                p.tax_number = _t(pts, "cbc:CompanyID")
        p.contact_name = _t(pp, "cac:Contact/cbc:Name")
        p.phone = _t(pp, "cac:Contact/cbc:Telephone")
        p.email = _t(pp, "cac:Contact/cbc:ElectronicMail")
        ep = pp.find("cbc:EndpointID", NS)
        if ep is not None:
            p.endpoint = (ep.text or "").strip()
            p.endpoint_scheme = ep.get("schemeID", "EM")
        return p

    inv.seller = party(root.find("cac:AccountingSupplierParty", NS))
    inv.buyer = party(root.find("cac:AccountingCustomerParty", NS))
    pm = root.find("cac:PaymentMeans", NS)
    if pm is not None:
        inv.payment_means_code = _t(pm, "cbc:PaymentMeansCode")
        inv.iban = _t(pm, "cac:PayeeFinancialAccount/cbc:ID")
    inv.payment_terms = _t(root, "cac:PaymentTerms/cbc:Note")

    for i, ln in enumerate(root.findall("cac:InvoiceLine", NS), start=1):
        net = _dec(ln, "cbc:LineExtensionAmount") or Decimal("0")
        qty = _dec(ln, "cbc:InvoicedQuantity") or Decimal("1")
        up = _dec(ln, "cac:Price/cbc:PriceAmount")
        rate = _dec(ln, "cac:Item/cac:ClassifiedTaxCategory/cbc:Percent") or Decimal("0")
        cat = _t(ln, "cac:Item/cac:ClassifiedTaxCategory/cbc:ID") or "S"
        q = ln.find("cbc:InvoicedQuantity", NS)
        inv.lines.append(Line(id=_t(ln, "cbc:ID") or str(i), name=_t(ln, "cac:Item/cbc:Name"), qty=qty,
                              unit=q.get("unitCode", "C62") if q is not None else "C62", net=net,
                              unit_price=up if up is not None else (net / qty if qty else net),
                              rate=rate, category=cat))
    for ac in root.findall("cac:AllowanceCharge", NS):
        is_charge = _t(ac, "cbc:ChargeIndicator").lower() == "true"
        inv.doc_ac.append(AllowanceCharge(is_charge, _dec(ac, "cbc:Amount") or Decimal("0"),
                                          _t(ac, "cbc:AllowanceChargeReason"),
                                          _dec(ac, "cac:TaxCategory/cbc:Percent") or Decimal("0"),
                                          _t(ac, "cac:TaxCategory/cbc:ID") or "S"))
    tt = None
    for t in root.findall("cac:TaxTotal", NS):
        if t.find("cac:TaxSubtotal", NS) is not None or tt is None:
            tt = t
            if t.find("cac:TaxSubtotal", NS) is not None:
                break
    if tt is not None:
        inv.declared_tax_total = _dec(tt, "cbc:TaxAmount")
        for st in tt.findall("cac:TaxSubtotal", NS):
            key = (_t(st, "cac:TaxCategory/cbc:ID"), str((_dec(st, "cac:TaxCategory/cbc:Percent") or Decimal("0")).normalize()))
            inv.declared_category_tax[key] = _dec(st, "cbc:TaxAmount")
    lmt = root.find("cac:LegalMonetaryTotal", NS)
    if lmt is not None:
        inv.declared_tax_exclusive = _dec(lmt, "cbc:TaxExclusiveAmount")
        inv.declared_tax_inclusive = _dec(lmt, "cbc:TaxInclusiveAmount")
        inv.declared_payable = _dec(lmt, "cbc:PayableAmount")
        inv.paid = _dec(lmt, "cbc:PrepaidAmount") or Decimal("0")
    inv._line_extension = _dec(lmt, "cbc:LineExtensionAmount") if lmt is not None else None
    return inv, root


# --------------------------------------------------------------------------- totals & rounding
def compute_breakdown(inv: Invoice) -> dict:
    """EN 16931 totals computed from lines / allowances / charges, per VAT category."""
    cats: dict[tuple[str, Decimal], Decimal] = {}
    for ln in inv.lines:
        k = (ln.category, ln.rate.normalize())
        cats[k] = cats.get(k, Decimal("0")) + ln.net
    for ac in inv.doc_ac:
        k = (ac.category, ac.rate.normalize())
        cats[k] = cats.get(k, Decimal("0")) + (ac.amount if ac.is_charge else -ac.amount)
    line_sum = q2(sum((ln.net for ln in inv.lines), Decimal("0")))
    allowances = q2(sum((a.amount for a in inv.doc_ac if not a.is_charge), Decimal("0")))
    charges = q2(sum((a.amount for a in inv.doc_ac if a.is_charge), Decimal("0")))
    breakdown = []
    tax_total = Decimal("0")
    for (cat, rate), taxable in sorted(cats.items(), key=lambda kv: (kv[0][0], kv[0][1])):
        taxable = q2(taxable)
        tax = q2(taxable * rate / 100) if cat == "S" else Decimal("0.00")
        tax_total += tax
        breakdown.append({"category": cat, "rate": rate, "taxable": taxable, "tax": tax})
    exclusive = q2(line_sum - allowances + charges)
    inclusive = q2(exclusive + tax_total)
    return {"line_sum": line_sum, "allowances": allowances, "charges": charges, "breakdown": breakdown,
            "tax_total": q2(tax_total), "exclusive": exclusive, "inclusive": inclusive}


def rounding_analysis(inv: Invoice, comp: dict) -> dict:
    """Compare declared VAT/totals with EN 16931 per-category computation (BR-CO-14/-15/-17, BR-S-09)."""
    issues = []
    drift = Decimal("0")
    declared_tax = inv.declared_tax_total
    sum_line_tax_note = None
    if declared_tax is not None and q2(declared_tax) != comp["tax_total"]:
        drift = q2(declared_tax) - comp["tax_total"]
        issues.append({
            "rule": "BR-CO-17 / BR-S-09",
            "severity": "error",
            "message": (f"Declared VAT total {fmt(declared_tax)} differs from the EN 16931 value {fmt(comp['tax_total'])} "
                        f"(VAT per category = taxable amount x rate, rounded to 2 decimals) by {fmt(drift)}. "
                        + ("This is the classic 1-cent VAT rounding drift from summing per-line rounded VAT."
                           if abs(drift) == Decimal("0.01") else "")),
        })
    for b in comp["breakdown"]:
        key = (b["category"], str(b["rate"].normalize()))
        dt = inv.declared_category_tax.get(key)
        if dt is not None and q2(dt) != b["tax"]:
            issues.append({"rule": "BR-CO-17", "severity": "error",
                           "message": f"VAT breakdown {b['category']} {b['rate'].normalize()}%: declared category VAT {fmt(dt)} but taxable {fmt(b['taxable'])} x {b['rate'].normalize()}% = {fmt(b['tax'])}."})
    if inv.declared_tax_exclusive is not None and q2(inv.declared_tax_exclusive) != comp["exclusive"]:
        issues.append({"rule": "BR-CO-13", "severity": "error",
                       "message": f"Declared total without VAT {fmt(inv.declared_tax_exclusive)} != computed {fmt(comp['exclusive'])} (sum of line nets - allowances + charges)."})
    if inv.declared_tax_inclusive is not None:
        base_tax = q2(declared_tax) if declared_tax is not None else comp["tax_total"]
        excl = q2(inv.declared_tax_exclusive) if inv.declared_tax_exclusive is not None else comp["exclusive"]
        if q2(inv.declared_tax_inclusive) != q2(excl + base_tax):
            issues.append({"rule": "BR-CO-15", "severity": "error",
                           "message": f"Declared total with VAT {fmt(inv.declared_tax_inclusive)} != total without VAT {fmt(excl)} + VAT {fmt(base_tax)}."})
        elif q2(inv.declared_tax_inclusive) != comp["inclusive"]:
            issues.append({"rule": "BR-CO-15", "severity": "error",
                           "message": f"Declared total with VAT {fmt(inv.declared_tax_inclusive)} is internally consistent with the declared VAT, but differs from the EN 16931-computed gross {fmt(comp['inclusive'])}."})
    le = getattr(inv, "_line_extension", None)
    if le is not None and q2(le) != comp["line_sum"]:
        issues.append({"rule": "BR-CO-10", "severity": "error",
                       "message": f"Sum of line net amounts (BT-106) {fmt(le)} != Σ line nets {fmt(comp['line_sum'])}."})
    gross_gap = (q2(inv.declared_tax_inclusive) - comp["inclusive"]) if inv.declared_tax_inclusive is not None else Decimal("0")
    one_cent = bool(issues) and (abs(drift) == Decimal("0.01") or abs(gross_gap) == Decimal("0.01"))
    return {"issues": issues, "vat_drift": fmt(drift) if declared_tax is not None else None,
            "one_cent_drift": bool(one_cent), "declared_tax": fmt(declared_tax) if declared_tax is not None else None,
            "computed_tax": fmt(comp["tax_total"])}


# --------------------------------------------------------------------------- UBL generation
def _sub(parent, tag, text=None, **attrs):
    prefix, local = tag.split(":")
    el = etree.SubElement(parent, "{%s}%s" % (NS[prefix], local))
    for k, v in attrs.items():
        el.set(k, v)
    if text is not None:
        el.text = str(text)
    return el


def _amount(parent, tag, value, cur):
    return _sub(parent, tag, fmt(value), currencyID=cur)


def _party_xml(parent, p: Party, seller: bool):
    party = _sub(parent, "cac:Party")
    if p.endpoint:
        _sub(party, "cbc:EndpointID", p.endpoint, schemeID=p.endpoint_scheme or "EM")
    addr = _sub(party, "cac:PostalAddress")
    if p.street:
        _sub(addr, "cbc:StreetName", p.street)
    if p.city:
        _sub(addr, "cbc:CityName", p.city)
    if p.postcode:
        _sub(addr, "cbc:PostalZone", p.postcode)
    c = _sub(addr, "cac:Country")
    _sub(c, "cbc:IdentificationCode", p.country or "")
    if p.vat_id:
        pts = _sub(party, "cac:PartyTaxScheme")
        _sub(pts, "cbc:CompanyID", p.vat_id)
        _sub(_sub(pts, "cac:TaxScheme"), "cbc:ID", "VAT")
    if seller and p.tax_number:
        pts = _sub(party, "cac:PartyTaxScheme")
        _sub(pts, "cbc:CompanyID", p.tax_number)
        _sub(_sub(pts, "cac:TaxScheme"), "cbc:ID", "FC")
    _sub(_sub(party, "cac:PartyLegalEntity"), "cbc:RegistrationName", p.name or "")
    if seller or p.contact_name or p.phone or p.email:
        ct = _sub(party, "cac:Contact")
        if p.contact_name:
            _sub(ct, "cbc:Name", p.contact_name)
        if p.phone:
            _sub(ct, "cbc:Telephone", p.phone)
        if p.email:
            _sub(ct, "cbc:ElectronicMail", p.email)


def _exemption(cat: str, buyer: Party) -> tuple[str, str] | None:
    if cat == "AE":
        return ("VATEX-EU-AE", "Reverse charge")
    if cat == "K":
        return ("VATEX-EU-IC", "Intra-community supply")
    if cat == "G":
        return ("VATEX-EU-G", "Export outside the EU")
    if cat == "E":
        return ("", "Exempt")
    return None


def generate_ubl(inv: Invoice, comp: dict, rounding: Decimal = Decimal("0"), payable_override: Decimal | None = None) -> bytes:
    cur = inv.currency or "EUR"
    root = etree.Element(UBL + "Invoice", nsmap={"ubl": NS["ubl"], "cac": NS["cac"], "cbc": NS["cbc"]})
    # Use unprefixed root like the KoSIT samples
    root = etree.Element(UBL + "Invoice", nsmap={None: NS["ubl"], "cac": NS["cac"], "cbc": NS["cbc"]})
    _sub(root, "cbc:CustomizationID", XR_CUSTOMIZATION)
    _sub(root, "cbc:ProfileID", PEPPOL_PROFILE)
    _sub(root, "cbc:ID", inv.number or "")
    _sub(root, "cbc:IssueDate", inv.issue_date or "")
    if inv.due_date:
        _sub(root, "cbc:DueDate", inv.due_date)
    _sub(root, "cbc:InvoiceTypeCode", inv.type_code or "380")
    _sub(root, "cbc:DocumentCurrencyCode", cur)
    if inv.buyer_reference:
        _sub(root, "cbc:BuyerReference", inv.buyer_reference)
    _party_xml(_sub(root, "cac:AccountingSupplierParty"), inv.seller, True)
    _party_xml(_sub(root, "cac:AccountingCustomerParty"), inv.buyer, False)
    if inv.payment_means_code:
        pm = _sub(root, "cac:PaymentMeans")
        _sub(pm, "cbc:PaymentMeansCode", inv.payment_means_code)
        if inv.iban:
            acc = _sub(pm, "cac:PayeeFinancialAccount")
            _sub(acc, "cbc:ID", inv.iban)
            if inv.account_name:
                _sub(acc, "cbc:Name", inv.account_name)
            if inv.bic:
                _sub(_sub(acc, "cac:FinancialInstitutionBranch"), "cbc:ID", inv.bic)
    if inv.payment_terms:
        _sub(_sub(root, "cac:PaymentTerms"), "cbc:Note", inv.payment_terms)
    for ac in inv.doc_ac:
        a = _sub(root, "cac:AllowanceCharge")
        _sub(a, "cbc:ChargeIndicator", "true" if ac.is_charge else "false")
        _sub(a, "cbc:AllowanceChargeReason", ac.reason or ("Charge" if ac.is_charge else "Allowance"))
        _amount(a, "cbc:Amount", ac.amount, cur)
        tc = _sub(a, "cac:TaxCategory")
        _sub(tc, "cbc:ID", ac.category)
        _sub(tc, "cbc:Percent", str(ac.rate.normalize()))
        _sub(_sub(tc, "cac:TaxScheme"), "cbc:ID", "VAT")
    tt = _sub(root, "cac:TaxTotal")
    _amount(tt, "cbc:TaxAmount", comp["tax_total"], cur)
    for b in comp["breakdown"]:
        st = _sub(tt, "cac:TaxSubtotal")
        _amount(st, "cbc:TaxableAmount", b["taxable"], cur)
        _amount(st, "cbc:TaxAmount", b["tax"], cur)
        tc = _sub(st, "cac:TaxCategory")
        _sub(tc, "cbc:ID", b["category"])
        _sub(tc, "cbc:Percent", str(b["rate"].normalize()))
        ex = _exemption(b["category"], inv.buyer)
        if ex:
            if ex[0]:
                _sub(tc, "cbc:TaxExemptionReasonCode", ex[0])
            _sub(tc, "cbc:TaxExemptionReason", ex[1])
        _sub(_sub(tc, "cac:TaxScheme"), "cbc:ID", "VAT")
    lmt = _sub(root, "cac:LegalMonetaryTotal")
    _amount(lmt, "cbc:LineExtensionAmount", comp["line_sum"], cur)
    _amount(lmt, "cbc:TaxExclusiveAmount", comp["exclusive"], cur)
    _amount(lmt, "cbc:TaxInclusiveAmount", comp["inclusive"], cur)
    if comp["allowances"]:
        _amount(lmt, "cbc:AllowanceTotalAmount", comp["allowances"], cur)
    if comp["charges"]:
        _amount(lmt, "cbc:ChargeTotalAmount", comp["charges"], cur)
    if inv.paid:
        _amount(lmt, "cbc:PrepaidAmount", inv.paid, cur)
    if rounding:
        _amount(lmt, "cbc:PayableRoundingAmount", rounding, cur)
    payable = payable_override if payable_override is not None else (comp["inclusive"] - inv.paid + rounding)
    _amount(lmt, "cbc:PayableAmount", payable, cur)
    for ln in inv.lines:
        x = _sub(root, "cac:InvoiceLine")
        _sub(x, "cbc:ID", ln.id)
        _sub(x, "cbc:InvoicedQuantity", f"{ln.qty.normalize():f}", unitCode=ln.unit or "C62")
        _amount(x, "cbc:LineExtensionAmount", ln.net, cur)
        item = _sub(x, "cac:Item")
        if ln.description:
            _sub(item, "cbc:Description", ln.description)
        _sub(item, "cbc:Name", ln.name or "Item")
        tc = _sub(item, "cac:ClassifiedTaxCategory")
        _sub(tc, "cbc:ID", ln.category)
        _sub(tc, "cbc:Percent", str(ln.rate.normalize()))
        _sub(_sub(tc, "cac:TaxScheme"), "cbc:ID", "VAT")
        pr = _sub(x, "cac:Price")
        up = ln.unit_price
        ups = f"{up:.4f}".rstrip("0")
        if ups.endswith("."):
            ups += "00"
        if len(ups.split(".")[1]) < 2:
            ups += "0"
        _sub(pr, "cbc:PriceAmount", ups, currencyID=cur)
    _drop_empty(root)
    return etree.tostring(root, xml_declaration=True, encoding="UTF-8", pretty_print=True)


def _drop_empty(root):
    """Remove empty elements (PEPPOL-EN16931-R008) and containers left empty."""
    changed = True
    while changed:
        changed = False
        for el in list(root.iter()):
            if el is root or not isinstance(el.tag, str):
                continue
            if len(el) == 0 and not (el.text or "").strip() and not el.attrib.get("filename"):
                el.getparent().remove(el)
                changed = True


# --------------------------------------------------------------------------- validation
_lock = threading.Lock()
_state: dict = {}


def _init():
    if _state:
        return
    from saxonche import PySaxonProcessor
    _state["xsd"] = etree.XMLSchema(etree.parse(str(SCHEMA_DIR / "xsd/maindoc/UBL-Invoice-2.1.xsd")))
    proc = PySaxonProcessor(license=False)
    xp = proc.new_xslt30_processor()
    _state["proc"] = proc
    _state["en"] = xp.compile_stylesheet(stylesheet_file=str(SCHEMA_DIR / "EN16931-UBL-validation.xsl"))
    _state["xr"] = xp.compile_stylesheet(stylesheet_file=str(SCHEMA_DIR / "XRechnung-UBL-validation.xsl"))


GERMAN_HINTS = {
    "BR-DE-15": "Buyer reference (BT-10) missing. For public buyers this is the Leitweg-ID; for B2B use the buyer's order/reference number.",
    "BR-DE-2": "Seller contact group (BG-6) missing.",
    "BR-DE-5": "Seller contact name (BT-41) missing.",
    "BR-DE-6": "Seller contact telephone (BT-42) missing.",
    "BR-DE-7": "Seller contact email (BT-43) missing.",
    "BR-DE-1": "Payment instructions (BG-16) missing.",
    "BR-DE-TMP-32": "Delivery information missing (invoice date is used as delivery date) - informational only.",
}


def validate_ubl(xml: bytes) -> dict:
    with _lock:
        _init()
        findings = []
        xsd_ok = True
        try:
            doc = etree.fromstring(xml)
        except etree.XMLSyntaxError as e:
            return {"valid": False, "xsd_valid": False, "findings": [{"rule": "XML", "severity": "fatal", "message": str(e), "layer": "syntax"}], "counts": {}}
        root_ok = doc.tag == UBL + "Invoice"
        if root_ok:
            schema = _state["xsd"]
            xsd_ok = schema.validate(doc)
            if not xsd_ok:
                for e in schema.error_log:
                    findings.append({"rule": "UBL-XSD", "severity": "fatal", "message": f"line {e.line}: {e.message}", "layer": "UBL 2.1 schema"})
        else:
            xsd_ok = False
            findings.append({"rule": "UBL-XSD", "severity": "fatal", "message": "Root element is not a UBL Invoice.", "layer": "UBL 2.1 schema"})
        if root_ok:
            for key, layer in (("en", "EN 16931"), ("xr", "XRechnung 3.0.2")):
                try:
                    out = _state[key].transform_to_string(xdm_node=None, source_text=None) if False else None
                except Exception:
                    out = None
                import tempfile, os
                with tempfile.NamedTemporaryFile(suffix=".xml", delete=False) as fh:
                    fh.write(xml)
                    tmp = fh.name
                try:
                    out = _state[key].transform_to_string(source_file=tmp)
                finally:
                    os.unlink(tmp)
                svrl = etree.fromstring(out.encode())
                for e in svrl.iter():
                    if isinstance(e.tag, str) and etree.QName(e).localname in ("failed-assert", "successful-report"):
                        rid = e.get("id") or ""
                        flag = (e.get("flag") or "fatal").lower()
                        msg = " ".join("".join(e.itertext()).split())
                        sev = {"fatal": "error", "error": "error", "warning": "warning"}.get(flag, "info")
                        findings.append({"rule": rid, "severity": sev, "message": msg, "layer": layer,
                                         "location": e.get("location", "")})
    errors = [f for f in findings if f["severity"] == "error"]
    warnings = [f for f in findings if f["severity"] == "warning"]
    return {"valid": xsd_ok and not errors, "xsd_valid": xsd_ok, "findings": findings,
            "counts": {"errors": len(errors), "warnings": len(warnings),
                       "info": len([f for f in findings if f["severity"] == "info"])}}


# --------------------------------------------------------------------------- VAT ID format
VAT_PATTERNS = {
    "DE": r"DE\d{9}", "AT": r"ATU\d{8}", "NL": r"NL\d{9}B\d{2}", "FR": r"FR[0-9A-Z]{2}\d{9}",
    "BE": r"BE[01]\d{9}", "IT": r"IT\d{11}", "ES": r"ES[0-9A-Z]\d{7}[0-9A-Z]", "PL": r"PL\d{10}",
    "LU": r"LU\d{8}", "DK": r"DK\d{8}", "SE": r"SE\d{12}", "FI": r"FI\d{8}", "IE": r"IE\d{7}[A-W][A-I0-9]?",
    "CZ": r"CZ\d{8,10}", "PT": r"PT\d{9}",
}


def vat_id_checks(inv: Invoice) -> list[dict]:
    out = []
    for who, p in (("Seller", inv.seller), ("Buyer", inv.buyer)):
        v = (p.vat_id or "").replace(" ", "").replace(".", "").upper()
        if not v:
            if who == "Seller" and any(ln.category in ("S", "Z", "E", "AE") for ln in inv.lines) and not p.tax_number:
                out.append({"rule": "BR-DE-16", "severity": "error", "layer": "format check",
                            "message": "Seller has neither a VAT identifier (BT-31) nor a tax registration identifier (BT-32)."})
            continue
        cc = v[:2]
        pat = VAT_PATTERNS.get(cc)
        ok = re.fullmatch(pat, v) if pat else re.fullmatch(r"[A-Z]{2}[0-9A-Z]{2,12}", v)
        out.append({"rule": "VAT-ID-FORMAT", "severity": "info" if ok else "warning", "layer": "format check",
                    "message": f"{who} VAT ID {v}: " + ("format OK" if ok else "does not match the expected national format")
                    + " (format check only; not a BZSt/VIES registration check)."})
    return out


def leitweg_check(ref: str) -> dict | None:
    ref = (ref or "").strip()
    if not ref or not re.fullmatch(r"\d{2,12}(-[0-9A-Z]{0,30})?-\d{2}", ref):
        return None
    body, check = ref.rsplit("-", 1)
    digits = "".join(str(int(ch, 36)) for ch in body.replace("-", ""))
    ok = (98 - int(digits + "00") % 97) == int(check)
    return {"rule": "LEITWEG-ID", "severity": "info" if ok else "warning", "layer": "format check",
            "message": f"Buyer reference {ref} looks like a Leitweg-ID; ISO 7064 MOD 97-10 check digit " + ("valid." if ok else "INVALID.")}



# --------------------------------------------------------------------------- UBL in-place fixing
LMT_ORDER = ["LineExtensionAmount", "TaxExclusiveAmount", "TaxInclusiveAmount", "AllowanceTotalAmount",
             "ChargeTotalAmount", "PrepaidAmount", "PayableRoundingAmount", "PayableAmount"]


def _set_amount(parent, local: str, value: Decimal, cur: str, order: list[str]):
    el = parent.find(CBC + local)
    if el is None:
        el = etree.Element(CBC + local)
        el.set("currencyID", cur)
        idx = order.index(local)
        inserted = False
        for child in parent:
            if isinstance(child.tag, str) and etree.QName(child).localname in order and order.index(etree.QName(child).localname) > idx:
                child.addprevious(el)
                inserted = True
                break
        if not inserted:
            parent.append(el)
    el.text = fmt(value)
    return el


def fix_ubl_in_place(root: etree._Element, inv: Invoice, comp: dict) -> tuple[bytes, list[dict], Decimal]:
    root = etree.fromstring(etree.tostring(root))
    cur = inv.currency or "EUR"
    changes: list[dict] = []
    tt = None
    for t in root.findall("cac:TaxTotal", NS):
        if t.find("cac:TaxSubtotal", NS) is not None:
            tt = t
            break
    if tt is None:
        tt = root.find("cac:TaxTotal", NS)
    if tt is None:
        tt = etree.Element(CAC + "TaxTotal")
        anchor = root.find("cac:LegalMonetaryTotal", NS)
        if anchor is not None:
            anchor.addprevious(tt)
        else:
            root.append(tt)
    by_key = {(b["category"], b["rate"].normalize()): b for b in comp["breakdown"]}
    seen = set()
    for st in tt.findall("cac:TaxSubtotal", NS):
        cat = _t(st, "cac:TaxCategory/cbc:ID")
        rate = (_dec(st, "cac:TaxCategory/cbc:Percent") or Decimal("0")).normalize()
        b = by_key.get((cat, rate))
        if b is None:
            continue
        seen.add((cat, rate))
        old_taxable = _dec(st, "cbc:TaxableAmount")
        if old_taxable is None or q2(old_taxable) != b["taxable"]:
            changes.append({"field": f"BT-116 taxable amount ({cat} {rate}%)", "before": fmt(old_taxable) if old_taxable is not None else "(missing)", "after": fmt(b["taxable"])})
            _set_amount(st, "TaxableAmount", b["taxable"], cur, ["TaxableAmount", "TaxAmount"])
        old_tax = _dec(st, "cbc:TaxAmount")
        if old_tax is None or q2(old_tax) != b["tax"]:
            changes.append({"field": f"BT-117 category VAT ({cat} {rate}%)", "before": fmt(old_tax) if old_tax is not None else "(missing)", "after": fmt(b["tax"])})
            _set_amount(st, "TaxAmount", b["tax"], cur, ["TaxableAmount", "TaxAmount"])
    for key, b in by_key.items():
        if key in seen:
            continue
        st = etree.SubElement(tt, CAC + "TaxSubtotal")
        _amount(st, "cbc:TaxableAmount", b["taxable"], cur)
        _amount(st, "cbc:TaxAmount", b["tax"], cur)
        tc = _sub(st, "cac:TaxCategory")
        _sub(tc, "cbc:ID", b["category"])
        _sub(tc, "cbc:Percent", str(b["rate"].normalize()))
        _sub(_sub(tc, "cac:TaxScheme"), "cbc:ID", "VAT")
        changes.append({"field": f"BG-23 VAT breakdown ({b['category']} {b['rate'].normalize()}%)", "before": "(missing)", "after": f"taxable {fmt(b['taxable'])}, VAT {fmt(b['tax'])}"})
    old_tt = _dec(tt, "cbc:TaxAmount")
    if old_tt is None or q2(old_tt) != comp["tax_total"]:
        changes.append({"field": "BT-110 invoice total VAT", "before": fmt(old_tt) if old_tt is not None else "(missing)", "after": fmt(comp["tax_total"])})
        ta = tt.find("cbc:TaxAmount", NS)
        if ta is None:
            ta = etree.Element(CBC + "TaxAmount")
            ta.set("currencyID", cur)
            tt.insert(0, ta)
        ta.text = fmt(comp["tax_total"])
    lmt = root.find("cac:LegalMonetaryTotal", NS)
    if lmt is None:
        lmt = etree.Element(CAC + "LegalMonetaryTotal")
        first_line = root.find("cac:InvoiceLine", NS)
        if first_line is not None:
            first_line.addprevious(lmt)
        else:
            root.append(lmt)
    for local, bt, val in (("LineExtensionAmount", "BT-106 sum of line nets", comp["line_sum"]),
                           ("TaxExclusiveAmount", "BT-109 total without VAT", comp["exclusive"]),
                           ("TaxInclusiveAmount", "BT-112 total with VAT", comp["inclusive"])):
        old = _dec(lmt, "cbc:" + local)
        if old is None or q2(old) != val:
            changes.append({"field": bt, "before": fmt(old) if old is not None else "(missing)", "after": fmt(val)})
            _set_amount(lmt, local, val, cur, LMT_ORDER)
    for local, bt, val in (("AllowanceTotalAmount", "BT-107 allowances", comp["allowances"]),
                           ("ChargeTotalAmount", "BT-108 charges", comp["charges"])):
        old = _dec(lmt, "cbc:" + local)
        if val and (old is None or q2(old) != val):
            changes.append({"field": bt, "before": fmt(old) if old is not None else "(missing)", "after": fmt(val)})
            _set_amount(lmt, local, val, cur, LMT_ORDER)
    paid = _dec(lmt, "cbc:PrepaidAmount") or Decimal("0")
    old_round = _dec(lmt, "cbc:PayableRoundingAmount") or Decimal("0")
    old_payable = _dec(lmt, "cbc:PayableAmount")
    base_due = comp["inclusive"] - paid
    rounding = old_round
    if old_payable is not None:
        diff = q2(old_payable) - q2(base_due + old_round)
        if diff != 0 and abs(diff) <= Decimal("0.05"):
            rounding = q2(old_round + diff)
        elif diff != 0:
            rounding = old_round
    else:
        rounding = old_round
    new_payable = q2(base_due + rounding) if (old_payable is None or abs(q2(old_payable) - q2(base_due + rounding)) <= Decimal("0.05")) else q2(old_payable)
    if rounding != old_round:
        changes.append({"field": "BT-114 rounding amount (keeps the amount the buyer was charged)", "before": fmt(old_round), "after": fmt(rounding)})
        _set_amount(lmt, "PayableRoundingAmount", rounding, cur, LMT_ORDER)
    if old_payable is None or q2(old_payable) != new_payable:
        changes.append({"field": "BT-115 amount due", "before": fmt(old_payable) if old_payable is not None else "(missing)", "after": fmt(new_payable)})
        _set_amount(lmt, "PayableAmount", new_payable, cur, LMT_ORDER)
    return etree.tostring(root, xml_declaration=True, encoding="UTF-8", pretty_print=True), changes, rounding


# --------------------------------------------------------------------------- pipeline
def _manual_fixes(inv: Invoice, validation: dict) -> list[str]:
    """Fields the tool will NOT invent; tell the user what to supply."""
    tips = []
    rules = {f["rule"] for f in validation["findings"] if f["severity"] == "error"}
    if "BR-DE-15" in rules:
        tips.append("Add the buyer reference (BT-10 / Leitweg-ID): Stripe metadata buyer_reference or leitweg_id, Shopify note attribute 'buyer_reference' or PO number.")
    if rules & {"BR-DE-2", "BR-DE-5", "BR-DE-6", "BR-DE-7"}:
        tips.append("Add seller contact (BG-6): contact name, telephone and email. The tool does not invent contact details.")
    if rules & {"BR-DE-1"}:
        tips.append("Add payment instructions (BG-16), e.g. SEPA credit transfer with IBAN.")
    if rules & {"BR-DE-3", "BR-DE-4", "BR-08", "BR-09", "BR-06"}:
        tips.append("Complete the seller postal address (name, city, post code, country).")
    if rules & {"BR-DE-8", "BR-DE-9"}:
        tips.append("Complete the buyer city and post code.")
    if "BR-DE-16" in rules:
        tips.append("Add the seller VAT ID (BT-31) or tax number (BT-32).")
    return tips


def process(text: str, fix: bool = True) -> dict:
    if len(text) > MAX_INPUT:
        raise InputError("Input too large (max 2 MB).")
    fmt_ = detect_format(text)
    original_xml = None
    if fmt_ == "ubl":
        inv, root = parse_ubl(text)
        original_xml = etree.tostring(root, xml_declaration=True, encoding="UTF-8")
    else:
        obj = json.loads(text.lstrip("\ufeff \t\r\n"))
        _, payload, extras = detect_json(obj)
        inv = parse_stripe(payload, extras) if fmt_ == "stripe" else parse_shopify(payload, extras)
        root = None

    comp = compute_breakdown(inv)
    rounding = rounding_analysis(inv, comp)

    if fmt_ == "ubl":
        input_validation = validate_ubl(original_xml)
    else:
        # Faithful conversion carrying the source's declared VAT so the "before" state shows the drift.
        as_is = generate_ubl(inv, comp)
        if _declared_differs(inv, comp):
            as_is = _carry_declared_tax(as_is, inv, comp)
        input_validation = validate_ubl(as_is)
        original_xml = as_is
    input_validation["findings"] = vat_id_checks(inv) + ([leitweg_check(inv.buyer_reference)] if leitweg_check(inv.buyer_reference) else []) + input_validation["findings"]

    result = {
        "format": fmt_,
        "invoice": {
            "number": inv.number, "issue_date": inv.issue_date, "currency": inv.currency,
            "buyer_reference": inv.buyer_reference, "seller": inv.seller.name, "buyer": inv.buyer.name,
            "lines": [{"id": l.id, "name": l.name, "qty": f"{l.qty.normalize():f}", "net": fmt(l.net),
                       "vat": f"{l.category} {l.rate.normalize()}%"} for l in inv.lines],
        },
        "computed": {"line_sum": fmt(comp["line_sum"]), "tax_exclusive": fmt(comp["exclusive"]),
                     "vat_total": fmt(comp["tax_total"]), "tax_inclusive": fmt(comp["inclusive"]),
                     "breakdown": [{"category": b["category"], "rate": str(b["rate"].normalize()),
                                    "taxable": fmt(b["taxable"]), "tax": fmt(b["tax"])} for b in comp["breakdown"]]},
        "rounding": rounding,
        "notes": inv.notes,
        "before": {"valid": input_validation["valid"], "xsd_valid": input_validation["xsd_valid"],
                   "counts": input_validation["counts"], "findings": input_validation["findings"],
                   "xml": original_xml.decode("utf-8")},
    }

    # Build the fixed / generated XRechnung
    changes: list[dict] = []
    if fmt_ == "ubl":
        fixed_xml, changes, rnd = fix_ubl_in_place(root, inv, comp)
    else:
        rnd = Decimal("0")
        target = inv.declared_payable
        if target is None and inv.declared_tax_inclusive is not None and not inv.paid:
            target = inv.declared_tax_inclusive
        base_due = comp["inclusive"] - inv.paid
        payable_override = None
        if target is not None:
            diff = q2(target) - q2(base_due)
            if diff != 0 and abs(diff) <= Decimal("0.05"):
                rnd = diff
        fixed_xml = generate_ubl(inv, comp, rounding=rnd)
        if inv.declared_tax_total is not None and q2(inv.declared_tax_total) != comp["tax_total"]:
            changes.append({"field": "BT-110 invoice total VAT", "before": fmt(inv.declared_tax_total), "after": fmt(comp["tax_total"])})
            for b in comp["breakdown"]:
                changes.append({"field": f"BT-117 category VAT ({b['category']} {b['rate'].normalize()}%)",
                                "before": "sum of per-line rounded VAT", "after": fmt(b["tax"]) + f" (= {fmt(b['taxable'])} x {b['rate'].normalize()}%, rounded)"})
        if inv.declared_tax_inclusive is not None and q2(inv.declared_tax_inclusive) != comp["inclusive"]:
            changes.append({"field": "BT-112 total with VAT", "before": fmt(inv.declared_tax_inclusive), "after": fmt(comp["inclusive"])})
        if rnd:
            changes.append({"field": "BT-114 rounding amount (keeps the amount the buyer was charged)", "before": "0.00", "after": fmt(rnd)})
            changes.append({"field": "BT-115 amount due", "before": fmt(target), "after": fmt(base_due + rnd)})
        if not changes:
            changes.append({"field": "Mapping", "before": f"{fmt_} JSON", "after": "XRechnung 3.0.2 UBL 2.1 (totals computed per EN 16931)"})
    after = validate_ubl(fixed_xml)
    result["after"] = {"valid": after["valid"], "xsd_valid": after["xsd_valid"], "counts": after["counts"],
                       "findings": after["findings"], "xml": fixed_xml.decode("utf-8"),
                       "filename": f"xrechnung_{(inv.number or 'invoice').replace('/', '-').replace('#', '')}.xml"}
    result["diff"] = changes
    result["rounding_amount_applied"] = fmt(rnd)
    result["manual_fixes"] = _manual_fixes(inv, after)
    return result


def _declared_differs(inv: Invoice, comp: dict) -> bool:
    if inv.declared_tax_total is not None and q2(inv.declared_tax_total) != comp["tax_total"]:
        return True
    if inv.declared_tax_inclusive is not None and q2(inv.declared_tax_inclusive) != comp["inclusive"]:
        return True
    if inv.declared_tax_exclusive is not None and q2(inv.declared_tax_exclusive) != comp["exclusive"]:
        return True
    return False


def _carry_declared_tax(xml: bytes, inv: Invoice, comp: dict) -> bytes:
    """Put the source system's declared VAT into the converted XML so validation shows the drift."""
    root = etree.fromstring(xml)
    cur = inv.currency or "EUR"
    declared = q2(inv.declared_tax_total)
    tt = root.find("cac:TaxTotal", NS)
    tt.find("cbc:TaxAmount", NS).text = fmt(declared)
    subs = tt.findall("cac:TaxSubtotal", NS)
    if len(subs) == 1:
        subs[0].find("cbc:TaxAmount", NS).text = fmt(declared)
    elif subs:
        delta = declared - comp["tax_total"]
        first = subs[0].find("cbc:TaxAmount", NS)
        first.text = fmt(D(first.text) + delta)
    lmt = root.find("cac:LegalMonetaryTotal", NS)
    if inv.declared_tax_inclusive is not None:
        lmt.find("cbc:TaxInclusiveAmount", NS).text = fmt(inv.declared_tax_inclusive)
        pay = lmt.find("cbc:PayableAmount", NS)
        if not inv.paid:
            pay.text = fmt(inv.declared_tax_inclusive)
    return etree.tostring(root, xml_declaration=True, encoding="UTF-8", pretty_print=True)

