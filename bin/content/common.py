"""Shared machinery of the content forms: reading issue forms, talking to GitHub, publishing a change.

Each form has a handler (add_paper.PaperForm, members.AddMember, ...) with
    label          the issue label the form applies (also used to recognise it)
    key_field      label of a field only that form has (recognises it when the label is missing)
    prepare(body)  -> (state, errors, warnings): read and check the answers, download images (no file access)
    build(state)   -> Change: the files to write for the site as it is now (called again before each commit)
process_issue.py picks the handler and calls process(), which runs the common flow:
  - problems found                  -> comment listing them, label "needs-changes"; editing the issue checks it again
  - submitted by a lab member       -> commit to main, start the "Deploy site" workflow, comment, close the issue
    (author is owner / member of the organization / collaborator), or approved by a maintainer (label "approved")
  - anyone else                     -> comment with a preview, waiting for a maintainer to add "approved"
The issue text is untrusted: it is only read from the event file, values are checked before they are written, and
images are downloaded only from GitHub's attachment addresses.
"""
import io
import json
import re
import subprocess
import sys
import urllib.error
import urllib.request
from dataclasses import dataclass, field

from PIL import Image, ImageOps

import build_forms
from site_options import ROOT

APPROVED_LABEL = "approved"
NEEDS_CHANGES_LABEL = "needs-changes"
COMMON_LABELS = {
    APPROVED_LABEL: ("0e8a16", "Approved by a maintainer: the bot publishes the submission"),
    NEEDS_CHANGES_LABEL: ("d93f0b", "The bot found problems in the submission"),
}
TRUSTED = {"OWNER", "MEMBER", "COLLABORATOR"}
MARKER = "<!-- ivl-bot:content-form -->"
BOT_NAME, BOT_EMAIL = "github-actions[bot]", "41898282+github-actions[bot]@users.noreply.github.com"

URL_RE = re.compile(r"^https?://[^\s{}\"<>\\]+$")
ATTACHMENT_RE = re.compile(
    r"https://(?:github\.com/user-attachments/assets/[A-Za-z0-9-]+|user-images\.githubusercontent\.com/[\w./-]+)"
)
MAX_IMAGE_BYTES = 20 * 1024 * 1024
EDIT_HINT = "Edit this issue (**···** → **Edit** on the first message) to fix them: it is checked again automatically."


@dataclass
class Change:
    """What a submission does to the site. files: path -> new content (str or bytes), or None to delete the file."""
    title: str = ""
    files: dict = field(default_factory=dict)
    summary: str = ""          # Markdown preview shown on the issue
    url_path: str = ""         # page to link once published, e.g. "/people/luca-cogo/"
    errors: list = field(default_factory=list)
    warnings: list = field(default_factory=list)


# ---------------------------------------------------------------------------------------------- reading the issue

def issue_sections(body):
    """Issue form body -> {field label: answer}; "_No response_" is an empty answer."""
    parts = re.split(r"^### (.+?)[ \t]*$", (body or "").replace("\r\n", "\n"), flags=re.M)
    sections = {}
    for label, value in zip(parts[1::2], parts[2::2]):
        value = value.strip()
        sections[label.strip()] = "" if value == "_No response_" else value
    return sections


def unfence(text):
    """Answer of a textarea with `render:` (a code block) -> its content."""
    fenced = re.search(r"```[^\n]*\n(.*?)\n?```", text, re.S)
    return (fenced.group(1) if fenced else text).strip()


def checked(text, option):
    return bool(re.search(r"- \[[xX]\] " + re.escape(option), text))


def attachment(text, what, errors):
    """The single GitHub attachment URL in a textarea answer, or None (with an error if the answer is unusable)."""
    urls = ATTACHMENT_RE.findall(text)
    if text and not urls:
        errors.append(f"**{what}**: no image found. Drag the image file into the {what} box (do not paste a link).")
    elif len(urls) > 1:
        errors.append(f"**{what}**: more than one image. Keep only one.")
    elif urls:
        return urls[0]
    return None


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


def open_image(data):
    """Image bytes -> upright PIL image (first frame); ValueError if it is not a PNG, JPEG, WebP or GIF."""
    Image.MAX_IMAGE_PIXELS = 60_000_000
    try:
        image = Image.open(io.BytesIO(data))
        if image.format not in ("PNG", "JPEG", "WEBP", "GIF"):
            raise ValueError(f"{image.format} images are not accepted: use PNG, JPEG, WebP or GIF.")
        image.seek(0)
        image.load()
    except (OSError, Image.DecompressionBombError, SyntaxError) as exc:
        raise ValueError(f"the file is not an image that can be read ({exc}).") from exc
    return ImageOps.exif_transpose(image)


def has_transparency(image):
    return image.mode in ("RGBA", "LA", "PA") or (image.mode == "P" and "transparency" in image.info)


def bullet_list(items):
    return "\n".join(f"- {item}" for item in items)


# --------------------------------------------------------------------------------------------------- GitHub side

class GitHub:
    def __init__(self, repo, token, api="https://api.github.com"):
        self.repo, self.token, self.api = repo, token, (api or "https://api.github.com").rstrip("/")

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

    def ensure_labels(self, labels):
        for name, (color, description) in labels.items():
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


