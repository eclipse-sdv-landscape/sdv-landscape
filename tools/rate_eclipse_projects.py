# /********************************************************************************
# * Copyright (c) 2026 Contributors to the Eclipse Foundation
# *
# * See the NOTICE file(s) distributed with this work for additional
# * information regarding copyright ownership.
# *
# * This program and the accompanying materials are made available under the
# * terms of the Apache License 2.0 which is available at
# * https://www.apache.org/licenses/LICENSE-2.0
# *
# * SPDX-License-Identifier: Apache-2.0
# ********************************************************************************/
#
"""
rate_eclipse_projects.py
========================

Rates all Eclipse Foundation projects (outside the Eclipse SDV working group)
for their relevance to software-defined vehicles, to find candidates for the
tech radar.

Every non-archived project gets a score from 0 to 100:

* SDV relevance (0-60): keywords in name, summary and tags (vehicle,
  embedded/real-time, middleware, diagnostics, OTA, simulation, safety, ...),
  the "Automotive" / "IoT and Edge" technology types and the Automotive
  top-level project.
* Health (0-40): project phase, age of the newest release (Eclipse project
  release records and, with GITHUB_TOKEN set, the latest GitHub releases of
  the project's repositories) and whether code repositories exist.

Outputs:

* ``radar/eclipse-projects.yml`` - rated candidates (relevance >= --min-relevance)
  with phase and newest release; read by ``generate_radar.py`` for the
  projects listed under ``eclipse_projects`` in ``radar.yml``.
* ``radar/eclipse-projects.md``  - the same as a readable report, by tier.

Usage::

    python tools/rate_eclipse_projects.py
    python tools/rate_eclipse_projects.py --input projects.json   # use a saved API dump

Dependencies: requests, PyYAML.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import sys
import time
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import requests
import yaml

REPO = Path(__file__).resolve().parent.parent
API = "https://projects.eclipse.org/api/projects"
HEADERS = {"User-Agent": "eclipse-sdv-landscape-radar", "Accept": "application/json"}

# (key, label, weight, quadrant, regex) - each group counts once per project
KEYWORD_GROUPS: List[Tuple[str, str, int, str, str]] = [
    ("vehicle", "vehicle / automotive", 18, "platforms",
     r"automotive|vehicles?|cars?|autosar|adas|autonomous driving|automated driving|in-vehicle|ecus?|trucks?"),
    ("embedded", "embedded / real-time", 10, "runtime",
     r"embedded|real[- ]time|rtos|microcontrollers?|mcus?|bare[- ]metal|firmware|scheduling|threadx"),
    ("ota", "software update / OTA", 10, "tooling",
     r"over[- ]the[- ]air|ota|software updates?|firmware updates?|rollouts?"),
    ("comm", "middleware / communication", 8, "communication",
     r"middleware|dds|omg|some/ip|publish[/-]subscribe|pub/sub|zero[- ]copy|ipc|mqtt|messaging|can ?bus|tsn|serializ\w*"),
    ("diag", "diagnostics", 8, "communication", r"diagnostics?|uds|sovd|odx"),
    ("sim", "simulation / digital twin", 8, "tooling",
     r"simulations?|simulators?|co-simulation|digital twins?|fmi|fmu|scenarios?"),
    ("mobility", "mobility / traffic", 8, "platforms", r"mobility|traffic|fleets?|charging|e-?mobility|v2x|driver"),
    ("safety", "functional safety", 8, "tooling",
     r"functional safety|iso ?26262|safety[- ]critical|asil|safety"),
    ("mbse", "systems engineering / architecture", 6, "tooling",
     r"mbse|sysml|systems engineering|system modeling|architecture model\w*|requirements|capella|multi[- ]?core"),
    ("edge", "edge / containers / orchestration", 5, "runtime",
     r"edge|containers?|orchestration|kubernetes|workloads?"),
    ("security", "security / supply chain", 5, "tooling",
     r"security|sbom|supply chain|cyber\w*|attestation|secure boot|encryption"),
    ("ai", "AI / ML", 5, "platforms", r"ai|artificial intelligence|machine learning|ml|llms?|neural"),
    ("robotics", "robotics", 5, "platforms", r"robot\w*|ros ?2?"),
    ("test", "testing / verification", 4, "tooling", r"testing|verification|validation|hil|test automation"),
    ("iot", "IoT / devices", 3, "runtime", r"iot|internet of things|devices?|sensors?"),
    ("hmi", "HMI / UI", 3, "platforms", r"hmi|user interfaces?|graphics|dashboard"),
    ("data", "dataspaces", 3, "platforms", r"dataspaces?|data spaces?|connectors?"),
    ("rust", "Rust", 3, "tooling", r"rust"),
]
_COMPILED = [(k, lbl, w, q, re.compile(rf"\b(?:{rx})\b", re.I)) for k, lbl, w, q, rx in KEYWORD_GROUPS]

TECH_TYPE_POINTS = {"Automotive": 12, "IoT and Edge": 5}
TOP_LEVEL_POINTS = {"automotive": 12, "iot": 3}


def text_of(value) -> str:
    if isinstance(value, list):
        return " ".join(text_of(v) for v in value)
    if isinstance(value, dict):
        return " ".join(text_of(v) for v in value.values())
    return str(value or "")


def fetch_all_projects(session: requests.Session) -> List[dict]:
    projects, page = [], 1
    while True:
        r = session.get(API, params={"pagesize": 100, "page": page}, timeout=120)
        r.raise_for_status()
        batch = r.json()
        projects.extend(batch)
        print(f"  fetched page {page} ({len(projects)} projects)", file=sys.stderr)
        if len(batch) < 100:
            return projects
        page += 1


def newest_release(session: requests.Session, project_id: str, today: dt.date) -> Optional[dict]:
    """Newest past release from the Eclipse project release records."""
    try:
        r = session.get(f"{API}/{project_id}/releases", timeout=60)
        r.raise_for_status()
        releases = (r.json() or {}).get("releases") or []
    except (requests.RequestException, ValueError) as exc:
        print(f"WARNING: releases of {project_id}: {exc}", file=sys.stderr)
        return None
    past = []
    for rel in releases:
        try:
            date = dt.date.fromisoformat(str(rel.get("date"))[:10])
        except ValueError:
            continue
        if date <= today:  # release records can be planned releases in the future
            past.append((date, rel))
    if not past:
        return None
    date, rel = max(past, key=lambda x: x[0])
    return {"name": rel.get("name"), "date": date.isoformat(), "url": rel.get("url")}


def github_release(session: requests.Session, p: dict, today: dt.date, token: Optional[str],
                   max_repos: int = 10) -> Optional[dict]:
    """Newest GitHub release over the project's repositories (needs GITHUB_TOKEN)."""
    if not token:
        return None
    gh = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"}
    slugs: List[str] = []
    for repo in p.get("github_repos") or []:
        m = re.match(r"https://github\.com/([^/]+/[^/]+?)/?$", str((repo or {}).get("url", "")))
        if m:
            slugs.append(m.group(1))
    org = (p.get("github") or {}).get("org")
    if org and len(slugs) < max_repos:
        try:
            r = session.get(f"https://api.github.com/orgs/{org}/repos",
                            params={"per_page": max_repos, "sort": "pushed", "type": "public"}, headers=gh, timeout=60)
            if r.ok:
                slugs += [x["full_name"] for x in r.json() if not x.get("archived") and x["full_name"] not in slugs]
        except requests.RequestException:
            pass
    newest = None
    for slug in slugs[:max_repos]:
        try:
            r = session.get(f"https://api.github.com/repos/{slug}/releases/latest", headers=gh, timeout=60)
        except requests.RequestException:
            continue
        if not r.ok:
            continue
        rel = r.json()
        date = str(rel.get("published_at") or "")[:10]
        if date and date <= today.isoformat() and (newest is None or date > newest["date"]):
            newest = {"name": rel.get("tag_name"), "date": date, "url": rel.get("html_url")}
    return newest


