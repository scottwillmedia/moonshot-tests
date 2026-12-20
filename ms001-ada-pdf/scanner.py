"""Deterministic PDF/UA + WCAG 2.1 AA structural scanner for MS-001.

Inspects real PDF internals with pikepdf (structure tree, catalog flags, forms,
outlines, content streams) and pypdf (text extraction). This is a heuristic
pre-check, not a certified PDF/UA (ISO 14289) validator such as veraPDF.
"""
from __future__ import annotations

import hashlib
import io
import re
from datetime import datetime, timezone

import pikepdf
from pikepdf import Name
from pypdf import PdfReader

FREE_PAGE_LIMIT = 5
MAX_UPLOAD_BYTES = 15 * 1024 * 1024
SCANNER_VERSION = "0.1.0"

SEV_WEIGHT = {"critical": 30, "serious": 15, "moderate": 7, "minor": 3}
HEADING_RE = re.compile(r"^H([1-6])$")
STD_HEADINGS = {"H", "H1", "H2", "H3", "H4", "H5", "H6"}


class ScanError(ValueError):
    """Raised when the upload is not a readable PDF."""


def _s(v) -> str:
    try:
        return str(v)
    except Exception:
        return ""


def _walk_struct(node, role_map, out, depth=0, seen=None):
    """Collect structure elements (dicts with /S) under node."""
    if seen is None:
        seen = set()
    if depth > 60:
        return
    if isinstance(node, pikepdf.Array):
        for k in node:
            _walk_struct(k, role_map, out, depth + 1, seen)
        return
    if not isinstance(node, pikepdf.Dictionary):
        return  # MCID int or marked-content dict
    try:
        og = node.objgen
        if og != (0, 0):
            if og in seen:
                return
            seen.add(og)
    except Exception:
        pass
    if "/S" in node:
        raw = _s(node.S).lstrip("/")
        mapped = role_map.get(raw, raw)
        out.append((mapped, raw, node))
    if "/K" in node:
        _walk_struct(node.K, role_map, out, depth + 1, seen)


def _page_resources_have_image_drawn(page_obj) -> bool:
    """True if the page content stream paints an image XObject (or inline image)."""
    try:
        data = page_obj.Contents.read_bytes() if "/Contents" in page_obj and not isinstance(page_obj.Contents, pikepdf.Array) else b""
        if isinstance(page_obj.get("/Contents"), pikepdf.Array):
            data = b"".join(s.read_bytes() for s in page_obj.Contents)
    except Exception:
        return False
    if b"BI" in data and b"ID" in data and re.search(rb"\bBI\b", data):
        return True
    names = re.findall(rb"/([^\s/<>\[\]()]+)\s+Do", data)
    if not names:
        return False
    res = page_obj.get("/Resources")
    xo = res.get("/XObject") if isinstance(res, pikepdf.Dictionary) else None
    for n in names:
        if isinstance(xo, pikepdf.Dictionary):
            obj = xo.get("/" + n.decode("latin-1"))
            if isinstance(obj, pikepdf.Stream) and obj.get("/Subtype") == Name.Image:
                return True
        else:
            return True
    return False


def _form_fields(pdf):
    fields = []
    acro = pdf.Root.get("/AcroForm")
    if not isinstance(acro, pikepdf.Dictionary) or "/Fields" not in acro:
        return fields

    def walk(arr, depth=0):
        if depth > 20 or not isinstance(arr, pikepdf.Array):
            return
        for f in arr:
            if not isinstance(f, pikepdf.Dictionary):
                continue
            kids = f.get("/Kids")
            is_widget_kids = isinstance(kids, pikepdf.Array) and all(
                isinstance(k, pikepdf.Dictionary) and "/T" not in k for k in kids)
            if isinstance(kids, pikepdf.Array) and not is_widget_kids:
                walk(kids, depth + 1)
            else:
                fields.append(f)

    walk(acro.Fields)
    return fields


def _check(cid, title, status, severity, wcag, pdfua, detail, fix, **extra):
    d = {"id": cid, "title": title, "status": status, "severity": severity if status != "pass" else "none",
         "wcag": wcag, "pdfua": pdfua, "detail": detail, "fix": fix if status != "pass" else ""}
    d.update(extra)
    return d


