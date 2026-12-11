# Eclipse SDV Projects - Landscape2

Creates a static site via the [Landscape2] project for the Eclipse SDV Projects.

## Build

Prerequisites: ensure you've got Docker Compose installed

```shell
docker compose --env-file .env.stable run --rm l2-build
```

## Serve

Prerequisites: ensure you've got Docker Compose installed

```shell
docker compose --env-file .env.stable run --rm --service-ports l2-serve
```

Open: `http://127.0.0.1:8000/sdv-landscape/`

If you still see missing logos/guide from older volume contents, recreate the volume and rebuild:
```shell
docker compose --env-file .env.stable down -v
docker compose --env-file .env.stable run --rm l2-build
```

## Extracting built site


```shell
mkdir -p build
docker compose --env-file .env.stable run --rm l2-export | tar -C build -xf -
```

or using:
```shell
mkdir -p build
docker run --rm -v sdv-landscape_l2_site:/site:ro -v "$PWD/build:/output" busybox:1.36 sh -c "cp -a /site/. /output/"
```

Then serve from `build/` and open the `base_path` URL:
```shell
cd build
python3 -m http.server 8000
```

Open: `http://127.0.0.1:8000/sdv-landscape/`

If you want to serve at `/` instead, set `base_path: /` in `settings.yml` and rebuild.

Note: with the current compose setup, the extracted site is expected at `build/sdv-landscape/`.

## Note on stable and latest

Any command above can also be run using `--env-file .env.latest`
to use the latest available distributed [Landscape2] Docker image.

For example:
```shell
docker compose --env-file .env.latest run --rm l2-build
```

[Landscape2]: https://github.com/cncf/landscape2

## Data Generation

The `tools/generate_data_static.py` script fetches project data from the
Eclipse SDV API (or a local JSON file) and generates `data.yml` in the
Landscape2 format.

> **Hint:** Run all commands from the repository root folder.

### Basic usage

Fetch live from the API and write `data.yml`:

```shell
python ./tools/generate_data_static.py --output data.yml
```

Use a previously downloaded JSON file instead:

```shell
python ./tools/generate_data_static.py --input projects.json --output data.yml
```

### Complete run with releases

The script looks up the GitHub repositories of every project and their latest
release (or tag). Without a GitHub token, GitHub allows only 60 requests per
hour, so the limit is reached after a few projects. The rest of `data.yml` is
then written **without repositories and releases**, and the only sign is the
warning `GitHub API rate limit reached` in the output.

For a complete `data.yml`, always pass a GitHub token. A token without any
scopes (or a fine-grained token with public repository read access) is enough,
because only public repositories are read.

