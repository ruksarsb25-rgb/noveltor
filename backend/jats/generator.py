"""
JATS XML generator — NISO Z39.96, Publishing DTD v1.3.
Structure matched to the Data.xml reference used by the NFP website renderer.
"""
from xml.etree.ElementTree import Element, SubElement, tostring, fromstring, register_namespace
import re

# Without this, ElementTree has no idea the root's xmlns:mml="..." attribute
# (just a plain string as far as it's concerned) is meant to apply to the
# MathML elements appended in _inline_eq() — those get built with their own
# real namespace declaration (mathml_from_omml() in equations.py), and on
# serialization ElementTree auto-generates a throwaway "ns0:" prefix for any
# namespace URI it hasn't been told a prefix for via register_namespace().
# The result is well-formed but non-conventional XML — <ns0:math> instead of
# the <mml:math> JATS expects — which is a very plausible reason a
# JATS-aware frontend renderer fails to recognize the formula as MathML and
# silently falls back to the <graphic> image instead.
register_namespace('mml', 'http://www.w3.org/1998/Math/MathML')


ARTICLE_TYPE_MAP = {
    "Research Article":        "research-article",
    "Review":                  "review-article",
    "Conference Proceeding":   "proceedings-paper",
    "Enhanced Poster Abstract": "poster",
    "Conference Report":       "conference-report",
}

# Manuscripts often carry the same figure/table caption twice: once in the
# block's own "caption" field (emitted as a proper <fig>/<table-wrap>
# <caption>), and once left behind as an ordinary paragraph right after the
# image/table ("Fig. 2. SEM micrographs..." as plain body text). These
# detect and strip that duplicate paragraph — same logic as the LaTeX PDF
# exporter's fix (latex_converter.py), duplicated locally rather than
# imported since generator.py is the more foundational module.
_LEADING_FIG_LABEL_RE = re.compile(r'^fig(?:ure)?\.?\s*\d+\s*[:.]?\s*', re.IGNORECASE)
_LEADING_TABLE_LABEL_RE = re.compile(r'^table\s+\d+\s*[:.]?\s*', re.IGNORECASE)
_CAPTION_NORM_TAG_RE = re.compile(r'</?(?:sub|sup|strong|em)>', re.IGNORECASE)
_CAPTION_NORM_NONALNUM_RE = re.compile(r'[^a-z0-9]+')
_SUB_SUP_DIGIT_MAP = {
    '₀': '0', '₁': '1', '₂': '2', '₃': '3', '₄': '4',
    '₅': '5', '₆': '6', '₇': '7', '₈': '8', '₉': '9',
    '⁰': '0', '¹': '1', '²': '2', '³': '3', '⁴': '4',
    '⁵': '5', '⁶': '6', '⁷': '7', '⁸': '8', '⁹': '9',
}


def _author_affs(a: dict) -> list:
    """An author's affiliations as a list — "affiliations" (an author can
    belong to more than one institution) if present, else the legacy
    single "affiliation" string wrapped in a list, for records from before
    the list field existed. Same helper as the PDF templates use, so every
    export agrees on affiliation identity for the same article."""
    affs = a.get("affiliations")
    if affs:
        return [s.strip() for s in affs if (s or "").strip()]
    single = (a.get("affiliation") or "").strip()
    return [single] if single else []


def _normalize_caption_for_match(text: str) -> str:
    """Collapse a caption to lowercase alphanumerics only, with <sub>/<sup>/
    <strong>/<em> tags stripped and Unicode sub/superscript digits folded to
    plain ASCII — so the same caption written two slightly different ways
    (e.g. "SrO2" vs "SrO<sub>2</sub>" vs "SrO₂") still compares equal. Used
    only to detect a duplicate caption paragraph, never emitted as-is."""
    s = _CAPTION_NORM_TAG_RE.sub('', text)
    for uni, ascii_ch in _SUB_SUP_DIGIT_MAP.items():
        s = s.replace(uni, ascii_ch)
    return _CAPTION_NORM_NONALNUM_RE.sub('', s.lower())


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------

