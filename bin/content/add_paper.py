#!/usr/bin/env python3
"""The "Add a paper" form (.github/ISSUE_TEMPLATE/add-paper.yml): handler used by process_issue.py (see common.py).

Turns the submission into an entry of _bibliography/papers.bib, in the file's style and year order, plus an optional
WebP thumbnail in assets/img/publication_preview/. Refuses duplicates (same DOI or title) and preprints (unless the
paper will stay one).
"""
import io
import re
import sys
import unicodedata
from pathlib import Path

import bibtexparser
from bibtexparser.bparser import BibTexParser
from PIL import Image

from common import URL_RE, Change, attachment, checked, download, has_transparency, issue_sections, open_image, unfence
from site_options import BIB, PAPER_FIELDS, PAPER_LABEL, PREPRINT_OPTION, PREVIEW_DIR, project_options, topic_options

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from add_venue_abbr import CONFERENCES, JOURNALS, abbreviate  # noqa: E402

# Fields of pasted BibTeX that are not kept: export noise, and the site's own fields (set from the form).
DROPPED_FIELDS = {
    "abstract", "keywords", "file", "timestamp", "biburl", "bibsource", "urldate", "langid", "language", "copyright",
    "annote", "annotation", "owner", "date-added", "date-modified", "mendeley-groups", "eprinttype",
    "areas", "topics", "projects", "projectref", "preview", "bibtex_show", "abbr", "selected", "pdf", "html", "supp",
    "project_page", "code", "dataset", "video", "slides", "poster", "blog", "web", "website",
}
CATEGORIES = {
    "article": "Journal Articles",
    "inproceedings": "Conference Papers",
    "conference": "Conference Papers",
    "incollection": "Book Chapter",
    "inbook": "Book Chapter",
    "book": "Books, Special Issues, and Proceedings",
    "proceedings": "Books, Special Issues, and Proceedings",
    "collection": "Books, Special Issues, and Proceedings",
    "patent": "Patents",
}
KNOWN_TYPES = set(CATEGORIES) | {"misc", "techreport", "phdthesis", "mastersthesis", "unpublished", "online"}
FIELD_ORDER = ["title", "author", "journal", "booktitle", "editor", "volume", "number", "pages", "year", "month",
               "publisher", "organization", "institution", "school", "address", "series", "edition", "chapter",
               "howpublished", "type", "isbn", "issn", "doi", "url", "note", "arxiv"]
KEY_STOPWORDS = {"a", "an", "the", "on", "of", "in", "for", "to", "and", "at", "by", "with", "from"}
DOI_RE = re.compile(r"^10\.\d{4,9}/[^\s{}\"<>\\]+$")
ARXIV_ID_RE = re.compile(r"^(\d{4}\.\d{4,5}|[a-z-]+(\.[A-Z]{2})?/\d{7})(v\d+)?$")
THUMB_BOX = (600, 600)  # thumbnails are shown about 200 px wide and cannot be enlarged


# ---------------------------------------------------------------------------------------------- reading the issue

def answer(sections, key):
    return sections.get(PAPER_FIELDS[key], "").strip()


def plain(text):
    """BibTeX/LaTeX value -> plain text (for titles in messages and for citation keys)."""
    text = re.sub(r"\\[`'^\"~=.]\s*", "", text)          # accents: {\'e} -> {e}
    text = re.sub(r"\\(?:[a-zA-Z]+)\s*", "", text)       # other commands
    return re.sub(r"\s+", " ", text.replace("{", "").replace("}", "")).strip()


def ascii_word(text):
    return re.sub(r"[^a-z0-9]", "", unicodedata.normalize("NFKD", plain(text)).encode("ascii", "ignore").decode().lower())


def braces_balanced(value):
    depth = 0
    for char in value:
        depth += {"{": 1, "}": -1}.get(char, 0)
        if depth < 0:
            return False
    return depth == 0


def parse_bibtex(text):
    parser = BibTexParser(common_strings=True, interpolate_strings=True, ignore_nonstandard_types=False)
    parser.homogenize_fields = False
    return bibtexparser.loads(text, parser=parser).entries