With the [GitHub CLI](https://cli.github.com/) logged in (`gh auth login`),
use its token directly:

#### bash, Git Bash, macOS, Linux

```shell
GITHUB_TOKEN=$(gh auth token) python ./tools/generate_data_static.py --output data.yml -v
```

#### PowerShell

```powershell
$env:GITHUB_TOKEN = gh auth token; python ./tools/generate_data_static.py --output data.yml -v
```

Or pass a personal access token yourself:

```shell
python ./tools/generate_data_static.py --output data.yml --github-token <your-token> -v
```

A full run takes a few minutes. To check that releases were collected, make
sure the output has no `rate limit` warning, and that `data.yml` contains
`latest_release:` entries with a `tag_name`:

```shell
grep -c "tag_name:" data.yml
```

### Update data.yml with a GitHub Action

Instead of running the script locally, start the
[Update data.yml](.github/workflows/update-data.yml) workflow from the
**Actions** tab (**Run workflow**). It runs the complete generation, including
repositories and releases, commits `data.yml` and any new logos to a new branch
`data-update/<date>-run<number>`, and opens a pull request against `main` (or
the branch you choose). The pull request lists the number of projects and
releases found and any unmapped projects.

- If nothing changed, no pull request is created.
- If the GitHub API rate limit is reached, the run fails instead of proposing
  an incomplete `data.yml`. Run it again later.

One-time repository setup:

- **Settings → Actions → General → Workflow permissions**: enable
  **Allow GitHub Actions to create and approve pull requests**.
- Optional: add a repository secret `DATA_UPDATE_TOKEN` (a token with
  *Contents* and *Pull requests* write access). Pull requests opened with the
  default token do not start other workflows, so Build and PR Preview only run
  on the pull request when this secret is set. Without it, close and reopen
  the pull request to start them.

### Static category mapping

Edit [`static_categories.yml`](static_categories.yml) to control how projects
are grouped into categories and subcategories. The file lists project names
under each subcategory; projects not found in the mapping are placed into an
**Unmapped / Misc** category automatically.

```shell
python ./tools/generate_data_static.py --categories static_categories.yml --output data.yml
```

To generate **only** the category-mapping skeleton (no logos, repos, or
release metadata are fetched):

```shell
python ./tools/generate_data_static.py --output static_categories.generated.yml --mapping-only
```

### Logos

Downloaded logos are stored in the `logos/` directory and referenced by file
name in `data.yml`. Projects that use the generic incubation badge receive an
auto-generated SVG text logo (black project name on white background) instead.

### Verbose output

Pass `-v` / `--verbose` to follow progress in the terminal:

```shell
python ./tools/generate_data_static.py --output data.yml -v
```

The `-v` flag prints labelled messages for every significant action:

| Prefix | Description |
|--------|-------------|
| `[API]` | Fetching projects from the Eclipse SDV API |
| `[FILE]` | Loading projects from a local JSON file |
| `[CATEGORIES]` | Loading the static categories file |
| `[MODE]` | Which grouping mode is active (static / dynamic) |
| `[ITEM]` | Each project item being built |
| `[UNMAPPED]` | Projects not found in the static category mapping |
| `[GITHUB]` | GitHub organisation repository discovery |
| `[RELEASE]` | Fetching latest release / tag metadata per repository |
| `[LOGO]` | Logo download, text-SVG generation, or fallback |
| `[OUTPUT]` | Writing the final YAML file |

### GitHub API rate limits

For unauthenticated requests the GitHub API rate limit is reached quickly.
Pass a personal access token via `--github-token` or set the `GITHUB_TOKEN`
environment variable to raise the limit:

```shell
export GITHUB_TOKEN=ghp_...
python ./tools/generate_data_static.py --output data.yml
```

### All options

```
usage: generate_data_static.py [-h] [--input INPUT] [--output OUTPUT]
                                [--categories CATEGORIES]
                                [--github-token GITHUB_TOKEN] [-v]

options:
  --input INPUT         Local JSON file with project data (skips API call)
  --output OUTPUT       Output YAML file (default: data.yml)
  --categories FILE     Static categories YAML (default: static_categories.yml)
  --github-token TOKEN  GitHub personal access token
  -v, --verbose         Enable verbose progress output
```

## Landscape slide (PowerPoint)

The `tools/generate_pptx.py` script creates a one-slide PowerPoint overview of
the landscape in the Eclipse SDV slide design: one block per category, one
entry with a small logo per project. It only reads files from this repository:

- [`static_categories.yml`](static_categories.yml): categories, subcategories and their order
- [`data.yml`](data.yml): logo file and homepage link of each project
- `logos/`: the logo files
- [`tools/templates/sdv-template.pptx`](tools/templates/sdv-template.pptx): Eclipse SDV slide layout (logo, footer, fonts)

The slide is generated automatically and published in these places:

- **Website:** the [Deploy](.github/workflows/deploy.yml) workflow publishes it
  to GitHub Pages next to the landscape, at
  <https://eclipse-sdv-landscape.github.io/sdv-landscape/sdv-landscape.pptx>.
- **PR previews:** the [PR Preview](.github/workflows/preview.yml) workflow
  publishes it with each preview, at `<preview URL>/sdv-landscape.pptx`, and
  links it in the preview comment on the pull request.
- **Releases:** attached to every release as `sdv-landscape-<tag>.pptx`.
- **Workflow artifact:** `sdv-landscape-pptx`, on pushes to `main` that change
  the slide's inputs, and when the workflow is started manually.

All of these use the same reusable workflow,
[Landscape slide](.github/workflows/landscape-pptx.yml), which generates the
slide and saves it as the `sdv-landscape-pptx` artifact. Deploy and PR Preview
call it and copy that artifact into the site before publishing.

> **Hint:** Run all commands from the repository root folder.

### Generate the slide locally

Requires Python 3.9 or newer.

1. Install the dependencies (once):

   ```shell
   pip install -r tools/requirements-pptx.txt
   ```

2. Generate the slide:

   ```shell
   python ./tools/generate_pptx.py
   ```

   The slide is written to `build/sdv-landscape.pptx`. Use `--output` to write
   it somewhere else:

   ```shell
   python ./tools/generate_pptx.py --output my-landscape.pptx
   ```

3. Open the file in PowerPoint, Keynote or LibreOffice, or upload it to Google
   Drive and open it with Google Slides.

To include the latest projects, regenerate `data.yml` first (see
[Data Generation](#data-generation)).

### Warnings

The script prints a warning on the terminal and still writes the slide when:

- a project is listed in `static_categories.yml` but not in `data.yml`: the project is left out;
- a project is in `data.yml` but not in `static_categories.yml`: the project is shown in an **Other** block;
- a logo file is missing or cannot be read: the project gets a coloured dot instead;
- a category has no place in the slide grid: the category is added to the middle column.

Pass `--strict` to exit with an error code when there are warnings, for
example in CI.

Generated text-only logos (`eclipse-*-text-logo.svg`) are shown as a coloured
dot, since they only repeat the project name. Other SVG logos need the optional
`cairosvg` package (`pip install cairosvg`); without it they are also shown as a
dot.

### Changing the layout

The position of each category on the slide, the column widths, and the label
and colour of each category header are set in the `LAYOUT` and
`CATEGORY_STYLE` tables at the top of `tools/generate_pptx.py`. If the content
does not fit, the script shrinks it (down to 55%) and prints the scale it used.

### All options

```
usage: generate_pptx.py [-h] [--static STATIC] [--data DATA] [--logos LOGOS]
                        [--template TEMPLATE] [--output OUTPUT]
                        [--title TITLE] [--subtitle SUBTITLE]
                        [--source SOURCE] [--strict]

options:
  --static STATIC       Categories file (default: static_categories.yml)
  --data DATA           Project data (default: data.yml)
  --logos LOGOS         Logo folder (default: logos)
  --template TEMPLATE   Slide template (default: tools/templates/sdv-template.pptx);
                        if the file does not exist, a plain slide is used
  --output, -o OUTPUT   Output file (default: build/sdv-landscape.pptx)
  --title TITLE         Slide title (default: "Eclipse SDV project landscape")
  --subtitle SUBTITLE   Orange line under the title (default: "ALL PROJECTS ARE ECLIPSE PROJECTS")
  --source SOURCE       Note at the bottom right; {date} is replaced with today's date
                        (default: "Source: eclipse-sdv-landscape.github.io ({date})")
  --strict              Exit with code 1 if there were warnings
```

## Tech radar

The tech radar shows Eclipse SDV projects and technologies from the wider SDV
ecosystem in four rings, in the style of the
[Thoughtworks Technology Radar](https://www.thoughtworks.com/radar):

| Ring | Meaning |
|---|---|
| **Production-ready** | Mature and released; ready for use in products |
| **Pilot** | Stable releases; prove it in pilots and evaluation projects |
| **Explore** | Early or new; worth exploring and following |
| **Caution** | No recent releases or archived; check carefully before new use |

It is published next to the landscape at
<https://eclipse-sdv-landscape.github.io/sdv-landscape/radar/>, and with each
PR preview at `<preview URL>/radar/`.

### How entries get their ring

- **Eclipse SDV projects** come from `data.yml`. Their ring is computed from
  the Eclipse project phase and the GitHub releases:
  - *Caution*: phase Archived, or no release for more than 24 months
  - *Production-ready*: phase Regular (or Mature) and a stable release (1.0 or
    later, no pre-release) within the last 18 months
  - *Pilot*: a stable release within the last 18 months, still incubating
  - *Explore*: everything else (no releases yet, or only pre-1.0 releases)

  The reasons are shown on every entry. The quadrant follows the landscape
  category (mapping in `radar.yml`).
- **Overrides:** reviewers can replace a computed ring (or quadrant) in the
  `overrides` list of [`radar.yml`](radar.yml). Every override needs a
  `rationale`, which is shown on the radar; overrides without one are ignored.
- **Other Eclipse projects** (outside the SDV working group) are listed by id
  under `eclipse_projects` in `radar.yml`. Their ring is computed with the same
  rules, from the data in `radar/eclipse-projects.yml` (see below).
- **External technologies** (not Eclipse projects) are listed under
  `external` in `radar.yml`, with quadrant, ring, description and rationale.
  `related` links an entry to other radar entries.

The thresholds, quadrants and ring texts are set in `radar.yml`.

### Editions (twice a year)

The radar is published in editions, for example `2027-H1`. Until an edition is
frozen, the site shows it as a **draft** that is recomputed from the current
data. A frozen edition does not change any more, and the next edition shows
which entries are **new** or **moved** compared with it.

1. In a branch, set `edition:` in `radar.yml` to the new edition (for example
   `2027-H2`). Regenerate `data.yml` and rerun `tools/rate_eclipse_projects.py`
   first, so releases are current.
2. Open a pull request. Review the draft in the PR preview (`<preview URL>/radar/`)
   and add overrides with rationales, or external technologies, where needed.
3. When the review is done, freeze the edition in the same pull request and
   merge it:

   ```shell
   python ./tools/generate_radar.py --freeze
   ```

   This saves `radar/editions/<edition>.json`, which the site then shows.

### Rating all Eclipse projects

`tools/rate_eclipse_projects.py` reads all projects from the
[Eclipse projects API](https://projects.eclipse.org/api/projects), skips
archived projects and those of the SDV working group, and rates the rest for
SDV relevance (0–100):

- **Relevance (0–60):** keywords in name, summary and tags (vehicle, embedded
  and real-time, middleware, diagnostics, OTA, simulation, functional safety,
  ...), the *Automotive* and *IoT and Edge* technology types and the Automotive
  top-level project.
- **Health (0–40):** project phase, age of the newest release (Eclipse release
  records and the latest GitHub releases of the project's repositories) and
  whether code repositories exist.

It writes `radar/eclipse-projects.yml` (read by the radar generator) and the
report [`radar/eclipse-projects.md`](radar/eclipse-projects.md), grouped into
tiers A, B and C. Run it before each edition and add projects from the report
to `eclipse_projects` in `radar.yml`:

```shell
GITHUB_TOKEN=$(gh auth token) python ./tools/rate_eclipse_projects.py
```

```powershell
$env:GITHUB_TOKEN = gh auth token; python ./tools/rate_eclipse_projects.py
```

Without `GITHUB_TOKEN`, only the Eclipse release records are used, and
projects that release only on GitHub look older than they are. Some projects
publish neither (for example only tags); check their newest release in the
report and use an override where the computed ring is wrong.

### Export for Build Your Own Radar

Every build also writes the radar in the format of Thoughtworks'
[Build Your Own Radar](https://github.com/thoughtworks/build-your-own-radar)
(BYOR): `byor.csv` and `byor.json`, published next to the radar
(`…/sdv-landscape/radar/byor.csv`). Each row has `name`, `ring`, `quadrant`,
`isNew`, `status` (New / Moved In / Moved Out / No Change) and an HTML
`description` that contains the description, rationale, computed-ring reasons
and links.

The public BYOR at radar.thoughtworks.com only accepts Thoughtworks' ring and
quadrant names, so use a self-hosted BYOR with the SDV names. The ring and
quadrant settings are in [`radar/byor.env`](radar/byor.env). Generate the
radar first (`python ./tools/generate_radar.py`), then start BYOR from the
repository root, with the command for your shell:

#### macOS, Linux

```shell
docker run --rm -p 8080:80 --env-file radar/byor.env \
  -v "$PWD/build/radar:/opt/build-your-own-radar/files" \
  wwwthoughtworks/build-your-own-radar:latest
```

#### Git Bash (Windows)

Git Bash rewrites paths in Docker arguments; `MSYS_NO_PATHCONV=1` and a
Windows path (`pwd -W`) prevent that:

```shell
MSYS_NO_PATHCONV=1 docker run --rm -p 8080:80 --env-file radar/byor.env \
  -v "$(pwd -W)/build/radar:/opt/build-your-own-radar/files" \
  wwwthoughtworks/build-your-own-radar:latest
```

#### PowerShell (Windows)

```powershell
docker run --rm -p 8080:80 --env-file radar/byor.env `
  -v "${PWD}\build\radar:/opt/build-your-own-radar/files" `
  wwwthoughtworks/build-your-own-radar:latest
```

The settings are in an env file because Windows PowerShell 5.1 removes the
double quotes from `-e 'RINGS=["..."]'` arguments, which breaks the JSON.

BYOR builds itself when the container starts; wait until it serves pages
(about a minute).

Then open <http://localhost:8080> and enter
`http://localhost:8080/files/byor.csv` (or the published `byor.csv` URL), or
open the radar directly with
<http://localhost:8080/?documentId=http%3A%2F%2Flocalhost%3A8080%2Ffiles%2Fbyor.csv>.
BYOR itself is licensed under the AGPL-3.0 and is not part of this repository.

### Generate the radar locally

Requires Python 3.9 or newer and PyYAML (`pip install pyyaml`).

```shell
python ./tools/generate_radar.py
```

This writes `build/radar/index.html` (open it in a browser),
`build/radar/radar.json` and the BYOR export (`byor.csv`, `byor.json`). Options:

```
  --config FILE      Radar configuration (default: radar.yml)
  --data FILE        Project data (default: data.yml)
  --editions DIR     Frozen editions (default: radar/editions)
  --eclipse-projects FILE  Rated Eclipse projects (default: radar/eclipse-projects.yml)
  --output, -o DIR   Output folder (default: build/radar)
  --freeze           Save the current edition to radar/editions/<edition>.json
  --force            With --freeze: replace an existing frozen edition
  --date YYYY-MM-DD  Compute as of this date instead of today
  --strict           Exit with code 1 if there were warnings
```
