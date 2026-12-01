#!/usr/bin/env python3
"""Process an issue opened with one of the content forms (.github/ISSUE_TEMPLATE/); run by
.github/workflows/content-forms.yml. The flow is in common.py, the forms' own logic in add_paper.py and members.py.

Local test (no GitHub calls, no git):
    python3 bin/content/process_issue.py --event event.json --dry-run   # print the bot's reply
    python3 bin/content/process_issue.py --event event.json --write     # also write the files
"""
import argparse
import json
import os
from pathlib import Path

from add_paper import PaperForm
from common import GitHub, process
from members import AddMember, EditMember, FormerMember, ReorderMembers

HANDLERS = [PaperForm(), AddMember(), EditMember(), FormerMember(), ReorderMembers()]


def main():
    args = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    args.add_argument("--event", default=os.environ.get("GITHUB_EVENT_PATH"), help="GitHub event JSON file")
    args.add_argument("--dry-run", action="store_true", help="no GitHub calls, no git, no files written")
    args.add_argument("--write", action="store_true", help="like --dry-run, but write the files")
    opts = args.parse_args()
    event = json.loads(Path(opts.event).read_text(encoding="utf-8"))
    gh = None
    if not (opts.dry_run or opts.write):
        gh = GitHub(os.environ["GITHUB_REPOSITORY"], os.environ["GITHUB_TOKEN"], os.environ.get("GITHUB_API_URL"))
    process(event, HANDLERS, gh=gh, write_local=opts.write)


if __name__ == "__main__":
    main()
