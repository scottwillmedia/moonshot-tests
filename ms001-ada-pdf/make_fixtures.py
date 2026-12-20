"""PDF fixture generator for MS-001 (sample + test fixtures).

Builds real PDFs with pikepdf so the scanner exercises real internals:
- samples/sample_municipal_agenda.pdf : 3-page untagged agenda with intentional failures
- tests/fixtures/compliant_tagged.pdf  : 2-page properly tagged PDF (headings, figure alt, lang, title)
- tests/fixtures/failing_untagged.pdf  : untagged, no lang/title, image-only page
- tests/fixtures/tagged_missing_alt.pdf: tagged but figures lack /Alt, form field lacks /TU
- tests/fixtures/seven_pages.pdf       : 7-page untagged PDF (free tier = first 5 pages)
"""
from __future__ import annotations

import io
import os
import zlib

import pikepdf
from pikepdf import Array, Dictionary, Name, String

HERE = os.path.dirname(os.path.abspath(__file__))
LETTER = [0, 0, 612, 792]


def _font(pdf):
    return pdf.make_indirect(Dictionary(Type=Name.Font, Subtype=Name.Type1,
                                        BaseFont=Name.Helvetica, Encoding=Name.WinAnsiEncoding))


def _bold(pdf):
    return pdf.make_indirect(Dictionary(Type=Name.Font, Subtype=Name.Type1,
                                        BaseFont=Name("/Helvetica-Bold"), Encoding=Name.WinAnsiEncoding))


def _image(pdf, w=64, h=48, rgb=(70, 110, 160)):
    raw = bytes(rgb) * (w * h)
    img = pikepdf.Stream(pdf, zlib.compress(raw))
    img.stream_dict = Dictionary(Type=Name.XObject, Subtype=Name.Image, Width=w, Height=h,
                                 ColorSpace=Name.DeviceRGB, BitsPerComponent=8, Filter=Name.FlateDecode)
    return pdf.make_indirect(img)


def _esc(s: str) -> str:
    return s.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def text(x, y, s, size=11, font="F1"):
    return f"BT /{font} {size} Tf {x} {y} Td ({_esc(s)}) Tj ET\n"


def mcid_text(mcid, tag, x, y, s, size=11, font="F1"):
    return f"/{tag} <</MCID {mcid}>> BDC\n" + text(x, y, s, size, font) + "EMC\n"


def add_page(pdf, content: str, resources: Dictionary):
    page = Dictionary(Type=Name.Page, MediaBox=Array(LETTER), Resources=resources,
                      Contents=pdf.make_stream(content.encode("latin-1")))
    pdf.pages.append(pikepdf.Page(pdf.make_indirect(page)))
    return pdf.pages[-1]


def set_info(pdf, title=None):
    if title:
        with pdf.open_metadata(set_pikepdf_as_editor=False) as meta:
            meta["dc:title"] = title
        pdf.docinfo[Name.Title] = String(title)


def add_outlines(pdf, items):
    """items: list of (title, page_index)"""
    root = pdf.make_indirect(Dictionary(Type=Name.Outlines))
    prev = None
    first = None
    for title, pidx in items:
        item = pdf.make_indirect(Dictionary(Title=String(title), Parent=root,
                                            Dest=Array([pdf.pages[pidx].obj, Name.Fit])))
        if first is None:
            first = item
        if prev is not None:
            prev.Next = item
            item.Prev = prev
        prev = item
    root.First = first
    root.Last = prev
    root.Count = len(items)
    pdf.Root.Outlines = root


