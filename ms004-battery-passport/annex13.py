"""Annex XIII field catalogue for Regulation (EU) 2023/1542 (EU Battery Regulation).

Source text checked against the consolidated regulation on EUR-Lex (CELEX 32023R1542):
Annex XIII points 1-4, Annex VI Part A, Article 7(1), Article 13(4)-(6), Article 38(6)-(7),
Article 74(1)(a)-(f), Article 77(1)-(3).

Each field carries:
  tier        - access tier in Annex XIII (public / legitimate_interest / authorities)
  ref         - legal reference shown in the remediation checklist
  weight      - relative importance in the readiness score
  applies     - categories the field applies to ("all", or a subset)
  kind        - validation kind
"""

CATEGORIES = {
    "EV": "Electric vehicle battery",
    "LMT": "Light means of transport battery (e-bike, e-scooter, etc.)",
    "IND": "Industrial battery with a capacity greater than 2 kWh",
}

PUBLIC = "public"
LEGIT = "legitimate_interest"
AUTH = "authorities"

TIER_LABELS = {
    PUBLIC: "Public (Annex XIII point 1)",
    LEGIT: "Legitimate interest / Commission (Annex XIII points 2 and 4)",
    AUTH: "Notified bodies, market surveillance authorities, Commission (Annex XIII point 3)",
}