def generate_jats(data: dict) -> str:
    article_type = ARTICLE_TYPE_MAP.get(
        data.get("article_type", "Research Article"), "research-article"
    )

    root = Element("article")
    root.set("xml:lang", "en")
    root.set("xmlns:xlink", "http://www.w3.org/1999/xlink")
    root.set("xmlns:ali",   "http://www.niso.org/schemas/ali/1.0/")
    # xmlns:mml is no longer set manually — register_namespace() above makes
    # the serializer insert it itself, exactly once, only when the document
    # actually contains MathML content. Setting it here too would duplicate
    # the attribute on <article> and produce invalid XML.
    root.set("article-type", article_type)
    root.set("dtd-version",  "1.3")

    front = SubElement(root, "front")
    _build_journal_meta(front, data)
    _build_article_meta(front, data)

    body = SubElement(root, "body")
    _build_body(body, data)

    back = SubElement(root, "back")
    _build_back(back, data)

    pretty = _prettify(root)

    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<!DOCTYPE article PUBLIC "-//NLM//DTD JATS (Z39.96) Journal Publishing DTD v1.3 20210610//EN"'
        ' "https://jats.nlm.nih.gov/publishing/1.3/JATS-journalpublishing1-3.dtd">\n'
        + pretty
    )


# ---------------------------------------------------------------------------
# Figure filename helper (used by both XML generator and ZIP exporter)
# ---------------------------------------------------------------------------

def detect_image_ext(data_uri: str) -> str:
    """Return the real filename extension for a data: URI's actual image
    format, read from its declared MIME type — not assumed. The parser
    normalizes most converted figures (EMF/WMF charts, multi-panel
    composites built from grouped Word pictures) to PNG regardless of the
    original DOCX image format, so a filename/mime-subtype that always
    says "jpeg" no longer matches the real bytes for most figures.
    Declared-vs-actual image type mismatch is exactly what a strict JATS
    consumer (PMC, an OJS ingestion pipeline) rejects as corrupted, even
    though the bytes themselves are a perfectly valid image.
    Defaults to "jpeg" (the historical assumption) if undetectable."""
    if not data_uri or not data_uri.startswith("data:"):
        return "jpeg"
    header = data_uri.split(",", 1)[0]  # "data:image/png;base64"
    m = re.search(r"data:image/([a-zA-Z0-9.+-]+)", header)
    if not m:
        return "jpeg"
    sub = m.group(1).lower()
    if sub == "png":
        return "png"
    if sub == "gif":
        return "gif"
    return "jpeg"  # jpg/jpeg and anything unrecognized


def fig_filename(data: dict, fig_num: int, ext: str = "jpeg") -> str:
    """
    Return the canonical filename for figure N, e.g. 'Novel_Energy-1-1-g3.png'.
    Pattern mirrors Data.xml: {journal_slug}-{vol}-{issue}-g{N}.{ext}
    `ext` must be the figure's REAL image format (see detect_image_ext) —
    it has to match the actual bytes written to the export ZIP, or a
    strict JATS consumer will reject the file as corrupted.
    """
    journal  = re.sub(r"[^\w]", "_", data.get("journal_name", "NFP")).strip("_")
    vol      = str(data.get("volume")  or "1")
    issue    = str(data.get("issue")   or "1")
    return f"{journal}-{vol}-{issue}-g{fig_num}.{ext}"


def eq_filename(data: dict, eq_num: int) -> str:
    """Return the canonical filename for equation image N, e.g. 'Novel_Energy-1-1-e1.png'."""
    journal = re.sub(r"[^\w]", "_", data.get("journal_name", "NFP")).strip("_")
    vol     = str(data.get("volume") or "1")
    issue   = str(data.get("issue")  or "1")
    return f"{journal}-{vol}-{issue}-e{eq_num}.png"


# ---------------------------------------------------------------------------
# journal-meta
# ---------------------------------------------------------------------------

