"""Choices offered by the content forms (.github/ISSUE_TEMPLATE/), read from the site's own data.

Shared by build_forms.py (which writes the forms) and the handlers (add_paper.py, members.py, which read the
submitted issues), so that both always agree on the labels shown in the dropdowns and the slugs/tags they stand for.
"""
import os
import re
from pathlib import Path

import yaml

# IVL_SITE_ROOT: run on another copy of the site (used by tests)
ROOT = Path(os.environ.get("IVL_SITE_ROOT") or Path(__file__).resolve().parents[2])
BIB = ROOT / "_bibliography" / "papers.bib"
PREVIEW_DIR = ROOT / "assets" / "img" / "publication_preview"
FORMS_DIR = ROOT / ".github" / "ISSUE_TEMPLATE"

# Labels of the "Add a paper" form fields: the issue body has one "### <label>" section per field.
PAPER_FIELDS = {
    "bibtex": "BibTeX entry",
    "topics": "Research topics",
    "projects": "Projects",
    "doi": "DOI",
    "project_page": "Project page",
    "code": "Code",
    "dataset": "Dataset",
    "arxiv": "arXiv",
    "video": "Video",
    "abbr": "Venue abbreviation",
    "thumbnail": "Thumbnail",
    "preprint": "Preprint",
}
PREPRINT_OPTION = "This paper is a preprint and will stay one (it will not be published in a journal or conference)"
PAPER_LABEL = "add-paper"

PEOPLE_DIR = ROOT / "_people"
PHOTO_DIR = ROOT / "assets" / "img" / "ivl" / "people"
PAST_MEMBERS = ROOT / "_data" / "past_members.yml"
REDIRECTS = ROOT / "_data" / "redirects.yml"

# Member forms. Each form has one field whose label no other form uses: the bot recognises the form by it.
ADD_MEMBER_LABEL, EDIT_MEMBER_LABEL, FORMER_MEMBER_LABEL = "add-member", "edit-member", "former-member"
REORDER_LABEL = "reorder-members"
MEMBER_FIELDS = {
    "name": "Full name",              # add form only
    "member": "Member to edit",       # edit form only
    "leaving": "Member who left",     # former-member form only
    "order": "Team page order",       # reorder form only
    "position": "Position",
    "after": "Show after",
    "email": "Email",
    "office": "Office",
    "phone": "Phone",
    "photo": "Photo",
    "bio": "Bio",
    "teaching": "Teaching",
    "roles": "Roles held",
    "period": "Period",
    "confirm": "Confirmation",
}
TOP_OPTION = "At the top"  # first choice of the "Show after" dropdown
CONFIRM_OPTION = "Remove this member's page from the site and list them under Former members"
# Positions, highest first: the Team page lists members in this order (then by seniority, i.e. who came first).
POSITIONS = [
    "Full Professor and Lab Director",
    "Full Professor",
    "Associate Professor",
    "Assistant Professor",
    "Postdoctoral Fellow",
    "Research Fellow",
    "PhD Student",
    "Research Assistant",
]
# Profile links: (form field label = link title, icon). Icons: Font Awesome / Academicons, both self-hosted.
LINK_TYPES = [
    ("Personal Website", "fa-solid fa-globe"),
    ("Google Scholar", "fa-brands fa-google-scholar"),
    ("ORCID", "fa-brands fa-orcid"),
    ("Scopus", "ai ai-scopus"),
    ("ResearchGate", "fa-brands fa-researchgate"),
    ("GitHub", "fa-brands fa-github"),
    ("LinkedIn", "fa-brands fa-linkedin"),
]


def _label(text):
    """Dropdown answers arrive comma-separated, so option labels must not contain commas."""
    return re.sub(r"\s+", " ", str(text).replace(",", "")).strip()


def front_matter(path):
    text = path.read_text(encoding="utf-8")
    m = re.match(r"---\s*\n(.*?)\n---", text, re.S)
    return yaml.safe_load(m.group(1)) or {} if m else {}


def topic_options():
    """[(label, area slug, topic slug or None)] from _data/research_areas.yml."""
    areas = yaml.safe_load((ROOT / "_data" / "research_areas.yml").read_text(encoding="utf-8"))
    options = []
    for area in areas:
        short = area.get("short") or area["title"]
        for topic in area.get("topics", []):
            options.append((_label(f"{short}: {topic['name']}"), area["slug"], topic["slug"]))
        options.append((_label(f"{short}: other (no specific topic)"), area["slug"], None))
    return options


def project_options():
    """[(label, publication_tag)]: funded projects (_projects/) first, then the research project pages (_activities/)."""
    funded, pages = [], []
    for path in sorted((ROOT / "_projects").glob("*.md")):
        fm = front_matter(path)
        if fm.get("publication_tag"):
            name = str(fm.get("title", path.stem)).split(" – ")[0]
            funded.append((_label(f"{name} (funded project)"), fm["publication_tag"]))
    for path in sorted((ROOT / "_activities").glob("*.html")):
        fm = front_matter(path)
        if fm.get("publication_tag") and fm.get("published", True) is not False:
            pages.append((_label(fm.get("title", path.stem)), fm["publication_tag"]))
    pages.sort(key=lambda option: option[0].lower())
    return funded + pages


def split_front_matter(text):
    """'---\n<yaml>---\n<body>' -> (yaml text, body); (None, text) without front matter."""
    m = re.match(r"---[ \t]*\n(.*?\n)---[ \t]*\n?", text, re.S)
    return (m.group(1), text[m.end():]) if m else (None, text)


def member_options():
    """[(label, slug)] of the current members (_people/), in Team page order. Labels are the names."""
    members = []
    for path in PEOPLE_DIR.glob("*.md"):
        fm = front_matter(path)
        members.append((fm.get("order", 999), _label(fm.get("name") or fm.get("title") or path.stem), path.stem))
    return [(label, slug) for _order, label, slug in sorted(members)]
