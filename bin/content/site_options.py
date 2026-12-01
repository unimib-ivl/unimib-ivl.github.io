"""Choices offered by the content forms (.github/ISSUE_TEMPLATE/), read from the site's own data.

Shared by build_forms.py (which writes the forms) and add_paper.py (which reads the submitted issues), so that
both always agree on the labels shown in the dropdowns and the slugs/tags they stand for.
"""
import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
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