def relevance(p: dict) -> Tuple[int, List[str], str]:
    text = " ".join([text_of(p.get("name")), text_of(p.get("summary")), text_of(p.get("tags"))])
    score, reasons = 0, []
    per_quadrant: Dict[str, int] = {}
    for key, label, weight, quadrant, rx in _COMPILED:
        if rx.search(text):
            score += weight
            reasons.append(label)
            per_quadrant[quadrant] = per_quadrant.get(quadrant, 0) + weight
    for tt in p.get("technology_types") or []:
        name = tt if isinstance(tt, str) else text_of(tt)
        if name in TECH_TYPE_POINTS:
            score += TECH_TYPE_POINTS[name]
            reasons.append(f"technology type {name}")
    tlp = p.get("top_level_project")
    if tlp in TOP_LEVEL_POINTS:
        score += TOP_LEVEL_POINTS[tlp]
        reasons.append(f"top-level project {tlp}")
    quadrant = max(per_quadrant, key=per_quadrant.get) if per_quadrant else "platforms"
    return min(score, 60), reasons, quadrant


def health(p: dict, release: Optional[dict], today: dt.date) -> Tuple[int, List[str]]:
    score, reasons = 0, []
    state = p.get("state")
    if state in ("Regular", "Mature"):
        score += 20
    elif state == "Incubating":
        score += 10
    reasons.append(f"phase {state}")
    if release:
        age = (today - dt.date.fromisoformat(release["date"])).days / 30.44
        if age <= 18:
            score += 15
        elif age <= 36:
            score += 7
        reasons.append(f"newest release {release['name']} ({release['date']})")
    else:
        reasons.append("no release record")
    if p.get("github_repos") or p.get("gitlab_repos") or (p.get("github") or {}).get("org"):
        score += 5
    return min(score, 40), reasons


