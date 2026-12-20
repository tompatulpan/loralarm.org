# site/ – loralarm.org (Hugo)

The source of [loralarm.org](https://loralarm.org) – a Hugo site that is built and published
automatically on Cloudflare Pages on every `git push`.

## Editing the site

1. Install [Hugo](https://gohugo.io/installation/) (the version is pinned in `.tool-versions` at the repo root).
2. Run `hugo server` in `site/` – preview at http://localhost:1313
3. Edit the page text in `content/` (Markdown).
4. `git add`, `git commit`, `git push` – Cloudflare Pages builds and publishes automatically.

## Languages

Every page exists in Swedish and English. Swedish is the default language and lives at `/`,
English at `/en/`. A page is a pair of files: `content/<page>.md` (Swedish) and
`content/<page>.en.md` (English) – Hugo links them as translations, and the language switcher
(`layouts/partials/lang.html`) links to the translation when one exists, otherwise to the other
language's home page. Menu entries are defined per language in `hugo.toml`; use `pageRef` so the
link resolves to the translation. UI strings live in `i18n/sv.toml` and `i18n/en.toml` – add new
keys to both.

## Images

Put image files in `static/images/` and reference them in Markdown as `/images/filename.jpg`.
See `static/images/README.md` for the images currently used.

## Structure

- `content/` – page text (Markdown, one pair per page: `.md` = sv, `.en.md` = en)
- `layouts/` – templates (Go templates)
- `static/` – images and other static files
- `i18n/` – UI strings per language
- `hugo.toml` – site configuration, languages and menus

## Cloudflare Pages settings

| Setting | Value |
|---|---|
| Root directory | `site` |
| Framework preset | Hugo |
| Build command | `hugo --minify` |
| Build output directory | `public` |

The Hugo version is controlled by `.tool-versions` in the repo root (`hugo extended_0.168.0`) – no
environment variable is needed. If you set one anyway, set the environment variable **exactly** as
`HUGO_VERSION` = `0.168.0` (name without commas/spaces, value without quotes),
in both the Production and Preview environments.

## Next steps (content plan)

- [ ] Add the images to `static/images/` (see `static/images/README.md`) – the Markdown references are ready
- [ ] Fill in the TODO markers in `content/_index.md` (git repo link, email)
- [x] Restore/rebuild `content/testadeenheter.md` (rewritten from the devices in the repo – the Grav export is no longer needed)
- [ ] News section (`content/news/` – the list template already exists)
- [x] English version (multi-language: `[languages.en]` in `hugo.toml`, `*.en.md` content files – all pages now exist in sv and en)
- [ ] Docs/guides (`content/docs/`)
