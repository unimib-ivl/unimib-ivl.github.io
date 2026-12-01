"""The member forms (.github/ISSUE_TEMPLATE/{add,edit,former}-member.yml, reorder-members.yml): handlers used by
process_issue.py.

  AddMember       new _people/<slug>.md (+ photo), placed after the members of the same or higher position, or
                  after the member chosen in "Show after"
  EditMember      changes only the fields that were filled in; "-" removes a field; a new position or "Show after"
                  moves the member on the Team page
  ReorderMembers  sets the whole Team page order from a list of names
  FormerMember  removes _people/<slug>.md and the photo, adds the person on top of _data/past_members.yml and
                redirects the old page address to /people/ (_data/redirects.yml)

Front matter is edited with ruamel.yaml in round-trip mode, so the rest of each file (comments, styles, order) is kept.
"""
import io
import re
import unicodedata

from PIL import Image
from ruamel.yaml import YAML
from ruamel.yaml.comments import CommentedMap, CommentedSeq
from ruamel.yaml.scalarstring import LiteralScalarString

from common import URL_RE, Change, attachment, checked, download, has_transparency, issue_sections, open_image
from site_options import (ADD_MEMBER_LABEL, CONFIRM_OPTION, EDIT_MEMBER_LABEL, REORDER_LABEL, TOP_OPTION, FORMER_MEMBER_LABEL, LINK_TYPES, MEMBER_FIELDS,
                          PAST_MEMBERS, PEOPLE_DIR, PHOTO_DIR, POSITIONS, REDIRECTS, ROOT, member_options,
                          split_front_matter)

REMOVE = "-"
PHOTO_BOX = (800, 1000)  # the Team page shows photos at 4:5, at most about 300 px wide
FIELD_ORDER = ["layout", "title", "name", "initials", "position", "order", "image", "email", "office", "phone", "links",
               "bio", "teaching"]
TEXT_FIELDS = {"email": 100, "office": 120, "phone": 30}
EMAIL_RE = re.compile(r"^[^@\s<>{}\"]+@[^@\s<>{}\"]+\.[A-Za-z]{2,}$")
PHONE_RE = re.compile(r"^\+?[0-9 ()./-]{4,30}$")
NAME_RE = re.compile(r"^[^\W\d_]+(?:[ '’.-]+[^\W\d_]+)*\.?$")
PAGE_BODY = """
{{% include person_profile.liquid person=page %}}

## Publications

<div class="publications lab-member-publications" data-pub-list data-page-size="10">
{{% bibliography --query @*[author~={surname}] %}}
</div>
"""


# ------------------------------------------------------------------------------------------------------ helpers

def yaml_rt():
    y = YAML()
    y.preserve_quotes = True
    y.width = 4096
    y.indent(mapping=2, sequence=4, offset=2)
    return y


def load_page(path):
    """_people/<slug>.md -> (front matter as a ruamel CommentedMap, body text)."""
    fm_text, body = split_front_matter(path.read_text(encoding="utf-8"))
    return yaml_rt().load(fm_text or "") or CommentedMap(), body


def dump_page(fm, body):
    out = io.StringIO()
    yaml_rt().dump(fm, out)
    return "---\n" + out.getvalue() + "---\n" + body


def dump_yaml(data):
    out = io.StringIO()
    yaml_rt().dump(data, out)
    return out.getvalue()


def yaml_scalar(value):
    """A string as a YAML value on one line (quoted only if needed)."""
    out = io.StringIO()
    YAML(typ="safe", pure=True).dump(value, out)
    return out.getvalue().strip().removesuffix("\n...").removesuffix("...").strip()


def set_key(fm, key, value):
    """Set fm[key], adding a missing key at its usual place (FIELD_ORDER)."""
    if key in fm:
        fm[key] = value
        return
    rank = FIELD_ORDER.index(key)
    position = 0
    for index, existing in enumerate(fm):
        if existing in FIELD_ORDER and FIELD_ORDER.index(existing) < rank:
            position = index + 1
    fm.insert(position, key, value)