# ---------------------------------------------------------------- sample agenda
def build_sample(path):
    pdf = pikepdf.Pdf.new()
    f, fb, im = _font(pdf), _bold(pdf), _image(pdf, 220, 90, (40, 80, 120))
    res = Dictionary(Font=Dictionary(F1=f, F2=fb), XObject=Dictionary(Im1=im))

    p1 = ""
    p1 += "q 220 0 0 90 72 660 cm /Im1 Do Q\n"  # city seal image, no alt (untagged)
    p1 += text(72, 620, "CITY OF LAKEVIEW", 22, "F2")
    p1 += text(72, 596, "Regular Meeting of the City Council - Agenda", 14, "F2")
    p1 += text(72, 578, "Tuesday, January 12, 2027, 7:00 p.m.  |  Council Chambers", 10)
    p1 += text(72, 540, "1. Call to Order and Roll Call", 13, "F2")
    p1 += text(72, 522, "2. Approval of Minutes - December 8, 2026 Regular Meeting", 11)
    p1 += text(72, 506, "3. Public Comment (limit 3 minutes per speaker)", 11)
    p1 += text(72, 490, "4. Consent Agenda", 13, "F2")
    p1 += text(90, 474, "4.1 Award of contract for street resurfacing, District 3", 11)
    p1 += text(90, 458, "4.2 Parks and Recreation fee schedule update", 11)
    p1 += text(72, 436, "5. Public Hearings", 13, "F2")
    p1 += text(90, 420, "5.1 Zoning amendment Z-2027-004: 1200 Harbor Ave mixed use", 11)
    p1 += text(72, 398, "6. New Business", 13, "F2")
    p1 += text(90, 382, "6.1 Fiscal Year 2027 capital improvement plan", 11)
    p1 += text(90, 366, "6.2 ADA Title II web and document accessibility transition plan", 11)
    p1 += text(72, 320, "Persons with disabilities who need accommodations should contact the", 9)
    p1 += text(72, 308, "City Clerk at (555) 010-2027 at least 48 hours before the meeting.", 9)
    add_page(pdf, p1, res)

    # page 2: budget table laid out with spaces (no table tags)
    p2 = text(72, 720, "Attachment A - FY2027 Capital Improvement Plan (excerpt)", 14, "F2")
    rows = [("Project", "Department", "FY2027", "Fund"),
            ("Harbor Ave resurfacing", "Public Works", "$1,240,000", "CIP"),
            ("Library roof replacement", "Facilities", "$380,000", "CIP"),
            ("Accessible playground", "Parks", "$215,000", "Grants"),
            ("Traffic signal upgrades", "Public Works", "$640,000", "CIP"),
            ("Water main - Oak Street", "Utilities", "$910,000", "Utility")]
    y = 690
    for r in rows:
        p2 += text(72, y, f"{r[0]:<28}{r[1]:<16}{r[2]:>12}   {r[3]}", 10, "F2" if y == 690 else "F1")
        y -= 18
    p2 += text(72, y - 20, "Recommendation: Council approve the FY2027 CIP as presented.", 11)
    add_page(pdf, p2, res)

    # page 3: scanned (image-only) public notice - no extractable text
    res3 = Dictionary(XObject=Dictionary(Im2=_image(pdf, 500, 650, (225, 225, 215))))
    add_page(pdf, "q 500 0 0 650 56 72 cm /Im2 Do Q\n", res3)

    # AcroForm with a text field lacking /TU tooltip
    field = pdf.make_indirect(Dictionary(Type=Name.Annot, Subtype=Name.Widget, FT=Name.Tx,
                                         T=String("speaker_name"), Rect=Array([72, 250, 300, 270]),
                                         F=4, P=pdf.pages[0].obj))
    pdf.pages[0].obj.Annots = Array([field])
    pdf.Root.AcroForm = pdf.make_indirect(Dictionary(Fields=Array([field]), DA=String("/Helv 0 Tf 0 g")))
    # no /Lang, no /MarkInfo, no StructTreeRoot, no title, no outlines
    pdf.save(path)