def norm_doi(value):
    value = re.sub(r"^\s*(?:https?://(?:dx\.)?doi\.org/|doi:\s*)", "", value or "", flags=re.I).strip()
    return value.rstrip(".")


def norm_title(value):
    return ascii_word(value)


def norm_venue(value):
    return re.sub(r"[^a-z0-9]", "", plain(value or "").lower())


def read_form(body):
    """Check the form answers that do not depend on papers.bib. Returns (form dict, errors, warnings)."""
    sections = issue_sections(body)
    errors, warnings = [], []
    form = {}

    raw = unfence(answer(sections, "bibtex"))
    entry = None
    if not raw:
        errors.append("The **BibTeX entry** is empty: paste the BibTeX of the paper.")
    elif "{%" in raw or "%}" in raw:
        errors.append("The **BibTeX entry** contains `{%` or `%}`, which the site cannot use: remove them.")
    else:
        try:
            entries = parse_bibtex(raw)
        except Exception as exc:  # pyparsing errors and friends
            entries, parse_error = [], exc
        else:
            parse_error = None
        if len(entries) > 1:
            errors.append(f"The **BibTeX entry** contains {len(entries)} entries: submit one paper per form.")
        elif not entries:
            detail = f" ({parse_error})" if parse_error else ""
            errors.append(
                "The **BibTeX entry** could not be read" + detail + ". It should look like "
                "`@article{key, title = {...}, author = {...}, ...}`: check that braces `{ }` are balanced."
            )
        else:
            entry = entries[0]
    if entry is not None:
        kind = entry.get("ENTRYTYPE", "").lower()
        fields = {}
        for name, value in entry.items():
            if name in ("ENTRYTYPE", "ID"):
                continue
            name = name.lower().strip()
            value = re.sub(r"\s+", " ", str(value)).strip()
            if name in DROPPED_FIELDS or not value:
                continue
            if not braces_balanced(value):
                errors.append(f"The BibTeX field `{name}` has unbalanced braces `{{ }}`.")
            fields[name] = value
        if kind not in KNOWN_TYPES:
            errors.append(f"Unknown BibTeX entry type `@{kind}`: use @article, @inproceedings, @incollection, @book, ...")
        for required in ("title", "author", "year"):
            if not fields.get(required):
                errors.append(f"The BibTeX entry has no `{required}`.")
        year = re.search(r"\b(19|20)\d{2}\b", fields.get("year", ""))
        if fields.get("year") and not year:
            errors.append(f"The BibTeX `year` ({fields['year']}) is not a year.")
        # arXiv exports: eprint + archivePrefix -> the site's arxiv field
        if fields.get("archiveprefix", "").lower() == "arxiv" and fields.get("eprint"):
            fields["arxiv"] = fields.pop("eprint")
            fields.pop("archiveprefix", None)
            fields.pop("primaryclass", None)
        if fields.get("doi"):
            fields["doi"] = norm_doi(fields["doi"])
        if "doi.org/" in fields.get("url", ""):
            fields.pop("url")  # same as the DOI button
        form.update(kind=kind, fields=fields, year=int(year.group(0)) if year else None)

    # Research topics -> areas + topics
    topic_map = {label: (area, topic) for label, area, topic in topic_options()}
    areas, topics = [], []
    for label in filter(None, (s.strip() for s in answer(sections, "topics").split(", "))):
        if label not in topic_map:
            errors.append(f"Unknown research topic \"{label}\" (the form has changed since): choose the topics again.")
            continue
        area, topic = topic_map[label]
        if area not in areas:
            areas.append(area)
        if topic and topic not in topics:
            topics.append(topic)
    if not areas:
        warnings.append("No research topic chosen: the paper will not appear in the topic filters of the Publications page.")
    form.update(areas=areas, topics=topics)

    project_map = dict(project_options())
    projects = []
    for label in filter(None, (s.strip() for s in answer(sections, "projects").split(", "))):
        if label not in project_map:
            errors.append(f"Unknown project \"{label}\" (the form has changed since): choose the projects again.")
        elif project_map[label] not in projects:
            projects.append(project_map[label])
    form["projects"] = projects

    links = {}
    doi = norm_doi(answer(sections, "doi"))
    if doi:
        if DOI_RE.match(doi):
            links["doi"] = doi
        else:
            errors.append(f"**DOI**: `{doi}` is not a DOI (it should look like `10.1109/CVPR.2026.01234`).")
    for key in ("project_page", "code", "dataset", "video"):
        value = answer(sections, key)
        if value:
            if URL_RE.match(value):
                links[key] = value
            else:
                errors.append(f"**{PAPER_FIELDS[key]}**: `{value}` is not a web address (it must start with https://).")
    arxiv = answer(sections, "arxiv")
    if arxiv:
        m = re.match(r"^https?://(?:www\.)?arxiv\.org/(?:abs|pdf)/(.+?)(?:\.pdf)?/?$", arxiv)
        arxiv_id = m.group(1) if m else arxiv
        if ARXIV_ID_RE.match(arxiv_id):
            links["arxiv"] = arxiv_id
        else:
            errors.append(f"**arXiv**: `{arxiv}` is not an arXiv address such as https://arxiv.org/abs/2501.01234.")
    form["links"] = links

    abbr = answer(sections, "abbr")
    if abbr and (len(abbr) > 30 or re.search(r"[{}\\%<>]", abbr)):
        errors.append("**Venue abbreviation**: use a short name such as CVPR, without special characters.")
        abbr = ""
    form["abbr"] = abbr

    form["stays_preprint"] = checked(answer(sections, "preprint"), PREPRINT_OPTION)

    form["thumbnail"] = None
    url = attachment(answer(sections, "thumbnail"), "Thumbnail", errors)
    if url:
        try:
            form["thumbnail"] = make_thumbnail(download(url))
        except ValueError as exc:
            errors.append(f"**Thumbnail**: {exc}")
    return form, errors, warnings