def slugify(name):
    ascii_name = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "-", ascii_name).strip("-")


def position_rank(position):
    text = str(position or "").strip().lower()
    for exact in (True, False):
        for index, known in enumerate(POSITIONS):
            if text == known.lower() if exact else text.startswith(known.lower()):
                return index
    return len(POSITIONS)


def member_slug(label, errors):
    slugs = dict(member_options())
    if label not in slugs:
        errors.append(f"\"{label}\" is not a current member (the form has changed since): choose the member again."
                      if label else "Choose the member.")
        return None
    return slugs[label]


def make_photo(data):
    """Image bytes -> (JPEG bytes, width, height): at most 800x1000 px, on white, metadata stripped."""
    image = open_image(data)
    if has_transparency(image):
        image = image.convert("RGBA")
        background = Image.new("RGBA", image.size, "white")
        image = Image.alpha_composite(background, image)
    image = image.convert("RGB")
    image.thumbnail(PHOTO_BOX, Image.Resampling.LANCZOS)
    out = io.BytesIO()
    image.save(out, "JPEG", quality=85, optimize=True, progressive=True)
    return out.getvalue(), image.width, image.height


def image_used_elsewhere(image, except_path):
    """Whether another page of the site refers to this image path."""
    for folder in ("_people", "_projects", "_pages", "_activities", "_news"):
        for path in (ROOT / folder).glob("*.*") if (ROOT / folder).is_dir() else []:
            if path != except_path and image in path.read_text(encoding="utf-8", errors="ignore"):
                return True
    return False


def all_members():
    """[(slug, path, front matter, body)] of the current members, in Team page order."""
    members = []
    for path in PEOPLE_DIR.glob("*.md"):
        fm, body = load_page(path)
        members.append((path.stem, path, fm, body))
    return sorted(members, key=lambda m: (m[2].get("order", 999), m[0]))


def place(members, slug, position, after=None):
    """New `order` values ({slug: order}) that put `slug` right after the member `after` (a slug, or TOP_OPTION for
    the first place) or, with after=None, after the members of its position or higher (those who came first stay
    first). Others are shifted only if there is no free number."""
    others = [m for m in members if m[0] != slug]
    index = 0
    if after == TOP_OPTION:
        index = 0
    elif after:
        index = next(i for i, m in enumerate(others) if m[0] == after) + 1
    else:
        rank = position_rank(position)
        for i, (_slug, _path, fm, _body) in enumerate(others):
            if position_rank(fm.get("position")) <= rank:
                index = i + 1
    current = (others[index - 1][2].get("order", 0) if index else 0) + 1
    orders = {slug: current}
    for other_slug, _path, fm, _body in others[index:]:
        if fm.get("order", 0) > current:
            break
        current += 1
        orders[other_slug] = current
    return orders


def reorder_files(members, orders, skip):
    """Files of the other members whose `order` changes."""
    files = {}
    for slug, path, fm, body in members:
        if slug != skip and slug in orders and fm.get("order") != orders[slug]:
            fm["order"] = orders[slug]
            files[path] = dump_page(fm, body)
    return files


# ------------------------------------------------------------------------------------------------ reading answers

