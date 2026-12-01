#!/usr/bin/env python3
"""Process an "Add a paper" issue (.github/ISSUE_TEMPLATE/add-paper.yml); run by .github/workflows/add-paper.yml.

Reads the issue from the GitHub event, checks the submission and turns it into an entry of _bibliography/papers.bib
(plus a WebP thumbnail in assets/img/publication_preview/). The bot then replies on the issue:
  - problems found                  -> comment listing them, label "needs-changes"; editing the issue checks it again
  - submitted by a lab member       -> commit to main, start the "Deploy site" workflow, comment, close the issue
    (author is owner / member of the organization / collaborator), or approved by a maintainer (label "approved")
  - anyone else                     -> comment with the generated entry, waiting for a maintainer to add "approved"

The issue text is untrusted: it is only read from the event file, values are checked before they are written, and
images are downloaded only from GitHub's attachment addresses.

Local test (no GitHub calls, no git):
    python3 bin/content/add_paper.py --event event.json --dry-run   # print the reply and the entry
    python3 bin/content/add_paper.py --event event.json --write     # also write papers.bib and the thumbnail
"""
import argparse
import io
import json
import os
import re
import subprocess
import sys
import unicodedata
import urllib.error
import urllib.request
from pathlib import Path

import bibtexparser
from bibtexparser.bparser import BibTexParser
from PIL import Image, ImageOps

from site_options import (BIB, PAPER_FIELDS, PAPER_LABEL, PREPRINT_OPTION, PREVIEW_DIR, ROOT, project_options,
                          topic_options)

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from add_venue_abbr import CONFERENCES, JOURNALS, abbreviate  # noqa: E402

APPROVED_LABEL = "approved"
NEEDS_CHANGES_LABEL = "needs-changes"
LABELS = {
    PAPER_LABEL: ("1d76db", "Submitted with the Add a paper form"),
    APPROVED_LABEL: ("0e8a16", "Approved by a maintainer: the bot publishes the submission"),
    NEEDS_CHANGES_LABEL: ("d93f0b", "The bot found problems in the submission"),
}
TRUSTED = {"OWNER", "MEMBER", "COLLABORATOR"}
MARKER = "<!-- ivl-bot:add-paper -->"
BOT_NAME, BOT_EMAIL = "github-actions[bot]", "41898282+github-actions[bot]@users.noreply.github.com"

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
URL_RE = re.compile(r"^https?://[^\s{}\"<>\\]+$")
DOI_RE = re.compile(r"^10\.\d{4,9}/[^\s{}\"<>\\]+$")
ARXIV_ID_RE = re.compile(r"^(\d{4}\.\d{4,5}|[a-z-]+(\.[A-Z]{2})?/\d{7})(v\d+)?$")
ATTACHMENT_RE = re.compile(
    r"https://(?:github\.com/user-attachments/assets/[A-Za-z0-9-]+|user-images\.githubusercontent\.com/[\w./-]+)"
)
MAX_IMAGE_BYTES = 20 * 1024 * 1024
THUMB_BOX = (600, 600)  # thumbnails are shown about 200 px wide and cannot be enlarged


# ---------------------------------------------------------------------------------------------- reading the issue

def issue_sections(body):
    """Issue form body -> {field label: answer}; "_No response_" is an empty answer."""
    parts = re.split(r"^### (.+?)[ \t]*$", (body or "").replace("\r\n", "\n"), flags=re.M)
    sections = {}
    for label, value in zip(parts[1::2], parts[2::2]):
        value = value.strip()
        sections[label.strip()] = "" if value == "_No response_" else value
    return sections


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

    raw = answer(sections, "bibtex")
    fenced = re.search(r"```[^\n]*\n(.*?)\n?```", raw, re.S)
    raw = (fenced.group(1) if fenced else raw).strip()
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

    form["stays_preprint"] = bool(re.search(r"- \[[xX]\] " + re.escape(PREPRINT_OPTION), answer(sections, "preprint")))

    thumb_text = answer(sections, "thumbnail")
    urls = ATTACHMENT_RE.findall(thumb_text)
    form["thumbnail"] = None
    if thumb_text and not urls:
        errors.append("**Thumbnail**: no image found. Drag the image file into the Thumbnail box (do not paste a link).")
    elif len(urls) > 1:
        errors.append("**Thumbnail**: more than one image. Keep only one.")
    elif urls:
        try:
            form["thumbnail"] = make_thumbnail(download(urls[0]))
        except ValueError as exc:
            errors.append(f"**Thumbnail**: {exc}")
    return form, errors, warnings


def download(url):
    request = urllib.request.Request(url, headers={"User-Agent": "ivl-website-bot"})
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            data = response.read(MAX_IMAGE_BYTES + 1)
    except (urllib.error.URLError, TimeoutError) as exc:
        raise ValueError(f"the image could not be downloaded ({exc}).") from exc
    if len(data) > MAX_IMAGE_BYTES:
        raise ValueError("the image is larger than 20 MB.")
    return data