def scan_pdf(data: bytes, filename: str = "upload.pdf", page_limit: int | None = FREE_PAGE_LIMIT) -> dict:
    if not data:
        raise ScanError("Empty file.")
    if len(data) > MAX_UPLOAD_BYTES:
        raise ScanError("File is larger than the 15 MB limit for the free checker.")
    if b"%PDF-" not in data[:1024]:
        raise ScanError("This does not look like a PDF file.")
    try:
        pdf = pikepdf.open(io.BytesIO(data))
    except pikepdf.PasswordError:
        raise ScanError("This PDF is password-protected. Remove the password and try again.")
    except Exception:
        raise ScanError("The PDF could not be parsed (it may be corrupt).")

    with pdf:
        root = pdf.Root
        total_pages = len(pdf.pages)
        if total_pages == 0:
            raise ScanError("The PDF has no pages.")
        scanned = total_pages if page_limit is None else min(total_pages, page_limit)
        checks = []

        # 1. Tagged PDF
        mi = root.get("/MarkInfo")
        marked = isinstance(mi, pikepdf.Dictionary) and bool(mi.get("/Marked", False))
        checks.append(_check(
            "tagged", "Tagged PDF (/MarkInfo /Marked true)", "pass" if marked else "fail", "critical",
            "WCAG 1.3.1 Info and Relationships (A)", "PDF/UA-1 7.1",
            "Document is marked as tagged." if marked else
            "The PDF is not marked as tagged, so screen readers get no reliable structure or reading order.",
            "Export as a tagged PDF from the source (Word/InDesign 'tagged PDF'), or add tags in Acrobat."))

        # 2. Structure tree
        st = root.get("/StructTreeRoot")
        has_tree = isinstance(st, pikepdf.Dictionary)
        elems = []
        role_map = {}
        if has_tree:
            rm = st.get("/RoleMap")
            if isinstance(rm, pikepdf.Dictionary):
                for k, v in rm.items():
                    role_map[str(k).lstrip("/")] = _s(v).lstrip("/")
            if "/K" in st:
                _walk_struct(st.K, role_map, elems)
        tree_ok = has_tree and len(elems) > 0
        checks.append(_check(
            "struct_tree", "Structure tree present (/StructTreeRoot)", "pass" if tree_ok else "fail", "critical",
            "WCAG 1.3.1 Info and Relationships (A)", "PDF/UA-1 7.1",
            f"Structure tree found with {len(elems)} structure elements." if tree_ok else
            ("A /StructTreeRoot exists but contains no structure elements." if has_tree else
             "No /StructTreeRoot: the document has no tag tree."),
            "Create a tag tree that maps all real content to structure elements.",
            structure_elements=len(elems)))

        # 3. Language
        lang = _s(root.get("/Lang", "")).strip() if "/Lang" in root else ""
        lang_ok = bool(re.match(r"^[A-Za-z]{2,3}(-[A-Za-z0-9]{2,8})*$", lang))
        checks.append(_check(
            "lang", "Document language (/Lang)", "pass" if lang_ok else "fail", "serious",
            "WCAG 3.1.1 Language of Page (A)", "PDF/UA-1 7.2",
            f"Document language is '{lang}'." if lang_ok else
            (f"Document language '{lang}' is not a valid language tag." if lang else "No document /Lang is set."),
            "Set the document language (e.g. en-US) in File > Properties > Advanced.", language=lang or None))

        # 4. Title + DisplayDocTitle
        title = ""
        try:
            if pdf.docinfo is not None and "/Title" in pdf.docinfo:
                title = _s(pdf.docinfo.Title).strip()
        except Exception:
            pass
        if not title:
            try:
                with pdf.open_metadata() as m:
                    title = (m.get("dc:title") or "").strip()
            except Exception:
                pass
        vp = root.get("/ViewerPreferences")
        display = isinstance(vp, pikepdf.Dictionary) and bool(vp.get("/DisplayDocTitle", False))
        if title and display:
            t_status, t_detail = "pass", f"Title '{title}' is set and shown in the title bar."
        elif title and not display:
            t_status, t_detail = "fail", f"Title '{title}' is set, but /DisplayDocTitle is not true, so the file name shows instead."
        else:
            t_status, t_detail = "fail", "No document title in metadata." + ("" if display else " /DisplayDocTitle is not true.")
        checks.append(_check(
            "title", "Document title + DisplayDocTitle", t_status, "moderate",
            "WCAG 2.4.2 Page Titled (A)", "PDF/UA-1 7.1 (metadata title)",
            t_detail, "Set a descriptive Title and choose 'Document Title' for initial view (DisplayDocTitle).",
            doc_title=title or None, display_doc_title=display))

        # 5. Headings
        tags = [e[0] for e in elems]
        heading_levels = []
        for t in tags:
            m = HEADING_RE.match(t)
            if m:
                heading_levels.append(int(m.group(1)))
            elif t == "H":
                heading_levels.append(0)  # unnumbered H (valid in PDF 1.x strongly structured off)
        if not tree_ok:
            h_status, h_sev, h_detail = "fail", "serious", "No tag tree, so there are no semantic headings for navigation."
        elif not heading_levels:
            h_status, h_sev, h_detail = ("warn", "moderate", "Tag tree has no H1-H6 headings. Fine only if the document truly has no sections.")
        else:
            skips = []
            numbered = [h for h in heading_levels if h > 0]
            if numbered and numbered[0] != 1:
                skips.append(f"first heading is H{numbered[0]}, not H1")
            for a, b in zip(numbered, numbered[1:]):
                if b > a + 1:
                    skips.append(f"H{a} -> H{b}")
            if skips:
                h_status, h_sev, h_detail = "warn", "moderate", "Heading levels are skipped: " + "; ".join(skips) + "."
            else:
                h_status, h_sev, h_detail = "pass", "none", f"{len(heading_levels)} headings found in logical order."
        checks.append(_check(
            "headings", "Heading structure (H1-H6)", h_status, h_sev,
            "WCAG 1.3.1 / 2.4.6 Headings and Labels (AA)", "PDF/UA-1 7.4.2",
            h_detail, "Tag section titles as H1, H2, H3... without skipping levels.",
            heading_count=len(heading_levels), heading_levels=heading_levels))

        # 6. Figures alt text
        figs = [e for e in elems if e[0] == "Figure"]
        missing_alt = []
        for _, _, node in figs:
            alt = _s(node.get("/Alt", "")).strip() if "/Alt" in node else ""
            if not alt:
                missing_alt.append(node)
        drawn_image_pages = [i + 1 for i in range(scanned) if _page_resources_have_image_drawn(pdf.pages[i].obj)]
        if not tree_ok:
            if drawn_image_pages:
                f_status, f_sev = "fail", "serious"
                f_detail = f"Images are drawn on page(s) {drawn_image_pages} but the PDF is untagged, so none can carry alt text."
            else:
                f_status, f_sev, f_detail = "pass", "none", "No images detected on scanned pages and no tag tree."
        elif not figs:
            if drawn_image_pages:
                f_status, f_sev = "warn", "moderate"
                f_detail = f"Images are drawn on page(s) {drawn_image_pages} but no /Figure tags exist (images may be untagged or artifacts)."
            else:
                f_status, f_sev, f_detail = "pass", "none", "No figures found."
        elif missing_alt:
            f_status, f_sev = "fail", "serious"
            f_detail = f"{len(missing_alt)} of {len(figs)} /Figure element(s) have no /Alt text."
        else:
            f_status, f_sev, f_detail = "pass", "none", f"All {len(figs)} /Figure elements have alt text."
        checks.append(_check(
            "figures_alt", "Figure alternative text (/Figure /Alt)", f_status, f_sev,
            "WCAG 1.1.1 Non-text Content (A)", "PDF/UA-1 7.3",
            f_detail, "Give every meaningful image a /Figure tag with concise alt text; mark decorative images as artifacts.",
            figure_count=len(figs), figures_missing_alt=len(missing_alt), image_pages=drawn_image_pages))

        # 7. Scanned / image-only pages
        try:
            reader = PdfReader(io.BytesIO(data))
        except Exception:
            reader = None
        image_only, low_text = [], []
        page_text_chars = []
        for i in range(scanned):
            txt = ""
            if reader is not None:
                try:
                    txt = reader.pages[i].extract_text() or ""
                except Exception:
                    txt = ""
            chars = len(re.sub(r"\s+", "", txt))
            page_text_chars.append(chars)
            has_img = _page_resources_have_image_drawn(pdf.pages[i].obj)
            if chars < 5 and has_img:
                image_only.append(i + 1)
            elif chars < 5:
                low_text.append(i + 1)
        if image_only:
            s_status, s_detail = "fail", f"Page(s) {image_only} appear to be scanned/image-only with no extractable text (needs OCR + tagging)."
        else:
            s_status, s_detail = "pass", "All scanned pages contain extractable text."
        checks.append(_check(
            "scanned_pages", "Scanned / image-only pages", s_status, "critical",
            "WCAG 1.4.5 Images of Text (AA)", "PDF/UA-1 7.1 (real text)",
            s_detail, "Run OCR to add a real text layer, then tag the document.",
            image_only_pages=image_only, pages_without_text=low_text, page_text_chars=page_text_chars))

        # 8. Form fields /TU
        fields = _form_fields(pdf)
        missing_tu = [f for f in fields if not (_s(f.get("/TU", "")).strip() if "/TU" in f else "")]
        if not fields:
            fm_status, fm_detail = "na", "No form fields found."
        elif missing_tu:
            fm_status = "fail"
            fm_detail = f"{len(missing_tu)} of {len(fields)} form field(s) have no /TU tooltip (accessible name)."
        else:
            fm_status, fm_detail = "pass", f"All {len(fields)} form fields have /TU tooltips."
        checks.append(_check(
            "form_tu", "Form field tooltips (/TU)", fm_status, "serious",
            "WCAG 1.3.1 / 3.3.2 / 4.1.2 Name, Role, Value (A)", "PDF/UA-1 7.18.1",
            fm_detail, "Set a tooltip (accessible name) on every form field.",
            form_fields=len(fields), form_fields_missing_tu=len(missing_tu)))

        # 9. Bookmarks
        outlines = root.get("/Outlines")
        has_bm = isinstance(outlines, pikepdf.Dictionary) and "/First" in outlines
        if has_bm:
            b_status, b_detail = "pass", "Document has bookmarks."
        elif total_pages > 1 or len(heading_levels) > 0:
            b_status, b_detail = "warn", "No bookmarks. Long agendas and packets should have bookmarks for navigation."
        else:
            b_status, b_detail = "na", "Single-page document without sections; bookmarks optional."
        checks.append(_check(
            "bookmarks", "Bookmarks / outlines", b_status, "minor",
            "WCAG 2.4.5 Multiple Ways (AA, advisory for PDFs)", "PDF/UA best practice",
            b_detail, "Generate bookmarks from headings.", has_bookmarks=has_bm))

        # 10. Page count / free limit
        truncated = scanned < total_pages
        checks.append(_check(
            "page_count", "Page count", "info", "none", "-", "-",
            f"{total_pages} page(s); {scanned} checked." + (" Free checker reviews the first 5 pages only." if truncated else ""),
            "", total_pages=total_pages, pages_checked=scanned, truncated=truncated))

        fails = [c for c in checks if c["status"] == "fail"]
        warns = [c for c in checks if c["status"] == "warn"]
        score = max(0, 100 - sum(SEV_WEIGHT[c["severity"]] for c in fails + warns))
        blocking = [c for c in fails if c["severity"] in ("critical", "serious")]
        verdict = "fail" if fails else ("pass_with_warnings" if warns else "pass")
        sev_counts = {k: sum(1 for c in fails + warns if c["severity"] == k) for k in SEV_WEIGHT}
        applicable = [c for c in checks if c["status"] in ("pass", "fail", "warn")]
        return {
            "scanner": "MS-001 ADA Title II PDF/UA & WCAG 2.1 AA checker",
            "scanner_version": SCANNER_VERSION,
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "file": {"name": filename, "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()},
            "pages": {"total": total_pages, "checked": scanned, "truncated_to_free_limit": truncated,
                      "free_limit": page_limit},
            "summary": {
                "verdict": verdict,
                "score": score,
                "failed": len(fails),
                "warnings": len(warns),
                "passed": sum(1 for c in checks if c["status"] == "pass"),
                "checks_applicable": len(applicable),
                "blocking_issues": len(blocking),
                "severity_counts": sev_counts,
                "headline": {
                    "fail": "Not ready for ADA Title II: this PDF fails WCAG 2.1 AA / PDF/UA structural checks.",
                    "pass_with_warnings": "No hard failures found, but there are warnings to review.",
                    "pass": "No structural failures found by this checker.",
                }[verdict],
            },
            "checks": checks,
            "disclaimer": ("Automated structural pre-check of PDF internals. It does not certify PDF/UA or WCAG "
                           "conformance; confirm with veraPDF (PDF/UA) and manual review with assistive technology."),
        }