class Answers:
    """The answers of a member form, checked. Empty answers are None; "-" (edit form) is REMOVE."""

    def __init__(self, body, allow_remove):
        self.sections = issue_sections(body)
        self.errors, self.warnings = [], []
        self.allow_remove = allow_remove

    def raw(self, key):
        return self.sections.get(MEMBER_FIELDS.get(key, key), "").strip()

    def value(self, key):
        text = self.raw(key)
        if not text:
            return None
        if text == REMOVE:
            return REMOVE if self.allow_remove else None
        return text

    def text(self, key):
        value = self.value(key)
        if value in (None, REMOVE):
            return value
        label = MEMBER_FIELDS[key]
        if "\n" in value or len(value) > TEXT_FIELDS[key] or re.search(r"[<>{}]", value):
            self.errors.append(f"**{label}**: use one short line, without `< > {{ }}`.")
        elif key == "email" and not EMAIL_RE.match(value):
            self.errors.append(f"**{label}**: `{value}` is not an email address.")
        elif key == "phone" and not PHONE_RE.match(value):
            self.errors.append(f"**{label}**: `{value}` is not a phone number (digits, spaces and + only).")
        return value

    def after(self):
        """"Show after": None (automatic), TOP_OPTION, or the slug of a member."""
        value = self.value("after")
        if not value or value == TOP_OPTION:
            return value or None
        return member_slug(value, self.errors)

    def position(self):
        value = self.value("position")
        if value and value not in POSITIONS:
            self.errors.append(f"Unknown position \"{value}\" (the form has changed since): choose it again.")
            return None
        return value

    def bio(self):
        value = self.value("bio")
        if value in (None, REMOVE):
            return value
        if re.search(r"<(?!https?://)[A-Za-z/!?]", value):
            self.errors.append("**Bio**: HTML is not allowed. Use Markdown: `[text](https://...)` for a link.")
        if re.search(r"(javascript|vbscript|data)\s*:", value, re.I) or "{%" in value or "{{" in value:
            self.errors.append("**Bio**: remove `javascript:`, `data:`, `{%` and `{{`.")
        if len(value) > 5000:
            self.errors.append("**Bio**: keep it under 5000 characters.")
        return LiteralScalarString(re.sub(r"[ \t]+\n", "\n", value).strip())

    def photo(self):
        value = self.value("photo")
        if value in (None, REMOVE):
            return value
        url = attachment(value, "Photo", self.errors)
        if not url:
            return None
        try:
            photo = make_photo(download(url))
        except ValueError as exc:
            self.errors.append(f"**Photo**: {exc}")
            return None
        if photo[1] > photo[2]:
            self.warnings.append("The photo is wider than tall: the Team page shows a portrait (4:5) cut from its middle.")
        return photo

    def links(self):
        """{link title: URL or REMOVE} for the link fields that were filled in."""
        links = {}
        for title, _icon in LINK_TYPES:
            value = self.value(title)
            if value is None:
                continue
            if value != REMOVE and not URL_RE.match(value):
                self.errors.append(f"**{title}**: `{value}` is not a web address (it must start with https://).")
                continue
            links[title] = value
        return links

    def teaching(self):
        value = self.value("teaching")
        if value in (None, REMOVE):
            return value
        courses = CommentedSeq()
        for number, line in enumerate(value.splitlines(), 1):
            line = line.strip().lstrip("-*•").strip()
            if not line:
                continue
            parts = [part.strip() for part in line.split("|")]
            if len(parts) > 5 or not parts[0] or re.search(r"[<>{}]", line):
                self.errors.append(f"**Teaching**, line {number}: write `Course | Degree | Link | Period | Role`.")
                continue
            parts += [""] * (5 - len(parts))
            course = CommentedMap()
            for name, part in zip(("course", "degree", "url", "period", "role"), parts):
                if part:
                    course[name] = part
            if course.get("url") and not URL_RE.match(course["url"]):
                self.errors.append(f"**Teaching**, line {number}: the link must start with https://")
            courses.append(course)
        return courses or None


def apply_links(fm, changes):
    links = fm.get("links") or CommentedSeq()
    for title, icon in LINK_TYPES:
        if title not in changes:
            continue
        index = next((i for i, link in enumerate(links)
                      if link.get("icon") == icon or str(link.get("title", "")).lower() == title.lower()), None)
        if changes[title] == REMOVE:
            if index is not None:
                del links[index]
        elif index is not None:
            links[index]["url"] = changes[title]
        else:
            link = CommentedMap()
            link["title"], link["url"], link["icon"] = title, changes[title], icon
            links.append(link)
    if links:
        set_key(fm, "links", links)
    elif "links" in fm:
        del fm["links"]


def preview(fm, path):
    return (f"<details><summary>Profile data in <code>{path.relative_to(ROOT)}</code></summary>\n\n```yaml\n"
            f"{dump_yaml(fm)}```\n</details>")