def make_thumbnail(data):
    """Image bytes -> (WebP bytes, width, height): at most 600x600 px, metadata stripped."""
    Image.MAX_IMAGE_PIXELS = 60_000_000
    try:
        image = Image.open(io.BytesIO(data))
        if image.format not in ("PNG", "JPEG", "WEBP", "GIF"):
            raise ValueError(f"{image.format} images are not accepted: use PNG, JPEG, WebP or GIF.")
        image.seek(0)
        image.load()
    except (OSError, Image.DecompressionBombError, SyntaxError) as exc:
        raise ValueError(f"the file is not an image that can be read ({exc}).") from exc
    image = ImageOps.exif_transpose(image)
    transparent = image.mode in ("RGBA", "LA", "PA") or (image.mode == "P" and "transparency" in image.info)
    image = image.convert("RGBA" if transparent else "RGB")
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


# --------------------------------------------------------------------------------------------------- GitHub side

class GitHub:
    def __init__(self, repo, token, api="https://api.github.com"):
        self.repo, self.token, self.api = repo, token, api.rstrip("/")

    def call(self, method, path, data=None, ok=(200, 201, 204)):
        url = path if path.startswith("http") else f"{self.api}/repos/{self.repo}/{path}"
        request = urllib.request.Request(url, method=method, data=None if data is None else json.dumps(data).encode())
        request.add_header("Authorization", f"Bearer {self.token}")
        request.add_header("Accept", "application/vnd.github+json")
        request.add_header("X-GitHub-Api-Version", "2022-11-28")
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                text = response.read().decode()
                return json.loads(text) if text else None
        except urllib.error.HTTPError as exc:
            if exc.code in ok:
                return None
            raise RuntimeError(f"{method} {path}: HTTP {exc.code} {exc.read().decode()[:300]}") from exc

    def try_call(self, *args, **kwargs):
        try:
            return self.call(*args, **kwargs)
        except RuntimeError as exc:
            print("warning:", exc, file=sys.stderr)
            return None

    def ensure_labels(self):
        for name, (color, description) in LABELS.items():
            self.try_call("POST", "labels", {"name": name, "color": color, "description": description}, ok=(422,))

    def upsert_comment(self, number, text):
        body = f"{MARKER}\n{text}"
        for comment in self.call("GET", f"issues/{number}/comments?per_page=100") or []:
            if MARKER in (comment.get("body") or "") and comment["user"]["type"] == "Bot":
                self.call("PATCH", f"issues/comments/{comment['id']}", {"body": body})
                return
        self.call("POST", f"issues/{number}/comments", {"body": body})

    def site_url(self):
        pages = self.try_call("GET", "pages")
        return (pages or {}).get("html_url", "").rstrip("/")


def git(*args, check=True):
    result = subprocess.run(["git", *args], cwd=ROOT, text=True, capture_output=True)
    if check and result.returncode:
        raise RuntimeError(f"git {' '.join(args)} failed: {result.stderr.strip()}")
    return result


def write_files(form, new_bib, key):
    BIB.write_text(new_bib, encoding="utf-8")
    paths = [BIB]
    if form["thumbnail"]:
        path = PREVIEW_DIR / f"{key}.webp"
        path.write_bytes(form["thumbnail"][0])
        paths.append(path)
    return paths


def publish(form, issue):
    """Commit the new entry to main (retrying on top of newer commits). -> (key, entry, commit sha)."""
    title = plain(form["fields"]["title"])
    user = issue["user"]
    message = f"Add paper: {title} (#{issue['number']})\n\nSubmitted with the Add a paper form: {issue['html_url']}\n"
    if user.get("type") != "Bot":
        message += f"\nCo-authored-by: {user['login']} <{user['id']}+{user['login']}@users.noreply.github.com>\n"
    git("config", "user.name", BOT_NAME)
    git("config", "user.email", BOT_EMAIL)
    for _attempt in range(3):
        git("fetch", "origin", "main")
        git("reset", "--hard", "origin/main")
        new_bib, key, entry, errors, _warnings = build_entry(form, BIB.read_text(encoding="utf-8"))
        if errors:
            raise ValueError("\n".join(errors))
        paths = write_files(form, new_bib, key)
        git("add", *[str(p.relative_to(ROOT)) for p in paths])
        subprocess.run(["git", "commit", "-q", "-F", "-"], cwd=ROOT, input=message, text=True, check=True)
        if git("push", "origin", "HEAD:main", check=False).returncode == 0:
            return key, entry, git("rev-parse", "HEAD").stdout.strip()
    raise RuntimeError("could not push to main (it kept changing); run the workflow again")


def bullet_list(items):
    return "\n".join(f"- {item}" for item in items)