def git(*args, check=True, stdin=None):
    result = subprocess.run(["git", *args], cwd=ROOT, text=True, capture_output=True, input=stdin)
    if check and result.returncode:
        raise RuntimeError(f"git {' '.join(args)} failed: {result.stderr.strip()}")
    return result


def write_files(change):
    """Write (or delete) the change's files, then regenerate the forms (their choices may depend on them)."""
    for path, content in change.files.items():
        if content is None:
            path.unlink(missing_ok=True)
        elif isinstance(content, bytes):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")
    build_forms.write_all()
    return [path.relative_to(ROOT) for path in change.files] + [build_forms.FORMS_DIR.relative_to(ROOT)]


def publish(handler, state, issue):
    """Commit the change to main, rebuilt on top of the latest main if it moved. -> (change, commit sha)."""
    user = issue["user"]
    git("config", "user.name", BOT_NAME)
    git("config", "user.email", BOT_EMAIL)
    for _attempt in range(3):
        git("fetch", "origin", "main")
        git("reset", "--hard", "origin/main")
        change = handler.build(state)
        if change.errors:
            raise ValueError(bullet_list(change.errors))
        paths = write_files(change)
        git("add", "-A", "--", *map(str, paths))
        if not git("diff", "--cached", "--quiet", check=False).returncode:
            raise ValueError("The submission changes nothing on the site.")
        message = f"{change.title} (#{issue['number']})\n\nSubmitted with a content form: {issue['html_url']}\n"
        if user.get("type") != "Bot":
            message += f"\nCo-authored-by: {user['login']} <{user['id']}+{user['login']}@users.noreply.github.com>\n"
        git("commit", "-q", "-F", "-", stdin=message)
        if git("push", "origin", "HEAD:main", check=False).returncode == 0:
            return change, git("rev-parse", "HEAD").stdout.strip()
    raise RuntimeError("could not push to main (it kept changing); edit the issue to try again")


# ------------------------------------------------------------------------------------------------------ the flow

def find_handler(issue, handlers):
    labels = {label["name"] for label in issue.get("labels", [])}
    body = issue.get("body") or ""
    for handler in handlers:
        if handler.label in labels:
            return handler
    for handler in handlers:
        if re.search(r"^### " + re.escape(handler.key_field) + r"[ \t]*$", body, re.M):
            return handler
    return None


def process(event, handlers, gh=None, write_local=False):
    """Run the flow for one issue event. gh=None: local test (print the reply, no git; write files if write_local)."""
    action, issue, sender = event["action"], event["issue"], event["sender"]["login"]
    if action == "labeled" and event.get("label", {}).get("name") != APPROVED_LABEL:
        print("Label other than 'approved': nothing to do.")
        return
    handler = find_handler(issue, handlers)
    if handler is None:
        print("Not a content form: nothing to do.")
        return
    if gh:
        gh.ensure_labels({**COMMON_LABELS, handler.label: ("1d76db", f"Submitted with the {handler.name} form")})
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
    if gh and handler.label not in labels:
        gh.try_call("POST", f"issues/{number}/labels", {"labels": [handler.label]})

    def reply(text):
        if gh:
            gh.upsert_comment(number, text)
        else:
            print(text)

    state, errors, warnings = handler.prepare(issue.get("body"))
    change = None
    if not errors:
        change = handler.build(state)
        errors += change.errors
        warnings += change.warnings
    if errors:
        reply("### Some things need fixing\n\n" + bullet_list(errors) + "\n\n" + EDIT_HINT
              + ("\n\nAlso:\n" + bullet_list(warnings) if warnings else ""))
        if gh:
            gh.try_call("POST", f"issues/{number}/labels", {"labels": [NEEDS_CHANGES_LABEL]})
        return
    notes += warnings
    notes_text = "\n\n" + bullet_list(notes) if notes else ""
    if gh:
        gh.try_call("DELETE", f"issues/{number}/labels/{NEEDS_CHANGES_LABEL}", ok=(404,))
        if issue["title"] != change.title:
            gh.try_call("PATCH", f"issues/{number}", {"title": change.title[:250]})

    if not (trusted or approved):
        reply("### Checked, waiting for approval\n\nThe submission is fine. Since it does not come from a lab member, "
              f"a maintainer must approve it by adding the label **{APPROVED_LABEL}**; the bot then publishes it."
              + notes_text + "\n\n" + change.summary)
        return

    if not gh:
        if write_local:
            for path in write_files(change):
                print("wrote", path, file=sys.stderr)
        reply("### Published (local test: nothing committed)" + notes_text + "\n\n" + change.summary)
        return

    try:
        change, sha = publish(handler, state, issue)
    except (ValueError, RuntimeError) as exc:
        reply(f"### Could not publish\n\n{exc}\n\n{EDIT_HINT}")
        raise
    gh.call("POST", "actions/workflows/deploy.yml/dispatches", {"ref": "main"})
    site = gh.site_url()
    where = f"[on the site]({site}{change.url_path})" if site else "on the site"
    reply(f"### Published\n\nDone (commit {sha[:7]}): the change will be {where} in about five minutes."
          + notes_text + "\n\n" + change.summary + "\n\nFor further changes, use the forms again or ask a maintainer.")
    gh.call("PATCH", f"issues/{number}", {"state": "closed", "state_reason": "completed"})