def _build_journal_meta(front: Element, data: dict):
    jm = SubElement(front, "journal-meta")

    jid = data.get("journal_name", "Novel Future Proceedings")
    _text(SubElement(jm, "journal-id", {"journal-id-type": "issn"}),
          data.get("issn_online") or data.get("issn_print") or "")

    jt = SubElement(jm, "journal-title-group")
    _text(SubElement(jt, "journal-title"), jid)
    _text(SubElement(jt, "abbrev-journal-title"), jid)   # mirrors Data.xml

    if data.get("issn_online"):
        _text(SubElement(jm, "issn", {"pub-type": "epub"}), data["issn_online"])
    if data.get("issn_print"):
        _text(SubElement(jm, "issn", {"pub-type": "ppub"}), data["issn_print"])

    pub = SubElement(jm, "publisher")
    _text(SubElement(pub, "publisher-name"), data.get("publisher_name", "Novel Future Publishers Inc."))
    _text(SubElement(pub, "publisher-loc"),  data.get("publisher_loc", "Canada"))


# ---------------------------------------------------------------------------
# article-meta
# ---------------------------------------------------------------------------

def _build_article_meta(front: Element, data: dict):
    am = SubElement(front, "article-meta")

    # DOI
    if data.get("doi"):
        _text(SubElement(am, "article-id", {"pub-id-type": "doi"}), data["doi"])

    # Categories
    cats = SubElement(am, "article-categories")
    sg   = SubElement(cats, "subj-group")
    _text(SubElement(sg, "subject"), data.get("article_type", "Research Article"))

    # Title
    tg = SubElement(am, "title-group")
    _mixed(SubElement(tg, "article-title"), data.get("title", "Untitled"))

    # Authors + affiliations
    authors = data.get("authors") or []
    if authors:
        _build_contribs(am, authors)

    # author-notes (corresponding authors)
    corresp_authors = [a for a in authors if a.get("corresponding")]
    if corresp_authors:
        an = SubElement(am, "author-notes")
        for i, a in enumerate(corresp_authors):
            corresp = SubElement(an, "corresp", {"id": f"cor-{i}"})
            full = f"{a.get('first_name','')} {a.get('last_name','')}".strip()
            aff  = a.get("affiliation", "")
            email = a.get("email", "")

            # Build corresp text: "Name, Affiliation"
            name_aff = ", ".join(filter(None, [full, aff]))
            if name_aff:
                corresp.text = f"{name_aff} "

            # Add email as proper JATS element (OJS expects this)
            if email:
                _text(SubElement(corresp, "email"), email)

    # Pub dates – matches Data.xml: one "pub" + one "collection"
    pub_year  = str(data.get("pub_date_year") or "")
    pub_month = str(data.get("pub_date_month") or "")
    pub_day   = str(data.get("pub_date_day")   or "")
    rec_date  = data.get("published_date") or data.get("received_date") or ""

    if pub_year:
        iso = f"{pub_year}"
        if pub_month: iso += f"-{pub_month}"
        if pub_day:   iso += f"-{pub_day}"
        pd = SubElement(am, "pub-date", {
            "publication-format": "electronic",
            "date-type": "pub",
            "iso-8601-date": iso,
        })
        if pub_day:   _text(SubElement(pd, "day"),   pub_day)
        if pub_month: _text(SubElement(pd, "month"), pub_month)
        _text(SubElement(pd, "year"), pub_year)

        # collection date = received/published (use same year if nothing else)
        col_iso = rec_date or pub_year
        col_pd  = SubElement(am, "pub-date", {
            "publication-format": "electronic",
            "date-type": "collection",
            "iso-8601-date": col_iso,
        })
        _text(SubElement(col_pd, "year"), col_iso[:4] if len(col_iso) >= 4 else col_iso)

    if data.get("volume"):
        _text(SubElement(am, "volume"), str(data["volume"]))
    if data.get("issue"):
        _text(SubElement(am, "issue"), str(data["issue"]))

    # History dates
    if data.get("received_date") or data.get("accepted_date"):
        hist = SubElement(am, "history")
        if data.get("received_date"):
            _date_element(hist, "received", data["received_date"])
        if data.get("accepted_date"):
            _date_element(hist, "accepted", data["accepted_date"])

    # Permissions — matches Data.xml structure exactly
    year_str = pub_year or "2026"
    perms = SubElement(am, "permissions")
    _text(SubElement(perms, "copyright-statement"), data.get("copyright_statement",
        f"© {year_str} The Author(s). Published by Novel Future Publishers Inc. "
        "This article is licensed under CC BY 4.0."))
    _text(SubElement(perms, "copyright-year"),   year_str)
    _text(SubElement(perms, "copyright-holder"), f"© {year_str} by the Author(s)")
    lic = SubElement(perms, "license", {
        "license-type": "open-access",
        "href": "https://creativecommons.org/licenses/by/4.0/",   # no xlink: prefix — matches Data.xml
    })
    _text(SubElement(lic, "license_ref"), "https://creativecommons.org/licenses/by/4.0/")
    _text(SubElement(lic, "license-p"),
          "This work is licensed under a Creative Commons Attribution 4.0 International License.")

    # Abstract
    if data.get("abstract"):
        abstract = SubElement(am, "abstract")
        _mixed(SubElement(abstract, "p"), data["abstract"])

    # Keywords
    if data.get("keywords"):
        kwg = SubElement(am, "kwd-group", {"kwd-group-type": "author-keywords"})
        for kw in data["keywords"]:
            _text(SubElement(kwg, "kwd"), kw)