FIELDS = [
    # ---------------- PUBLIC: Annex XIII point 1 + Annex VI Part A ----------------
    dict(key="battery_category", label="Battery category (EV / LMT / industrial >2 kWh)", tier=PUBLIC,
         ref="Annex XIII 1(a); Annex VI Part A(2)", kind="category", weight=3),
    dict(key="manufacturer_name", label="Manufacturer name, registered trade name or trade mark", tier=PUBLIC,
         ref="Annex XIII 1(a); Annex VI Part A(1); Art. 38(7)", kind="text", weight=3),
    dict(key="manufacturer_postal_address", label="Manufacturer postal address (single contact point)", tier=PUBLIC,
         ref="Annex XIII 1(a); Annex VI Part A(1); Art. 38(7)", kind="text", weight=2),
    dict(key="manufacturer_identifier", label="Manufacturer identifier (e.g. GS1 GLN, EORI or company registration no.)", tier=PUBLIC,
         ref="Annex XIII 1(a); Art. 38(7) (identification of the manufacturer)", kind="text", weight=1, recommended=True),
    dict(key="eu_operator_contact", label="EU responsible economic operator contact (EU address / email of manufacturer, authorised representative or importer)", tier=PUBLIC,
         ref="Art. 38(7); Arts. 40-42 (authorised representative / importer contact)", kind="text", weight=2),
    dict(key="model_identifier", label="Battery model identification", tier=PUBLIC,
         ref="Annex VI Part A(2); Art. 38(6)", kind="text", weight=3),
    dict(key="gtin", label="GS1 GTIN (8, 12, 13 or 14 digits, valid check digit)", tier=PUBLIC,
         ref="Art. 77(3) unique identifier (ISO/IEC 15459 series or equivalent); GS1 Digital Link", kind="gtin", weight=2),
    dict(key="serial_number", label="Serial number (or batch / product number) of the individual battery", tier=PUBLIC,
         ref="Art. 38(6); Art. 77(3) unique identifier", kind="serial", weight=3),
    dict(key="manufacturing_place", label="Place of manufacture (location of the manufacturing plant)", tier=PUBLIC,
         ref="Annex XIII 1(a); Annex VI Part A(3)", kind="text", weight=2),
    dict(key="manufacturing_date", label="Date of manufacture (month and year, YYYY-MM)", tier=PUBLIC,
         ref="Annex XIII 1(a); Annex VI Part A(4)", kind="month", weight=2),
    dict(key="weight_kg", label="Weight (kg)", tier=PUBLIC,
         ref="Annex XIII 1(a); Annex VI Part A(5)", kind="number", weight=1, min=0),
    dict(key="chemistry", label="Chemistry", tier=PUBLIC,
         ref="Annex XIII 1(a),(b); Annex VI Part A(7)", kind="text", weight=2),
    dict(key="hazardous_substances", label="Hazardous substances present, other than mercury, cadmium or lead", tier=PUBLIC,
         ref="Annex XIII 1(b); Annex VI Part A(8)", kind="list", weight=2),
    dict(key="critical_raw_materials", label="Critical raw materials present (>0.1% w/w)", tier=PUBLIC,
         ref="Annex XIII 1(b); Annex VI Part A(10)", kind="list", weight=2),
    dict(key="extinguishing_agent", label="Usable extinguishing agent", tier=PUBLIC,
         ref="Annex XIII 1(a); Annex VI Part A(9)", kind="text", weight=2),
    dict(key="carbon_footprint_total", label="Carbon footprint total (kg CO2e per kWh of energy delivered over service life)", tier=PUBLIC,
         ref="Annex XIII 1(c); Art. 7(1)(d)", kind="number", weight=3, min=0),
    dict(key="carbon_footprint_performance_class", label="Carbon footprint performance class", tier=PUBLIC,
         ref="Annex XIII 1(c); Art. 7(2); Annex II", kind="cfclass", weight=2),
    dict(key="carbon_footprint_study_url", label="Web link to public version of the carbon footprint study", tier=PUBLIC,
         ref="Art. 7(1)(g)", kind="url", weight=1),
    dict(key="due_diligence_report_url", label="Link to report on battery due diligence policy (responsible sourcing)", tier=PUBLIC,
         ref="Annex XIII 1(d); Art. 52(3)", kind="url", weight=2),
    dict(key="recycled_content_cobalt_pct", label="Recycled content share: cobalt (%)", tier=PUBLIC,
         ref="Annex XIII 1(e); Art. 8(1)", kind="percent", weight=1),
    dict(key="recycled_content_lithium_pct", label="Recycled content share: lithium (%)", tier=PUBLIC,
         ref="Annex XIII 1(e); Art. 8(1)", kind="percent", weight=1),
    dict(key="recycled_content_nickel_pct", label="Recycled content share: nickel (%)", tier=PUBLIC,
         ref="Annex XIII 1(e); Art. 8(1)", kind="percent", weight=1),
    dict(key="recycled_content_lead_pct", label="Recycled content share: lead (%)", tier=PUBLIC,
         ref="Annex XIII 1(e); Art. 8(1)", kind="percent", weight=1),
    dict(key="renewable_content_share_pct", label="Share of renewable content (%)", tier=PUBLIC,
         ref="Annex XIII 1(f)", kind="percent", weight=1),
    dict(key="rated_capacity_ah", label="Rated capacity (Ah)", tier=PUBLIC,
         ref="Annex XIII 1(g)", kind="number", weight=2, min=0),
    dict(key="voltage_min_v", label="Minimum voltage (V)", tier=PUBLIC,
         ref="Annex XIII 1(h)", kind="number", weight=1, min=0),
    dict(key="voltage_nominal_v", label="Nominal voltage (V)", tier=PUBLIC,
         ref="Annex XIII 1(h)", kind="number", weight=2, min=0),
    dict(key="voltage_max_v", label="Maximum voltage (V)", tier=PUBLIC,
         ref="Annex XIII 1(h)", kind="number", weight=1, min=0),
    dict(key="original_power_w", label="Original power capability (W) and limits", tier=PUBLIC,
         ref="Annex XIII 1(i)", kind="number", weight=1, min=0),
    dict(key="expected_lifetime_cycles", label="Expected lifetime (cycles)", tier=PUBLIC,
         ref="Annex XIII 1(j)", kind="number", weight=2, min=0),
    dict(key="lifetime_reference_test", label="Reference test used for expected lifetime", tier=PUBLIC,
         ref="Annex XIII 1(j)", kind="text", weight=1),
    dict(key="capacity_threshold_exhaustion_pct", label="Capacity threshold for exhaustion (%) - EV batteries only", tier=PUBLIC,
         ref="Annex XIII 1(k)", kind="percent", weight=1, applies=["EV"]),
    dict(key="temperature_range_not_in_use", label="Temperature range the battery can withstand when not in use (reference test)", tier=PUBLIC,
         ref="Annex XIII 1(l)", kind="text", weight=1),
    dict(key="commercial_warranty_period", label="Period for which the commercial warranty for the calendar life applies", tier=PUBLIC,
         ref="Annex XIII 1(m)", kind="text", weight=1),
    dict(key="round_trip_efficiency_initial_pct", label="Initial round-trip energy efficiency (%)", tier=PUBLIC,
         ref="Annex XIII 1(n)", kind="percent", weight=1),
    dict(key="round_trip_efficiency_50pct_cycle_life_pct", label="Round-trip energy efficiency at 50% of cycle life (%)", tier=PUBLIC,
         ref="Annex XIII 1(n)", kind="percent", weight=1),
    dict(key="internal_resistance", label="Internal battery cell and pack resistance", tier=PUBLIC,
         ref="Annex XIII 1(o)", kind="text", weight=1),
    dict(key="c_rate_cycle_life_test", label="C-rate of relevant cycle-life test", tier=PUBLIC,
         ref="Annex XIII 1(p)", kind="text", weight=1),
    dict(key="separate_collection_symbol", label="Separate collection symbol marked on the battery (yes/no)", tier=PUBLIC,
         ref="Annex XIII 1(q); Art. 13(4); Annex VI Part B", kind="bool", weight=2),
    dict(key="eu_declaration_of_conformity", label="EU declaration of conformity (ID number or link)", tier=PUBLIC,
         ref="Annex XIII 1(r); Art. 18", kind="text", weight=3),
    dict(key="waste_battery_information", label="Information on prevention and management of waste batteries (separate collection, take-back, safety)", tier=PUBLIC,
         ref="Annex XIII 1(s); Art. 74(1)(a)-(f)", kind="text", weight=2),

    # ---------------- LEGITIMATE INTEREST: Annex XIII points 2 and 4 ----------------
    dict(key="detailed_composition", label="Detailed composition (materials used in cathode, anode and electrolyte)", tier=LEGIT,
         ref="Annex XIII 2(a)", kind="text", weight=2),
    dict(key="spare_parts_sources", label="Part numbers for components and contact details of sources for replacement spares", tier=LEGIT,
         ref="Annex XIII 2(b)", kind="text", weight=1),
    dict(key="dismantling_information", label="Dismantling information (exploded diagrams, disassembly sequence, fastening techniques, tools, warnings, cell count and layout)", tier=LEGIT,
         ref="Annex XIII 2(c)", kind="text", weight=2),
    dict(key="safety_measures", label="Safety measures", tier=LEGIT,
         ref="Annex XIII 2(d)", kind="text", weight=1),
    dict(key="battery_status", label="Status of the individual battery (original / repurposed / re-used / remanufactured / waste)", tier=LEGIT,
         ref="Annex XIII 4(c)", kind="status", weight=1),
    dict(key="state_of_health", label="State of health of the individual battery", tier=LEGIT,
         ref="Annex XIII 4(b); Art. 14; Annex VII", kind="text", weight=1),

    # ---------------- AUTHORITIES: Annex XIII point 3 ----------------
    dict(key="compliance_test_reports", label="Results of test reports proving compliance with the Regulation", tier=AUTH,
         ref="Annex XIII 3", kind="text", weight=2),
]

FIELD_BY_KEY = {f["key"]: f for f in FIELDS}