# ------------------------------------------------------------------------------------------------------ handlers

class AddMember:
    name, label, key_field = "Add a member", ADD_MEMBER_LABEL, MEMBER_FIELDS["name"]

    def prepare(self, body):
        a = Answers(body, allow_remove=False)
        name = re.sub(r"\s+", " ", a.raw("name"))
        if not name:
            a.errors.append("**Full name** is empty.")
        elif len(name) > 60 or not NAME_RE.match(name) or len(name.split()) < 2:
            a.errors.append("**Full name**: write first name and surname, letters only (e.g. Maria Rossi).")
        position = a.position()
        if not position and not a.errors:
            a.errors.append("Choose the **Position**.")
        state = {"name": name, "position": position, "after": a.after(), "photo": a.photo(), "bio": a.bio(), "links": a.links(),
                 "teaching": a.teaching(), **{key: a.text(key) for key in TEXT_FIELDS}}
        return state, a.errors, a.warnings

    def build(self, s):
        slug = slugify(s["name"])
        path = PEOPLE_DIR / f"{slug}.md"
        change = Change(title=f"Add member: {s['name']}", url_path=f"/people/{slug}/")
        if path.exists():
            change.errors.append(f"{s['name']} already has a page (`{path.relative_to(ROOT)}`): use the "
                                 "**Edit a member** form instead.")
            return change
        if re.search(r"(?m)^- name:\s*['\"]?" + re.escape(s["name"]) + r"['\"]?\s*$",
                     PAST_MEMBERS.read_text(encoding="utf-8")):
            change.warnings.append(f"{s['name']} is also listed under Former members: ask a maintainer to remove that "
                                   "entry if they should no longer appear there.")
        members = all_members()
        if s["after"] not in (None, TOP_OPTION) and s["after"] not in {m[0] for m in members}:
            change.errors.append("The member chosen in **Show after** is no longer on the site: choose again.")
            return change
        orders = place(members, slug, s["position"], s["after"])
        words = s["name"].split()
        fm = CommentedMap()
        fm["layout"] = "page"
        fm["title"] = fm["name"] = s["name"]
        fm["initials"] = (words[0][0] + words[-1][0]).upper()
        fm["position"] = s["position"]
        fm["order"] = orders[slug]
        if s["photo"]:
            image = PHOTO_DIR / f"{slug}.jpg"
            fm["image"] = str(image.relative_to(ROOT))
            change.files[image] = s["photo"][0]
        for key in TEXT_FIELDS:
            if s[key]:
                fm[key] = s[key]
        if s["links"]:
            apply_links(fm, s["links"])
        if s["bio"]:
            fm["bio"] = s["bio"]
        if s["teaching"]:
            fm["teaching"] = s["teaching"]
        surname = re.findall(r"[^\W\d_]+", words[-1])[-1]
        change.files[path] = dump_page(fm, PAGE_BODY.format(surname=surname))
        change.files.update(reorder_files(members, orders, slug))
        redirects = REDIRECTS.read_text(encoding="utf-8")
        old_redirect = re.compile(r"^- from: /people/" + re.escape(slug) + r"/\n  to: [^\n]*\n", re.M)
        if old_redirect.search(redirects):  # a returning member: their address redirected to the Team page
            change.files[REDIRECTS] = old_redirect.sub("", redirects)
        if not s["photo"]:
            change.warnings.append("No photo: the Team page shows the initials instead.")
        change.summary = preview(fm, path)
        return change