def _build_contribs(am: Element, authors: list):
    """
    Build contrib-group with xref→aff links, then aff elements at article-meta
    level — matching Data.xml's structure exactly.
    """
    cg = SubElement(am, "contrib-group")

    # Build a unique-affiliation index (same text → same AFF-N id)
    aff_index: dict[str, int] = {}
    aff_counter = [0]

    def aff_id(text: str) -> str:
        if text not in aff_index:
            aff_counter[0] += 1
            aff_index[text] = aff_counter[0]
        return f"AFF-{aff_index[text]}"

    corresp_idx: dict[int, int] = {}  # author index → cor-N id
    corresp_counter = [0]

    for author_i, author in enumerate(authors):
        contrib = SubElement(cg, "contrib", {"contrib-type": "author"})

        name = SubElement(contrib, "name")
        _text(SubElement(name, "surname"),     author.get("last_name",  ""))
        _text(SubElement(name, "given-names"), author.get("first_name", ""))

        if author.get("orcid"):
            _text(SubElement(contrib, "contrib-id", {"contrib-id-type": "orcid"}),
                  author["orcid"])

        author_affs = _author_affs(author)

        # address (country + email) — mirrors Data.xml. <address> takes one
        # country, so an author with several affiliations gets the first's.
        addr = SubElement(contrib, "address")
        if author_affs:
            # Try to extract country from affiliation string (last comma-separated part)
            parts = [p.strip() for p in author_affs[0].split(",")]
            _text(SubElement(addr, "country"), parts[-1] if parts else "")
        if author.get("email"):
            _text(SubElement(addr, "email"), author["email"])

        # xref → affiliation(s) — one per affiliation, so an author
        # belonging to more than one institution links to all of them.
        for aff_text in author_affs:
            aid = aff_id(aff_text)
            SubElement(contrib, "xref", {"rid": aid, "ref-type": "aff"})

        # xref → corresp (for corresponding authors)
        if author.get("corresponding"):
            cor_n = corresp_counter[0]
            corresp_idx[author_i] = cor_n
            corresp_counter[0] += 1
            SubElement(contrib, "xref", {"ref-type": "corresp", "rid": f"cor-{cor_n}"})

    # Emit <aff> elements at article-meta level (after contrib-group)
    # sorted by their AFF-N id
    for aff_text, n in sorted(aff_index.items(), key=lambda x: x[1]):
        aff_el = SubElement(am, "aff", {"id": f"AFF-{n}"})
        # Try to parse "Department, Institution, City, Country"
        parts = [p.strip() for p in aff_text.split(",")]
        if len(parts) >= 2:
            _text(SubElement(aff_el, "institution"), parts[0])
            SubElement(aff_el, "institution-wrap")   # empty placeholder — mirrors Data.xml
            if len(parts) >= 3:
                _text(SubElement(aff_el, "addr-line"), ", ".join(parts[1:-1]))
            _text(SubElement(aff_el, "country"), parts[-1])
        else:
            aff_el.text = aff_text   # fallback: plain text


# ---------------------------------------------------------------------------
# body
# ---------------------------------------------------------------------------