def make_thumbnail(data):
    """Image bytes -> (WebP bytes, width, height): at most 600x600 px, metadata stripped."""
    image = open_image(data)
    image = image.convert("RGBA" if has_transparency(image) else "RGB")
    image.thumbnail(THUMB_BOX, Image.Resampling.LANCZOS)
    out = io.BytesIO()
    image.save(out, "WEBP", quality=85, method=6)
    return out.getvalue(), image.width, image.height


# ------------------------------------------------------------------------------------------- building the entry

def existing_entries(bib_text):
    body = re.sub(r"^---\s*\n.*?\n---\s*\n", "", bib_text, count=1, flags=re.S)
    return parse_bibtex(body)


def guess_abbr(kind, fields, existing):
    venue = fields.get("journal") if kind == "article" else fields.get("booktitle")
    if not venue:
        return ""
    counts = {}
    for other in existing:
        other_venue = other.get("journal") or other.get("booktitle")
        if other.get("abbr") and norm_venue(other_venue) == norm_venue(venue):
            counts[other["abbr"]] = counts.get(other["abbr"], 0) + 1
    if counts:
        return max(counts, key=counts.get)
    return abbreviate(venue, JOURNALS if kind == "article" else CONFERENCES) or ""


def citation_key(fields, keys):
    authors = re.split(r"\s+and\s+", fields["author"].strip())
    first = authors[0]
    last = first.split(",")[0] if "," in first else first.split()[-1]
    words = [ascii_word(word) for word in plain(fields["title"]).split()]
    word = next((w for w in words if w and w not in KEY_STOPWORDS), "paper")
    base = (ascii_word(last) or "paper") + re.search(r"\d{4}", fields["year"]).group(0) + word
    key, suffix = base, ord("a")
    while key in keys:
        key, suffix = base + chr(suffix), suffix + 1
    return key


def is_preprint(kind, fields):
    venue = " ".join(fields.get(name, "") for name in ("journal", "booktitle", "howpublished", "publisher")).lower()
    if kind == "unpublished" or re.search(r"arxiv|corr\b|preprint|biorxiv|medrxiv|ssrn|techrxiv|research square", venue):
        return True
    return kind in ("misc", "online") and bool(fields.get("arxiv")) and not fields.get("doi")