class EditMember:
    name, label, key_field = "Edit a member", EDIT_MEMBER_LABEL, MEMBER_FIELDS["member"]

    def prepare(self, body):
        a = Answers(body, allow_remove=True)
        state = {"slug": member_slug(a.raw("member"), a.errors), "position": a.position(), "after": a.after(),
                 "photo": a.photo(),
                 "bio": a.bio(), "links": a.links(), "teaching": a.teaching(),
                 **{key: a.text(key) for key in TEXT_FIELDS}}
        if state["after"] and state["after"] == state["slug"]:
            a.errors.append("**Show after**: choose another member (or At the top), not the member being edited.")
        if not a.errors and not any(state[key] for key in state if key != "slug"):
            a.errors.append("Nothing to change: fill in at least one field.")
        return state, a.errors, a.warnings

    def build(self, s):
        path = PEOPLE_DIR / f"{s['slug']}.md"
        change = Change(url_path=f"/people/{s['slug']}/")
        if not path.exists():
            change.errors.append("This member is no longer on the site.")
            return change
        original = path.read_text(encoding="utf-8")
        fm, body = load_page(path)
        change.title = f"Edit member: {fm.get('name', s['slug'])}"
        changed = []
        members = all_members()
        new_position = s["position"] and s["position"] != fm.get("position")
        if new_position:
            changed.append("position")
            fm["position"] = s["position"]
        if new_position or s["after"]:
            if s["after"] not in (None, TOP_OPTION) and s["after"] not in {m[0] for m in members}:
                change.errors.append("The member chosen in **Show after** is no longer on the site: choose again.")
                return change
            orders = place(members, s["slug"], fm.get("position"), s["after"])
            moved = reorder_files(members, orders, s["slug"])
            if orders[s["slug"]] != fm.get("order") or moved:
                fm["order"] = orders[s["slug"]]
                changed.append("Team page order")
            change.files.update(moved)
        for key in TEXT_FIELDS:
            if s[key] == REMOVE and key in fm:
                del fm[key]
                changed.append(key)
            elif s[key] and s[key] != REMOVE and s[key] != fm.get(key):
                set_key(fm, key, s[key])
                changed.append(key)
        old_image = fm.get("image")
        if s["photo"]:
            image = PHOTO_DIR / f"{s['slug']}.jpg"
            set_key(fm, "image", str(image.relative_to(ROOT)))
            change.files[image] = s["photo"][0]
            changed.append("photo")
        elif s["photo"] == REMOVE and old_image:
            del fm["image"]
            changed.append("photo (removed: the initials are shown instead)")
        if old_image and fm.get("image") != old_image and not image_used_elsewhere(old_image, path):
            change.files[ROOT / old_image] = None
        if s["links"]:
            before = dump_yaml(fm.get("links") or [])
            apply_links(fm, s["links"])
            if dump_yaml(fm.get("links") or []) != before:
                changed.append("links")
        for key in ("bio", "teaching"):
            if s[key] == REMOVE and key in fm:
                del fm[key]
                changed.append(key)
            elif s[key] and s[key] != REMOVE:
                set_key(fm, key, s[key])
                changed.append(key)
        new = dump_page(fm, body)
        if new == original and not s["photo"]:
            change.errors.append("These values are already on the site: nothing to change.")
            return change
        change.files[path] = new
        change.summary = f"Changed: {', '.join(changed)}.\n\n" + preview(fm, path)
        return change