def _build_body(body: Element, data: dict):
    sections    = data.get("sections", [])
    fig_counter = [0]   # globally consistent figure numbering
    eq_counter  = [0]   # globally consistent equation numbering

    for section in sections:
        sec = SubElement(body, "sec")
        sec_type = section.get("type", "Other")
        if sec_type and sec_type != "Other":
            sec.set("sec-type", sec_type.lower())

        if section.get("heading"):
            _mixed(SubElement(sec, "title"), section["heading"])

        _append_content_blocks(sec, section, data, fig_counter, eq_counter)

        for sub in section.get("subsections", []):
            subsec = SubElement(sec, "sec")
            if sub.get("heading"):
                _mixed(SubElement(subsec, "title"), sub["heading"])
            _append_content_blocks(subsec, sub, data, fig_counter, eq_counter)


def _append_content_blocks(parent: Element, sec: dict, data: dict,
                           fig_counter: list, eq_counter: list):
    """Write paragraphs, figures, equations, and tables from content-array or legacy body string."""
    content = sec.get("content")
    if content:
        # Tracks the normalized caption of the most recently emitted
        # figure/table, so a duplicate "Fig. N."/"Table N." restatement
        # paragraph right after it can be skipped — see the module-level
        # comment on _LEADING_FIG_LABEL_RE for why this exists.
        prev_caption_norm = None
        for block in content:
            btype = block.get("type")
            if btype == "paragraph":
                text = (block.get("text") or "").strip()
                if text:
                    delabeled = _LEADING_FIG_LABEL_RE.sub(
                        '', _LEADING_TABLE_LABEL_RE.sub('', text)
                    ).strip()
                    norm = _normalize_caption_for_match(delabeled)
                    if prev_caption_norm and len(norm) > 8 and norm == prev_caption_norm:
                        prev_caption_norm = None
                        continue
                    _mixed(SubElement(parent, "p"), text)
                prev_caption_norm = None
            elif btype == "figure":
                fig_counter[0] += 1
                _inline_fig(parent, block, data, fig_counter[0])
                caption = block.get("caption", "")
                prev_caption_norm = _normalize_caption_for_match(caption) if caption else None
            elif btype == "equation":
                eq_counter[0] += 1
                _inline_eq(parent, block, data, eq_counter[0])
                prev_caption_norm = None
            elif btype == "table":
                _inline_table(parent, block)
                # Mirror _inline_table's own caption != label guard, so we
                # only track a caption here if it was actually emitted there.
                label = block.get("label", "")
                caption = block.get("caption", label)
                prev_caption_norm = (
                    _normalize_caption_for_match(caption)
                    if caption and caption != label else None
                )
    elif sec.get("body"):
        for para_text in _split_paragraphs(sec["body"]):
            _mixed(SubElement(parent, "p"), para_text)


def _inline_fig(parent: Element, block: dict, data: dict, n: int):
    """
    Emit a JATS <fig> element.
    - id:      figure-N   (matches Data.xml pattern)
    - graphic: href = canonical filename (e.g. Novel_Energy-1-1-g3.jpeg)
               mimetype / mime-subtype attributes (no data URI in XML)
    The actual image bytes live in block['data_uri'] and are exported
    separately via the ZIP endpoint.
    """
    label   = block.get("label") or f"Figure {n}"
    caption = block.get("caption", "")
    ext     = detect_image_ext(block.get("data_uri", ""))
    fname   = fig_filename(data, n, ext)

    fig_el = SubElement(parent, "fig", {"id": f"figure-{n}"})
    _mixed(SubElement(fig_el, "label"), label)
    if caption:
        cap = SubElement(fig_el, "caption")
        _mixed(SubElement(cap, "p"), caption)
    SubElement(fig_el, "graphic", {
        "href":         fname,
        "mimetype":     "image",
        "mime-subtype": ext,
    })


def _inline_eq(parent: Element, block: dict, data: dict, n: int):
    """
    Emit a JATS <disp-formula> for a display equation.
    Includes MathML if available, with optional image fallback.
    """
    fname = eq_filename(data, n)
    eq_el = SubElement(parent, "disp-formula", {"id": f"E{n}"})

    # Try to include MathML if available
    mathml_str = block.get("mathml", "")
    if mathml_str:
        try:
            # Parse and insert MathML directly
            from xml.etree.ElementTree import fromstring as xml_fromstring
            mathml_elem = xml_fromstring(mathml_str)
            eq_el.append(mathml_elem)
        except Exception:
            # If MathML parsing fails, include as text
            eq_text = block.get("text", "")
            if eq_text:
                SubElement(eq_el, "label-alt").text = eq_text

    # Always include image as fallback
    SubElement(eq_el, "graphic", {
        "href":         fname,
        "mimetype":     "image",
        "mime-subtype": "png",
    })