# ---------------------------------------------------------------- compliant tagged
def build_compliant(path):
    pdf = pikepdf.Pdf.new()
    f, fb, im = _font(pdf), _bold(pdf), _image(pdf, 120, 60)
    res = Dictionary(Font=Dictionary(F1=f, F2=fb), XObject=Dictionary(Im1=im))

    c1 = mcid_text(0, "H1", 72, 720, "City of Lakeview - Council Agenda", 20, "F2")
    c1 += mcid_text(1, "P", 72, 690, "Regular meeting, January 12, 2027.", 11)
    c1 += mcid_text(2, "H2", 72, 660, "Consent Agenda", 14, "F2")
    c1 += mcid_text(3, "P", 72, 640, "Items 4.1 and 4.2 are approved together.", 11)
    c1 += "/Figure <</MCID 4>> BDC\nq 120 0 0 60 72 560 cm /Im1 Do Q\nEMC\n"
    pg1 = add_page(pdf, c1, res)

    c2 = mcid_text(0, "H2", 72, 720, "Public Hearings", 14, "F2")
    c2 += mcid_text(1, "P", 72, 700, "Zoning amendment Z-2027-004.", 11)
    c2 += mcid_text(2, "H3", 72, 670, "Staff recommendation", 12, "F2")
    c2 += mcid_text(3, "P", 72, 650, "Staff recommends approval with conditions.", 11)
    pg2 = add_page(pdf, c2, res)

    root = pdf.make_indirect(Dictionary(Type=Name.StructTreeRoot))
    doc = pdf.make_indirect(Dictionary(Type=Name.StructElem, S=Name.Document, P=root))

    def elem(tag, parent, page, kids, **extra):
        d = Dictionary(Type=Name.StructElem, S=Name("/" + tag), P=parent, Pg=page.obj, K=kids)
        for k, v in extra.items():
            d[Name("/" + k)] = v
        return pdf.make_indirect(d)

    h1 = elem("H1", doc, pg1, 0)
    p_a = elem("P", doc, pg1, 1)
    h2a = elem("H2", doc, pg1, 2)
    p_b = elem("P", doc, pg1, 3)
    fig = elem("Figure", doc, pg1, 4, Alt=String("Seal of the City of Lakeview"))
    h2b = elem("H2", doc, pg2, 0)
    p_c = elem("P", doc, pg2, 1)
    h3 = elem("H3", doc, pg2, 2)
    p_d = elem("P", doc, pg2, 3)
    doc.K = Array([h1, p_a, h2a, p_b, fig, h2b, p_c, h3, p_d])
    root.K = doc
    root.ParentTree = pdf.make_indirect(Dictionary(Nums=Array([
        0, Array([h1, p_a, h2a, p_b, fig]),
        1, Array([h2b, p_c, h3, p_d])])))
    root.ParentTreeNextKey = 2
    pdf.Root.StructTreeRoot = root
    pdf.Root.MarkInfo = Dictionary(Marked=True)
    pdf.Root.Lang = String("en-US")
    pdf.Root.ViewerPreferences = Dictionary(DisplayDocTitle=True)
    pg1.obj.StructParents = 0
    pg2.obj.StructParents = 1
    pg1.obj.Tabs = Name.S
    pg2.obj.Tabs = Name.S
    set_info(pdf, "City of Lakeview Council Agenda - January 12, 2027")
    add_outlines(pdf, [("Council Agenda", 0), ("Public Hearings", 1)])
    pdf.save(path)


# ---------------------------------------------------------------- failing untagged
def build_failing(path):
    pdf = pikepdf.Pdf.new()
    f, im = _font(pdf), _image(pdf, 120, 60)
    res = Dictionary(Font=Dictionary(F1=f), XObject=Dictionary(Im1=im))
    c = text(72, 720, "Meeting Notice", 18) + text(72, 690, "The board will meet on March 3.", 11)
    c += "q 120 0 0 60 72 600 cm /Im1 Do Q\n"
    add_page(pdf, c, res)
    add_page(pdf, "q 500 0 0 650 56 72 cm /Im1 Do Q\n", Dictionary(XObject=Dictionary(Im1=_image(pdf, 500, 650))))
    pdf.save(path)


# ---------------------------------------------------------------- tagged but missing alt / TU
def build_tagged_missing_alt(path):
    build_compliant(path)
    pdf = pikepdf.Pdf.open(path, allow_overwriting_input=True)
    fig = pdf.Root.StructTreeRoot.K.K[4]
    del fig.Alt
    # add a second figure with empty alt
    f = _font(pdf)
    field = pdf.make_indirect(Dictionary(Type=Name.Annot, Subtype=Name.Widget, FT=Name.Tx,
                                         T=String("email"), Rect=Array([72, 200, 300, 220]), F=4,
                                         P=pdf.pages[0].obj))
    pdf.pages[0].obj.Annots = Array([field])
    pdf.Root.AcroForm = pdf.make_indirect(Dictionary(Fields=Array([field])))
    pdf.save(path)


def build_seven(path):
    pdf = pikepdf.Pdf.new()
    f = _font(pdf)
    res = Dictionary(Font=Dictionary(F1=f))
    for i in range(7):
        add_page(pdf, text(72, 720, f"Agenda packet page {i + 1}", 14), res)
    pdf.save(path)


def build_all(base=HERE):
    os.makedirs(os.path.join(base, "samples"), exist_ok=True)
    os.makedirs(os.path.join(base, "tests", "fixtures"), exist_ok=True)
    build_sample(os.path.join(base, "samples", "sample_municipal_agenda.pdf"))
    fx = os.path.join(base, "tests", "fixtures")
    build_compliant(os.path.join(fx, "compliant_tagged.pdf"))
    build_failing(os.path.join(fx, "failing_untagged.pdf"))
    build_tagged_missing_alt(os.path.join(fx, "tagged_missing_alt.pdf"))
    build_seven(os.path.join(fx, "seven_pages.pdf"))


if __name__ == "__main__":
    build_all()
    print("fixtures written")
