# Imaging and Vision Laboratory (IVL) website

Website of the Imaging and Vision Laboratory, University of Milano-Bicocca. Built with [Jekyll](https://jekyllrb.com/) on the
[al-folio](https://github.com/alshedivat/al-folio) v1 theme (MIT licence, see `LICENSE`).

## Where the content is

| Content                                     | Files                                                                                  |
| ------------------------------------------- | -------------------------------------------------------------------------------------- |
| Publications                                | `_bibliography/papers.bib` (PDFs in `wp-content/files/`, thumbnails in `assets/img/publication_preview/`) |
| People (current members)                    | `_people/*.md` (photos in `assets/img/ivl/people/`); former members in `_data/past_members.yml` |
| Funded projects (Projects page)             | `_projects/*.md` (images in `assets/img/ivl/projects/`)                               |
| Research project pages of the old website   | `_activities/*.html`, published at `/activities/<name>/`, linked from publications (`projects` field) |
| Minisites of the old website                | `minisites/` (DALib, CCIW 2024, RawFooT), static files published as they are           |
| Files and images of the old website         | `wp-content/` (same addresses as on the old website)                                   |
| Pages (home, privacy, accessibility, ...)   | `_pages/`                                                                              |
| Old addresses that moved                    | `_data/redirects.yml`                                                                  |

Large dataset files are not in this repository: they are shared from Google Drive, and their old addresses redirect there
(`_data/redirects.yml`).

## Editing content with forms

Lab members can change the site without editing files: on GitHub, **Issues → New issue**, then one of the forms
(direct link: `https://github.com/<owner>/<repo>/issues/new?template=<form>.yml`):

| Form                             | File                | What it does                                                                    |
| -------------------------------- | ------------------- | ------------------------------------------------------------------------------- |
| Add a paper                      | `add-paper.yml`     | BibTeX, research topics, projects, links (DOI, code, dataset, ...), thumbnail   |
| Add a member                     | `add-member.yml`    | new Team page profile: position, contacts, photo, bio, links, teaching          |
| Edit a member                    | `edit-member.yml`   | changes only the fields filled in; `-` removes a field                          |
| Move a member to Former members  | `former-member.yml` | removes the profile, adds the person to Former members, redirects the old page  |
| Reorder the Team page            | `reorder-members.yml` | the members' order: a pre-filled list of names, rearranged by moving lines   |

Team page order (`order` in `_people/*.md`): a new member goes after the others of the same or a higher position, unless
**Show after** (Add and Edit forms) names the member to follow; the Reorder form sets the whole order at once.

A bot (`.github/workflows/content-forms.yml`, running `bin/content/process_issue.py`) checks the submission and replies
on the issue. Submissions from owners, members of the GitHub organization and collaborators are committed to `main` and
published at once. Anyone else's wait until a maintainer adds the label **approved**. If the bot finds problems, it lists
them, and editing the issue checks it again.

The forms' choices (topics, projects, members) are generated from `_data/research_areas.yml`, `_projects/`,
`_activities/` and `_people/` by `bin/content/build_forms.py`; the bot regenerates them with its own changes, and
`.github/workflows/sync-forms.yml` after other pushes that change those files.

## Preview on your computer

Requires Docker.

```bash
docker compose up -d        # then open http://127.0.0.1:8080/
docker compose logs -f      # build messages
docker compose down
```

Changes to content are picked up automatically; after editing `_config.yml` or `_plugins/`, run `docker compose restart`.

## Publishing

Every push to `main` builds the site and publishes it on GitHub Pages (`.github/workflows/deploy.yml`).
One-time repository settings: Settings → Pages → Build and deployment → Source: **GitHub Actions**; for the
custom domain, enter it under Settings → Pages → Custom domain and point the domain's DNS (CNAME) to `<owner>.github.io`.