def entry_block(entry, form):
    text = f"<details><summary>Entry for <code>_bibliography/papers.bib</code></summary>\n\n```bibtex\n{entry}```\n"
    if form["thumbnail"]:
        _data, width, height = form["thumbnail"]
        text += f"\nThumbnail: converted to WebP, {width}×{height} px.\n"
    return text + "</details>"


def main():
    args = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    args.add_argument("--event", default=os.environ.get("GITHUB_EVENT_PATH"), help="GitHub event JSON file")
    args.add_argument("--dry-run", action="store_true", help="no GitHub calls, no git, no files written")
    args.add_argument("--write", action="store_true", help="like --dry-run, but write papers.bib and the thumbnail")
    opts = args.parse_args()
    local = opts.dry_run or opts.write
    event = json.loads(Path(opts.event).read_text(encoding="utf-8"))
    action, issue, sender = event["action"], event["issue"], event["sender"]["login"]

    if action == "labeled" and event.get("label", {}).get("name") != APPROVED_LABEL:
        print("Label other than 'approved': nothing to do.")
        return
    gh = None
    if not local:
        gh = GitHub(os.environ["GITHUB_REPOSITORY"], os.environ["GITHUB_TOKEN"], os.environ.get("GITHUB_API_URL", ""))
        gh.ensure_labels()
        issue = gh.call("GET", f"issues/{issue['number']}")  # current state: an earlier run may have closed it
    if issue["state"] != "open":
        print("Issue closed: nothing to do.")
        return
    number = issue["number"]
    labels = {label["name"] for label in issue.get("labels", [])}
    trusted = issue.get("author_association") in TRUSTED
    approved = APPROVED_LABEL in labels
    notes = []
    if action == "edited" and approved and not trusted and sender == issue["user"]["login"]:
        approved = False
        notes.append("The submission was edited after it was approved, so a maintainer must approve it again.")
        if gh:
            gh.try_call("DELETE", f"issues/{number}/labels/{APPROVED_LABEL}", ok=(404,))
    if gh and PAPER_LABEL not in labels:
        gh.try_call("POST", f"issues/{number}/labels", {"labels": [PAPER_LABEL]})

    form, errors, warnings = read_form(issue.get("body"))
    new_bib = key = entry = None
    if not errors:
        new_bib, key, entry, more_errors, more_warnings = build_entry(form, BIB.read_text(encoding="utf-8"))
        errors += more_errors
        warnings += more_warnings

    def reply(text):
        if gh:
            gh.upsert_comment(number, text)
        else:
            print(text)

    if errors:
        reply("### Some things need fixing\n\n" + bullet_list(errors)
              + "\n\nEdit this issue (**···** → **Edit** on the first message) to fix them: it is checked again "
              "automatically." + ("\n\nAlso:\n" + bullet_list(warnings) if warnings else ""))
        if gh:
            gh.try_call("POST", f"issues/{number}/labels", {"labels": [NEEDS_CHANGES_LABEL]})
        return
    if gh:
        gh.try_call("DELETE", f"issues/{number}/labels/{NEEDS_CHANGES_LABEL}", ok=(404,))
        title = "Add paper: " + plain(form["fields"]["title"])
        if issue["title"] != title:
            gh.try_call("PATCH", f"issues/{number}", {"title": title[:250]})
    notes += warnings

    if not (trusted or approved):
        reply("### Checked, waiting for approval\n\nThe submission is fine. Since it does not come from a lab member, "
              f"a maintainer must approve it by adding the label **{APPROVED_LABEL}**; the bot then publishes it."
              + ("\n\n" + bullet_list(notes) if notes else "") + "\n\n" + entry_block(entry, form))
        return

    if local:
        if opts.write:
            for path in write_files(form, new_bib, key):
                print("wrote", path.relative_to(ROOT), file=sys.stderr)
        reply("### Published (local test: nothing committed)" + ("\n\n" + bullet_list(notes) if notes else "")
              + "\n\n" + entry_block(entry, form))
        return

    try:
        key, entry, sha = publish(form, issue)
    except (ValueError, RuntimeError) as exc:
        reply(f"### Could not publish\n\n{exc}\n\nA maintainer can run the check again by editing the issue.")
        raise
    gh.call("POST", "actions/workflows/deploy.yml/dispatches", {"ref": "main"})
    site = gh.site_url()
    where = f"[Publications page]({site}/publications/#{key})" if site else "Publications page"
    reply(f"### Published\n\nThe paper was added (commit {sha[:7]}) and will be on the {where} in about five minutes."
          + ("\n\n" + bullet_list(notes) if notes else "") + "\n\n" + entry_block(entry, form)
          + "\n\nTo change it later, ask a maintainer.")
    gh.call("PATCH", f"issues/{number}", {"state": "closed", "state_reason": "completed"})


if __name__ == "__main__":
    main()