def norm(name: str) -> str:
    return " ".join(str(name or "").replace("™", "").replace("®", "").split()).casefold()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Rate Eclipse projects for the SDV tech radar.")
    ap.add_argument("--input", type=Path, help="saved JSON dump of the projects API (skips fetching the list)")
    ap.add_argument("--data", type=Path, default=REPO / "data.yml", help="landscape data; its projects are excluded")
    ap.add_argument("--output", type=Path, default=REPO / "radar" / "eclipse-projects.yml")
    ap.add_argument("--report", type=Path, default=REPO / "radar" / "eclipse-projects.md")
    ap.add_argument("--min-relevance", type=int, default=12,
                    help="only projects with at least this relevance score are kept (default 12)")
    args = ap.parse_args(argv)

    today = dt.date.today()
    token = os.environ.get("GITHUB_TOKEN")
    if not token:
        print("WARNING: GITHUB_TOKEN not set - only Eclipse release records are used; "
              "projects that release only on GitHub look older than they are.", file=sys.stderr)
    session = requests.Session()
    session.headers.update(HEADERS)

    if args.input:
        projects = json.loads(args.input.read_text(encoding="utf-8"))
    else:
        print("Fetching Eclipse projects ...", file=sys.stderr)
        projects = fetch_all_projects(session)

    landscape = set()
    if args.data.exists():
        data = yaml.safe_load(args.data.read_text(encoding="utf-8")) or {}
        landscape = {norm(i["name"]) for c in data.get("categories") or [] for s in c.get("subcategories") or []
                     for i in s.get("items") or []}

    total = len(projects)
    active = [p for p in projects if p.get("state") != "Archived"]
    sdv_ids = {p["project_id"] for p in projects if any(w.get("id") == "sdv" for w in p.get("working_groups") or [])}
    outside = [p for p in active
               if p["project_id"] not in sdv_ids
               and norm(p.get("name")) not in landscape
               # top-level umbrella projects such as "automotive" itself
               and p["project_id"] != p.get("top_level_project")
               # sub-projects of SDV projects, e.g. automotive.ankaios.ankaios-dashboard
               and not any(p["project_id"].startswith(i + ".") for i in sdv_ids)]
    print(f"{total} projects, {len(active)} not archived, {len(outside)} outside the SDV working group",
          file=sys.stderr)

    rated = []
    for p in outside:
        rel_score, rel_reasons, quadrant = relevance(p)
        if rel_score < args.min_relevance:
            continue
        release = newest_release(session, p["project_id"], today)
        gh_release = github_release(session, p, today, token)
        if gh_release and (release is None or gh_release["date"] > release["date"]):
            release = gh_release
        time.sleep(0.1)
        h_score, h_reasons = health(p, release, today)
        rated.append({
            "id": p["project_id"],
            "name": " ".join(str(p.get("name", "")).split()),
            "summary": " ".join(str(p.get("summary") or "").split()),
            "url": p.get("url"),
            "website": p.get("website_url") or None,
            "state": p.get("state"),
            "top_level_project": p.get("top_level_project"),
            "working_groups": [w.get("name") for w in p.get("working_groups") or []],
            "latest_release": release,
            "relevance": rel_score,
            "health": h_score,
            "score": rel_score + h_score,
            "quadrant": quadrant,
            "relevance_reasons": rel_reasons,
            "health_reasons": h_reasons,
        })
    rated.sort(key=lambda r: (-r["score"], r["name"].casefold()))

    args.output.parent.mkdir(parents=True, exist_ok=True)
    header = (f"# Generated by tools/rate_eclipse_projects.py on {today.isoformat()} - do not edit.\n"
              f"# {total} Eclipse projects, {len(outside)} active outside the SDV working group, "
              f"{len(rated)} with relevance >= {args.min_relevance}.\n")
    args.output.write_text(header + yaml.safe_dump({"generated": today.isoformat(), "projects": rated},
                                                   sort_keys=False, allow_unicode=True, width=100),
                           encoding="utf-8")

    tiers = [("A - strong candidates", 65, 101), ("B - possible candidates", 50, 65), ("C - weak candidates", 0, 50)]
    lines = [
        "# Eclipse projects rated for the SDV tech radar",
        "",
        f"Generated by `tools/rate_eclipse_projects.py` on {today.isoformat()} from the "
        f"[Eclipse projects API]({API}). Do not edit; regenerate instead.",
        "",
        f"Of {total} Eclipse projects, {len(active)} are not archived and {len(outside)} of those are outside "
        f"the Eclipse SDV working group. {len(rated)} reach a relevance of at least {args.min_relevance}/60 "
        "and are rated here.",
        "",
        "**Score** = SDV relevance (0–60: keywords, technology type, top-level project) + "
        "health (0–40: phase, newest release from Eclipse release records or GitHub, code repositories). "
        "To put a project on the radar, add its id to `eclipse_projects` in `radar.yml`.",
        "",
    ]
    for title, lo, hi in tiers:
        rows = [r for r in rated if lo <= r["score"] < hi]
        lines += [f"## Tier {title} ({len(rows)})", ""]
        if not rows:
            lines += ["None.", ""]
            continue
        lines += ["| Score | Project | Phase | Newest release | Quadrant | Why relevant |",
                  "|---:|---|---|---|---|---|"]
        for r in rows:
            rel = r["latest_release"]
            rel_txt = f"{rel['name']} ({rel['date']})" if rel else "–"
            lines.append(f"| {r['score']} ({r['relevance']}+{r['health']}) | [{r['name']}]({r['url']}) `{r['id']}` | "
                         f"{r['state']} | {rel_txt} | {r['quadrant']} | {', '.join(r['relevance_reasons'])} |")
        lines.append("")
    args.report.write_text("\n".join(lines), encoding="utf-8")
    print(f"wrote {args.output} and {args.report} ({len(rated)} rated projects)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