def build_entry(form, bib_text):
    """-> (new papers.bib text, key, entry text, errors, warnings)."""
    errors, warnings = [], []
    kind, fields = form["kind"], dict(form["fields"])
    existing = existing_entries(bib_text)

    fields.update({k: v for k, v in form["links"].items() if k in ("doi", "arxiv")})
    doi = fields.get("doi", "").lower()
    title = norm_title(fields["title"])
    for other in existing:
        same_doi = doi and norm_doi(other.get("doi", "")).lower() == doi
        if same_doi or norm_title(other.get("title", "")) == title:
            errors.append(
                f"This paper is already on the site (entry `{other['ID']}`, same {'DOI' if same_doi else 'title'}). "
                "To change an existing paper, ask a maintainer."
            )
            break
    if is_preprint(kind, fields) and not form["stays_preprint"]:
        errors.append(
            "This looks like a preprint (arXiv or similar). The site lists only published or accepted papers: submit "
            "it again when it is published, with the BibTeX of the published version. If it will stay a preprint, "
            "tick the **Preprint** box."
        )
    if errors:
        return None, None, None, errors, warnings

    key = citation_key(fields, {other["ID"] for other in existing})
    abbr = form["abbr"] or guess_abbr(kind, fields, existing)
    if not abbr and kind in ("article", "inproceedings", "conference"):
        warnings.append(
            "No short venue name found, so the illustration has no venue badge. Add one in **Venue abbreviation** "
            "if you like (edit the issue before it is published, or ask a maintainer)."
        )

    ordered = []
    if form["projects"]:
        ordered.append(("projects", ", ".join(form["projects"])))
    if abbr:
        ordered.append(("abbr", abbr))
    if form["areas"]:
        ordered.append(("areas", ", ".join(form["areas"])))
    if form["topics"]:
        ordered.append(("topics", ", ".join(form["topics"])))
    ordered.append(("bibtex_show", "true"))
    for name in FIELD_ORDER:
        if name in fields:
            ordered.append((name, fields.pop(name)))
    ordered += sorted(fields.items())
    ordered += [(k, v) for k, v in form["links"].items() if k not in ("doi", "arxiv")]
    if form["thumbnail"]:
        ordered.append(("preview", f"{key}.webp"))

    category = CATEGORIES.get(kind, "Other Publications")
    entry = f"% IVL category: {category}\n@{kind}{{{key},\n"
    entry += ",\n".join(f"  {name} = {{{value}}}" for name, value in ordered) + "\n}\n"
    return insert_entry(bib_text, entry, form["year"]), key, entry, errors, warnings


def insert_entry(bib_text, entry, year):
    """Insert before the first entry of the same year or older (the file is sorted newest first)."""
    for m in re.finditer(r"^(?:% IVL category:[^\n]*\n)?@\w+\s*\{[^,]*,(?P<body>.*?)(?=^(?:% IVL category|@)|\Z)",
                         bib_text, re.M | re.S):
        found = re.search(r"(?im)^\s*year\s*=\s*[{\"]?\s*(\d{4})", m.group("body"))
        if found and int(found.group(1)) <= year:
            return bib_text[:m.start()] + entry + "\n" + bib_text[m.start():]
    return bib_text.rstrip("\n") + "\n\n" + entry


def entry_block(entry, thumbnail):
    text = f"<details><summary>Entry for <code>_bibliography/papers.bib</code></summary>\n\n```bibtex\n{entry}```\n"
    if thumbnail:
        _data, width, height = thumbnail
        text += f"\nThumbnail: converted to WebP, {width}×{height} px.\n"
    return text + "</details>"


class PaperForm:
    name, label, key_field = "Add a paper", PAPER_LABEL, PAPER_FIELDS["bibtex"]

    def prepare(self, body):
        return read_form(body)

    def build(self, form):
        new_bib, key, entry, errors, warnings = build_entry(form, BIB.read_text(encoding="utf-8"))
        change = Change(title="Add paper: " + plain(form["fields"]["title"]), errors=errors, warnings=warnings)
        if errors:
            return change
        change.files[BIB] = new_bib
        if form["thumbnail"]:
            change.files[PREVIEW_DIR / f"{key}.webp"] = form["thumbnail"][0]
        change.summary = entry_block(entry, form["thumbnail"])
        change.url_path = f"/publications/#{key}"
        return change