class FormerMember:
    name, label, key_field = "Move a member to Former members", FORMER_MEMBER_LABEL, MEMBER_FIELDS["leaving"]

    def prepare(self, body):
        a = Answers(body, allow_remove=False)
        slug = member_slug(a.raw("leaving"), a.errors)
        roles = re.sub(r"\s*;\s*", "; ", a.raw("roles")).strip("; ")
        if len(roles) > 200 or re.search(r"[<>{}\n]", roles):
            a.errors.append("**Roles held**: one short line, roles separated by `;`.")
        period = a.raw("period")
        m = re.fullmatch(r"(\d{4})(?:\s*[-–—]\s*(\d{4}))?", period)
        if not m or int(m.group(2) or m.group(1)) < int(m.group(1)):
            a.errors.append("**Period**: write the first and last year, e.g. `2021 - 2026`.")
        else:
            period = f"{m.group(1)} - {m.group(2) or m.group(1)}"
        if not checked(a.raw("confirm"), CONFIRM_OPTION):
            a.errors.append("Tick the **Confirmation** box.")
        return {"slug": slug, "roles": roles, "period": period}, a.errors, a.warnings

    def build(self, s):
        path = PEOPLE_DIR / f"{s['slug']}.md"
        change = Change(url_path="/people/")
        if not path.exists():
            change.errors.append("This member is no longer on the site.")
            return change
        fm, _body = load_page(path)
        name = str(fm.get("name") or fm.get("title"))
        roles = s["roles"] or str(fm.get("position", "")).replace(" and Lab Director", "")
        change.title = f"Former member: {name}"
        change.files[path] = None
        if fm.get("image") and not image_used_elsewhere(fm["image"], path):
            change.files[ROOT / fm["image"]] = None

        entry = f"- name: {yaml_scalar(name)}\n  title: {yaml_scalar(roles)}\n  period: {yaml_scalar(s['period'])}\n\n"
        past = PAST_MEMBERS.read_text(encoding="utf-8")
        end_year = int(s["period"][-4:])
        position = len(past)
        for m in re.finditer(r"^- name:.*?(?=^- name:|\Z)", past, re.M | re.S):
            period = re.search(r"(?m)^\s+period:.*?(\d{4})\D*$", m.group(0))
            if period and int(period.group(1)) <= end_year:
                position = m.start()
                break
        if position == len(past):
            entry = "\n" + entry
        change.files[PAST_MEMBERS] = past[:position] + entry + past[position:]

        redirects = REDIRECTS.read_text(encoding="utf-8")
        if not re.search(r"(?m)^- from: /people/" + re.escape(s["slug"]) + r"/$", redirects):
            line = f"- from: /people/{s['slug']}/\n  to: /people/\n"
            last = None
            for last in re.finditer(r"^- from: /people/[^\n]*\n  to: /people/\n", redirects, re.M):
                pass
            at = last.end() if last else len(redirects)
            change.files[REDIRECTS] = redirects[:at] + line + redirects[at:]

        change.summary = (f"Removes `{path.relative_to(ROOT)}`"
                          + (f" and `{fm['image']}`" if ROOT / str(fm.get("image")) in change.files else "")
                          + f"; adds to `_data/past_members.yml`:\n\n```yaml\n{entry.strip()}\n```\n\n"
                          f"The old address /people/{s['slug']}/ will open the Team page.")
        return change


class ReorderMembers:
    name, label, key_field = "Reorder the Team page", REORDER_LABEL, MEMBER_FIELDS["order"]

    def prepare(self, body):
        sections = issue_sections(body)
        errors = []
        names = []
        for line in sections.get(MEMBER_FIELDS["order"], "").splitlines():
            line = re.sub(r"^\s*(?:[-*•]|\d+[.)])?\s*", "", line).strip()
            if line:
                names.append(re.sub(r"\s+", " ", line))
        if not names:
            errors.append("The **Team page order** is empty: list the members, one name per line.")
        return names, errors, []

    def build(self, names):
        change = Change(title="Reorder the Team page", url_path="/people/")
        members = all_members()
        by_name = {str(fm.get("name") or fm.get("title")).lower(): (slug, path, fm, body)
                   for slug, path, fm, body in members}
        seen, orders = set(), {}
        for name in names:
            member = by_name.get(name.lower())
            if member is None:
                change.errors.append(f"\"{name}\" is not a current member (check the spelling).")
            elif member[0] in seen:
                change.errors.append(f"{name} is listed twice.")
            else:
                seen.add(member[0])
                orders[member[0]] = len(orders) + 1
        missing = [str(fm.get("name")) for slug, _path, fm, _body in members if slug not in seen]
        if missing:
            change.errors.append("Every current member must be in the list. Missing: " + ", ".join(missing) + ".")
        if change.errors:
            return change
        if [m[0] for m in members] == list(orders):
            change.errors.append("This is already the order of the Team page: nothing to change.")
            return change
        change.files = reorder_files(members, orders, skip=None)
        if not change.files:
            change.errors.append("This is already the order of the Team page: nothing to change.")
            return change
        change.summary = "New order:\n\n" + "\n".join(f"{i}. {name}" for i, name in enumerate(names, 1))
        return change