def _inline_table(parent: Element, block: dict):
    """Emit a JATS <table-wrap> element inline in the body section."""
    label   = block.get("label", "")
    caption = block.get("caption", label)
    headers = block.get("headers", [])
    rows    = block.get("rows", [])

    tw = SubElement(parent, "table-wrap")
    if label:
        _mixed(SubElement(tw, "label"), label)
    if caption and caption != label:
        cap = SubElement(tw, "caption")
        _mixed(SubElement(cap, "p"), caption)
    if headers or rows:
        tbl = SubElement(tw, "table")
        if headers:
            thead = SubElement(tbl, "thead")
            tr = SubElement(thead, "tr")
            for h in headers:
                _mixed(SubElement(tr, "th"), h or "")
        if rows:
            tbody = SubElement(tbl, "tbody")
            for row in rows:
                tr = SubElement(tbody, "tr")
                for cell in row:
                    _mixed(SubElement(tr, "td"), cell or "")


# ---------------------------------------------------------------------------
# back (references only — figures are inline in body)
# ---------------------------------------------------------------------------

def _build_back(back: Element, data: dict):
    refs = data.get("references", [])
    if not refs:
        return

    rl = SubElement(back, "ref-list")
    _text(SubElement(rl, "title"), "References")

    for i, ref in enumerate(refs, 1):
        if isinstance(ref, dict):
            ref_text = ref.get("raw_text", "")
            doi      = ref.get("doi", "")
        else:
            ref_text, doi = ref, ""

        # Use BIBR-N id format to match Data.xml
        ref_el = SubElement(rl, "ref", {"id": f"BIBR-{i}"})
        mc = SubElement(ref_el, "mixed-citation", {"publication-type": "article-journal"})
        # Strip any DOI URL/bare-doi already appended by Vancouver formatter so we
        # don't duplicate it — the <ext-link> below is the single visible DOI link.
        display_text = re.sub(
            r'\s*https?://doi\.org/\S+', '', ref_text, flags=re.IGNORECASE
        ).strip()
        display_text = re.sub(
            r'\s*\bdoi:\s*10\.\S+', '', display_text, flags=re.IGNORECASE
        ).strip()
        _mixed(mc, display_text)
        # Google Scholar badge — always included so every ref is searchable
        from urllib.parse import quote as _quote
        gs_q  = _quote(display_text[:300])
        gs_el = SubElement(mc, "ext-link", {
            "ext-link-type": "uri",
            "href": f"https://scholar.google.com/scholar?q={gs_q}",
        })
        _text(gs_el, "[Google Scholar]")

        if doi:
            clean_doi = doi.strip()
            cr_el = SubElement(mc, "ext-link", {
                "ext-link-type": "uri",
                "href": f"https://doi.org/{clean_doi}",
            })
            _text(cr_el, "[CrossRef]")


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _date_element(parent: Element, date_type: str, date_str: str):
    el    = SubElement(parent, "date", {"date-type": date_type})
    parts = str(date_str).split("-")
    if len(parts) == 3:
        _text(SubElement(el, "day"),   parts[2])
        _text(SubElement(el, "month"), parts[1])
        _text(SubElement(el, "year"),  parts[0])
    else:
        _text(SubElement(el, "year"), str(date_str))


def _split_paragraphs(text: str) -> list:
    paras = [p.strip() for p in re.split(r"\n{2,}", text) if p.strip()]
    return paras if paras else [text]


def _text(el: Element, value: str) -> Element:
    el.text = str(value) if value else ""
    return el


# Citation marker pattern: [1], [1,2], [1, 2, 3], [1-3], [1–5]
_CITE_RE = re.compile(r'\[(\d[\d,;\s–—\-]*\d|\d)\]')
# A citation marker, then only comma/semicolon/space, then another marker.
_CITE_GAP_RE = re.compile(
    r'(\[(?:\d[\d,;\s–—\-]*\d|\d)\])[,;\s]+(?=\[(?:\d[\d,;\s–—\-]*\d|\d)\])'
)


_BOLD_RE   = re.compile(r'<(/?)strong>', re.IGNORECASE)
_ITALIC_RE = re.compile(r'<(/?)em>', re.IGNORECASE)


def _mixed(el: Element, text: str) -> Element:
    """
    Set element content as proper JATS XML mixed content:
      - <sub>…</sub> / <sup>…</sup> HTML tags from the parser
        → real XML <sub>/<sup> child elements
      - <strong>…</strong> / <em>…</em> tags from the Bold/Italic toolbar
        → real XML <bold>/<italic> child elements (JATS's tag names)
      - [N] / [N,M] / [N-M] citation markers
        → <xref ref-type="bibr" rid="BIBR-N"><sup>N</sup></xref>

    Falls back to plain text if the XML fragment cannot be parsed.
    """
    if not text:
        el.text = ""
        return el

    # 1. Rename HTML strong/em tags to their JATS equivalents bold/italic
    text = _ITALIC_RE.sub(r'<\1italic>', _BOLD_RE.sub(r'<\1bold>', text))

    # 2. Convert [N] / [N,M] citation markers to xref XML markup
    def _cite_to_xref(m):
        nums = re.findall(r'\d+', m.group(1))
        # Handle ranges like [1-3] → expand to 1,2,3
        raw = m.group(1)
        if re.search(r'[\-–—]', raw) and len(nums) == 2:
            try:
                nums = [str(n) for n in range(int(nums[0]), int(nums[1]) + 1)]
            except ValueError:
                pass
        return ''.join(
            f'<xref ref-type="bibr" rid="BIBR-{n}"><sup>{n}</sup></xref>'
            for n in nums
        )

    # Adjacent citations ("[3], [9], [10]" / "[3] [9]") render as one
    # unbroken run of reference links — the ", " / " " between them is
    # dropped, the way "[4,5]" (which expands to two touching xrefs) already
    # reads. Must run before the substitution, while the markers are still
    # plain text.
    text = _CITE_GAP_RE.sub(r'\1', text)
    marked = _CITE_RE.sub(_cite_to_xref, text)

    # 3. Ensure any bare & not already an entity is escaped for XML parsing
    safe = re.sub(r'&(?!(?:amp|lt|gt|quot|apos);)', '&amp;', marked)

    # 4. Parse as an XML fragment and copy children into el
    try:
        frag = fromstring(f'<r>{safe}</r>')
        el.text = frag.text
        for child in frag:
            el.append(child)
    except Exception:
        # Fallback: strip all markup and store as plain text
        el.text = re.sub(r'<[^>]+>', '', text)

    return el


# Elements whose children are inline markup mixed with text. Whitespace
# inserted between or inside them is real content in the rendered article
# (it is what turned "[3], [9]" into "[3] , [9] ,"), so they and everything
# under them are serialized exactly as built, never re-indented.
_INLINE_PARENTS = {
    "p", "title", "label", "article-title", "source", "td", "th", "kwd",
    "mixed-citation", "surname", "given-names", "collab", "attrib",
    "bold", "italic", "sub", "sup", "xref", "ext-link", "underline",
    "monospace", "sc", "named-content", "comment", "aff", "addr-line",
    "institution", "email", "abstract-title",
}


def _indent(el: Element, level: int = 0) -> None:
    """Pretty-print an element tree in place, indenting only containers that
    hold nothing but child elements."""
    children = list(el)
    if not children:
        return
    tag = el.tag.split('}')[-1]
    if (tag in _INLINE_PARENTS
            or (el.text and el.text.strip())
            or any(c.tail and c.tail.strip() for c in children)):
        return
    pad = "\n" + "  " * (level + 1)
    el.text = pad
    for c in children:
        _indent(c, level + 1)
        c.tail = pad
    children[-1].tail = "\n" + "  " * level


def _prettify(root: Element) -> str:
    _indent(root)
    return tostring(root, encoding="unicode", xml_declaration=False)
