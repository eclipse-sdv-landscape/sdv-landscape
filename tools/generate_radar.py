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
generate_radar.py
=================

Generates the Eclipse SDV tech radar: a self-contained HTML page (radar
picture plus a list of all entries), a JSON file, and an export for
Thoughtworks' Build Your Own Radar (byor.csv / byor.json).

Inputs (all from this repository):

* ``radar.yml``               - edition, quadrants, rings, rules, overrides and
                                external technologies
* ``data.yml``                - Eclipse SDV projects with phase and releases
* ``radar/eclipse-projects.yml`` - other Eclipse projects, rated by
                                ``tools/rate_eclipse_projects.py``
* ``radar/editions/*.json``   - frozen (published) editions

Rings of Eclipse SDV projects are computed from ``data.yml``; an override in
``radar.yml`` (with a rationale) replaces the computed ring.

If the edition named in ``radar.yml`` has been frozen, the frozen edition is
rendered. Otherwise the current state is rendered as a draft, and movement is
shown relative to the last frozen edition.

Usage::

    python tools/generate_radar.py                 # build/radar/index.html
    python tools/generate_radar.py --freeze        # save radar/editions/<edition>.json

Dependencies: PyYAML.
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import html
import json
import math
import re
import sys
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import yaml

REPO = Path(__file__).resolve().parent.parent

QUADRANT_COLORS = ["#E87322", "#6B2278", "#8C6BAA", "#40225F"]
RING_FILLS = ["#EDE4F2", "#F3EDF6", "#F8F5FA", "#FCFBFD"]

WARNINGS: List[str] = []


def warn(msg: str) -> None:
    WARNINGS.append(msg)
    print(f"WARNING: {msg}", file=sys.stderr)


def norm(name: str) -> str:
    return " ".join(str(name or "").replace("™", "").split()).casefold()


def display_name(name: str) -> str:
    """'Eclipse eCAL (enhanced ...)' -> 'eCAL', 'Eclipse BlueChi™' -> 'BlueChi'."""
    s = str(name).replace("™", "").strip()
    s = re.sub(r"\s*\(.*?\)\s*$", "", s) if s.startswith("Eclipse ") else s
    s = re.sub(r"^Eclipse\s+", "", s)
    return s.strip() or str(name).strip()


# --------------------------------------------------------------------------
# Versions and releases
# --------------------------------------------------------------------------
_VERSION = re.compile(r"(?:^|[^0-9])v?\.?(\d+)\.(\d+)(?:\.(\d+))?([-+._]?[A-Za-z][\w.\-]*)?$")
_PRERELEASE = re.compile(r"(alpha|beta|rc|pre|preview|dev|snapshot|nightly|m\d+|milestone)", re.I)


def parse_version(tag: str) -> Optional[Tuple[int, int, bool]]:
    """Return (major, minor, is_prerelease) for tags like v1.2.3, 0.7.2, release/v0.4.1."""
    if not tag:
        return None
    m = _VERSION.search(tag.strip())
    if not m:
        return None
    suffix = m.group(4) or ""
    return int(m.group(1)), int(m.group(2)), bool(_PRERELEASE.search(suffix))


def parse_date(value) -> Optional[dt.date]:
    if not value:
        return None
    if isinstance(value, dt.datetime):
        return value.date()
    if isinstance(value, dt.date):
        return value
    try:
        return dt.datetime.fromisoformat(str(value).replace("Z", "+00:00")).date()
    except ValueError:
        return None


def months_between(a: dt.date, b: dt.date) -> float:
    return (b - a).days / 30.44


def release_facts(item: dict) -> dict:
    """Summarise the releases of a data.yml item."""
    releases = []
    for repo in item.get("repositories") or []:
        rel = repo.get("latest_release")
        if not rel:
            continue
        version = parse_version(rel.get("tag_name") or "")
        if version is None:
            continue  # tags such as 'latest' or 'dev'
        releases.append({
            "tag": rel.get("tag_name"),
            "url": rel.get("url"),
            "date": parse_date(rel.get("published_at")),
            "major": version[0],
            "prerelease": version[2],
        })
    dated = [r for r in releases if r["date"]]
    newest = max(dated, key=lambda r: r["date"]) if dated else None
    stable = [r for r in dated if r["major"] >= 1 and not r["prerelease"]]
    newest_stable = max(stable, key=lambda r: r["date"]) if stable else None
    return {"any": bool(releases), "newest": newest, "newest_stable": newest_stable}


def compute_ring(item: dict, rules: dict, today: dt.date) -> Tuple[str, List[str]]:
    """Return (ring id, reasons) for an Eclipse SDV project."""
    phase = item.get("project") or "unknown"
    facts = release_facts(item)
    reasons = [f"Eclipse project phase: {phase}"]
    recent = rules.get("recent_release_months", 18)
    stale = rules.get("stale_release_months", 24)

    newest, stable = facts["newest"], facts["newest_stable"]
    if newest:
        reasons.append(f"Newest release: {newest['tag']} ({newest['date'].isoformat()})")
    elif facts["any"]:
        reasons.append("Releases without a date (tags only)")
    else:
        reasons.append("No releases yet")
    if stable and stable is not newest:
        reasons.append(f"Newest stable release (1.0 or later): {stable['tag']} ({stable['date'].isoformat()})")

    if phase in rules.get("archived_phases", ["Archived"]):
        reasons.append(f"Phase {phase}")
        return "caution", reasons
    if newest and months_between(newest["date"], today) > stale:
        reasons.append(f"No release for more than {stale} months")
        return "caution", reasons
    stable_recent = stable and months_between(stable["date"], today) <= recent
    if stable_recent and phase in rules.get("mature_phases", ["Regular", "Mature"]):
        reasons.append(f"Mature phase and a stable release within {recent} months")
        return "production-ready", reasons
    if stable_recent:
        reasons.append(f"Stable release within {recent} months, still incubating")
        return "pilot", reasons
    if stable:
        reasons.append(f"No stable release (1.0 or later) within {recent} months")
    elif newest:
        reasons.append("Only pre-1.0 or pre-releases so far")
    return "explore", reasons


# --------------------------------------------------------------------------
# Building the edition
# --------------------------------------------------------------------------
def load_yaml(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8")) or {}


def build_edition(config: dict, data: dict, today: dt.date, eclipse_rated: Optional[dict] = None) -> dict:
    quadrants = config["quadrants"]
    rings = config["rings"]
    ring_ids = [r["id"] for r in rings]
    quadrant_ids = [q["id"] for q in quadrants]
    cat_to_quadrant = {norm(c): q["id"] for q in quadrants for c in q.get("categories", [])}
    rules = config.get("rules", {})

    overrides = {}
    for o in config.get("overrides") or []:
        if not o.get("rationale"):
            warn(f"override for {o.get('name')!r} has no rationale - ignored")
            continue
        if o.get("ring") and o["ring"] not in ring_ids:
            warn(f"override for {o.get('name')!r}: unknown ring {o['ring']!r} - ignored")
            continue
        if o.get("quadrant") and o["quadrant"] not in quadrant_ids:
            warn(f"override for {o.get('name')!r}: unknown quadrant {o['quadrant']!r} - ignored")
            continue
        overrides[norm(o["name"])] = o

    blips: List[dict] = []
    seen = set()
    for cat in data.get("categories") or []:
        for sub in cat.get("subcategories") or []:
            for item in sub.get("items") or []:
                key = norm(item["name"])
                if key in seen:
                    continue  # projects listed in two categories appear once
                seen.add(key)
                quadrant = cat_to_quadrant.get(norm(cat["name"]))
                ov = overrides.get(key, {})
                quadrant = ov.get("quadrant") or quadrant
                if quadrant is None:
                    warn(f"{item['name'].strip()!r}: category {cat['name']!r} has no quadrant in radar.yml - skipped")
                    continue
                ring, reasons = compute_ring(item, rules, today)
                computed = ring
                if ov.get("ring"):
                    ring = ov["ring"]
                facts = release_facts(item)
                newest = facts["newest_stable"] or facts["newest"]
                blips.append({
                    "key": key,
                    "name": " ".join(item["name"].split()),
                    "label": display_name(item["name"]),
                    "source": "eclipse",
                    "quadrant": quadrant,
                    "ring": ring,
                    "computed_ring": computed,
                    "overridden": bool(ov.get("ring")) and ov["ring"] != computed,
                    "rationale": " ".join(str(ov.get("rationale", "")).split()),
                    "reasons": reasons,
                    "description": " ".join(str(item.get("description") or "").split()),
                    "phase": item.get("project"),
                    "url": item.get("homepage_url"),
                    "release": {"tag": newest["tag"], "date": newest["date"].isoformat(), "url": newest["url"]} if newest else None,
                })

    # Eclipse projects outside the SDV working group (rated by tools/rate_eclipse_projects.py)
    rated = {r["id"]: r for r in (eclipse_rated or {}).get("projects", [])}
    for entry in config.get("eclipse_projects") or []:
        entry = {"id": entry} if isinstance(entry, str) else dict(entry)
        rec = rated.get(entry.get("id"))
        if rec is None:
            warn(f"eclipse_projects: {entry.get('id')!r} is not in radar/eclipse-projects.yml "
                 "(run tools/rate_eclipse_projects.py) - skipped")
            continue
        key = norm(rec["name"])
        if key in seen:
            warn(f"eclipse_projects: {rec['name']!r} is already on the radar - skipped")
            continue
        seen.add(key)
        rel = rec.get("latest_release")
        item = {"project": rec.get("state"),
                "repositories": [{"latest_release": {"tag_name": rel["name"], "published_at": rel["date"],
                                                     "url": rel.get("url")}}] if rel else []}
        ov = overrides.get(key, {})
        quadrant = ov.get("quadrant") or entry.get("quadrant") or rec.get("quadrant")
        if quadrant not in quadrant_ids:
            warn(f"eclipse_projects: {rec['name']!r} has an unknown quadrant {quadrant!r} - skipped")
            continue
        ring, reasons = compute_ring(item, rules, today)
        computed = ring
        if ov.get("ring"):
            ring = ov["ring"]
        reasons.append(f"SDV relevance score {rec['score']}/100 (Eclipse project outside the SDV working group)")
        facts = release_facts(item)
        newest = facts["newest_stable"] or facts["newest"]
        blips.append({
            "key": key,
            "name": rec["name"],
            "label": entry.get("label") or display_name(rec["name"]),
            "source": "eclipse-other",
            "quadrant": quadrant,
            "ring": ring,
            "computed_ring": computed,
            "overridden": bool(ov.get("ring")) and ov["ring"] != computed,
            "rationale": " ".join(str(ov.get("rationale", "")).split()),
            "reasons": reasons,
            "description": rec.get("summary") or "",
            "phase": rec.get("state"),
            "url": rec.get("website") or rec.get("url"),
            "release": {"tag": newest["tag"], "date": newest["date"].isoformat(), "url": newest["url"]} if newest else None,
            "related": [str(r) for r in entry.get("related") or []],
        })

    for key in overrides:
        if key not in seen:
            warn(f"override for {overrides[key]['name']!r} does not match any project on the radar")

    for ext in config.get("external") or []:
        key = norm(ext.get("name"))
        problems = [f for f in ("name", "quadrant", "ring", "rationale") if not ext.get(f)]
        if problems:
            warn(f"external entry {ext.get('name')!r} is missing {', '.join(problems)} - skipped")
            continue
        if ext["quadrant"] not in quadrant_ids or ext["ring"] not in ring_ids:
            warn(f"external entry {ext['name']!r} has an unknown quadrant or ring - skipped")
            continue
        if key in seen:
            warn(f"external entry {ext['name']!r} duplicates a project - skipped")
            continue
        seen.add(key)
        blips.append({
            "key": key,
            "name": ext["name"],
            "label": ext.get("label") or ext["name"],
            "source": "external",
            "quadrant": ext["quadrant"],
            "ring": ext["ring"],
            "computed_ring": None,
            "overridden": False,
            "rationale": " ".join(str(ext["rationale"]).split()),
            "reasons": [],
            "description": " ".join(str(ext.get("description") or "").split()),
            "phase": None,
            "url": ext.get("url"),
            "release": None,
            "related": [str(r) for r in ext.get("related") or []],
        })

    # resolve "related" names to radar entries
    by_key = {b["key"]: b for b in blips}
    for b in blips:
        resolved = []
        for name in b.get("related", []):
            target = by_key.get(norm(name))
            if target is None:
                warn(f"{b['name']!r}: related entry {name!r} is not on the radar")
            else:
                resolved.append(target["key"])
        b["related"] = resolved

    return {
        "edition": str(config["edition"]),
        "title": config.get("title", "Eclipse SDV tech radar"),
        "date": today.isoformat(),
        "quadrants": [{"id": q["id"], "name": q["name"]} for q in quadrants],
        "rings": [{"id": r["id"], "name": r["name"], "description": r.get("description", "")} for r in rings],
        "blips": blips,
    }


def load_editions(editions_dir: Path) -> List[dict]:
    editions = []
    if editions_dir.is_dir():
        for f in editions_dir.glob("*.json"):
            try:
                editions.append(json.loads(f.read_text(encoding="utf-8")))
            except json.JSONDecodeError as exc:
                warn(f"cannot read edition {f.name}: {exc}")
    return sorted(editions, key=lambda e: (e.get("date", ""), e.get("edition", "")))


def mark_movement(edition: dict, previous: Optional[dict]) -> None:
    """Set blip['status'] to new / moved-in / moved-out / unchanged."""
    order = [r["id"] for r in edition["rings"]]
    prev = {b["key"]: b for b in (previous or {}).get("blips", [])}
    edition["previous_edition"] = previous.get("edition") if previous else None
    for b in edition["blips"]:
        old = prev.get(b["key"])
        if previous is None:
            b["status"] = "unchanged"
        elif old is None:
            b["status"] = "new"
        elif old["ring"] == b["ring"] or old["ring"] not in order:
            b["status"] = "unchanged"
        else:
            b["status"] = "moved-in" if order.index(b["ring"]) < order.index(old["ring"]) else "moved-out"
            b["previous_ring"] = old["ring"]


def number_blips(edition: dict) -> None:
    q_order = [q["id"] for q in edition["quadrants"]]
    r_order = [r["id"] for r in edition["rings"]]
    edition["blips"].sort(key=lambda b: (q_order.index(b["quadrant"]), r_order.index(b["ring"]), b["label"].casefold()))
    for i, b in enumerate(edition["blips"], 1):
        b["id"] = i


# --------------------------------------------------------------------------
# Rendering
# --------------------------------------------------------------------------
SIZE = 900
CENTER = SIZE / 2
RADIUS = 400
RING_RADII = [0.0, 0.40, 0.62, 0.82, 1.0]  # fractions of RADIUS, centre outwards

# start/end angle (degrees, SVG coordinates: 0 = right, 90 = down) per quadrant position
QUADRANT_ANGLES = [(180, 270), (270, 360), (90, 180), (0, 90)]


def place_blips(n: int, r0: float, r1: float, a0: float, a1: float, size: float) -> Optional[List[Tuple[float, float]]]:
    """Evenly spread n non-overlapping points in an annular sector, or None if they do not fit."""
    if n == 0:
        return []
    d = size * 2 + 5
    slots: List[Tuple[float, float]] = []
    r = max(r0 + d / 2 + 2, d * 1.2)
    while r <= r1 - d / 2 - 2 + 1e-6:
        margin = math.degrees((d * 0.75) / r)
        lo, hi = a0 + margin, a1 - margin
        if hi > lo:
            arc = math.radians(hi - lo) * r
            count = int(arc // d) + 1
            for k in range(count):
                a = lo + (hi - lo) * ((k + 0.5) / count if count > 1 else 0.5)
                slots.append((r, a))
        r += d * 0.9
    if len(slots) < n:
        return None
    # pick n slots spread over the whole sector
    picks = [slots[int((i + 0.5) * len(slots) / n)] for i in range(n)]
    return [(CENTER + rr * math.cos(math.radians(aa)), CENTER + rr * math.sin(math.radians(aa))) for rr, aa in picks]


def esc(s) -> str:
    return html.escape(str(s if s is not None else ""), quote=True)


def render_svg(edition: dict) -> str:
    quadrants, rings = edition["quadrants"], edition["rings"]
    out = [f'<svg id="radar" viewBox="0 0 {SIZE} {SIZE}" role="img" aria-label="{esc(edition["title"])}" xmlns="http://www.w3.org/2000/svg">']
    for i in range(len(rings), 0, -1):
        out.append(f'<circle cx="{CENTER}" cy="{CENTER}" r="{RADIUS * RING_RADII[i]:.1f}" fill="{RING_FILLS[i - 1]}" stroke="#D9CCE3" stroke-width="1.5"/>')
    out.append(f'<line x1="{CENTER - RADIUS}" y1="{CENTER}" x2="{CENTER + RADIUS}" y2="{CENTER}" stroke="#FFFFFF" stroke-width="6"/>')
    out.append(f'<line x1="{CENTER}" y1="{CENTER - RADIUS}" x2="{CENTER}" y2="{CENTER + RADIUS}" stroke="#FFFFFF" stroke-width="6"/>')
    # ring names along the horizontal axis
    for i, ring in enumerate(rings):
        x = CENTER + RADIUS * (RING_RADII[i] + RING_RADII[i + 1]) / 2
        for side in (1, -1):
            xx = CENTER + side * (x - CENTER)
            out.append(f'<text x="{xx:.1f}" y="{CENTER + 4:.1f}" class="ring-label" text-anchor="middle">{esc(ring["name"].upper())}</text>')
    # quadrant names in the corners
    corners = [(14, 30, "start"), (SIZE - 14, 30, "end"), (14, SIZE - 16, "start"), (SIZE - 14, SIZE - 16, "end")]
    for qi, q in enumerate(quadrants):
        x, y, anchor = corners[qi]
        out.append(f'<text x="{x}" y="{y}" class="quadrant-label" fill="{QUADRANT_COLORS[qi]}" text-anchor="{anchor}">{esc(q["name"])}</text>')

    size = 11.0
    while True:
        positions: Dict[int, Tuple[float, float]] = {}
        ok = True
        for qi, q in enumerate(quadrants):
            a0, a1 = QUADRANT_ANGLES[qi]
            for ri, ring in enumerate(rings):
                cell = [b for b in edition["blips"] if b["quadrant"] == q["id"] and b["ring"] == ring["id"]]
                pts = place_blips(len(cell), RADIUS * RING_RADII[ri], RADIUS * RING_RADII[ri + 1], a0, a1, size)
                if pts is None:
                    ok = False
                    break
                for b, p in zip(cell, pts):
                    positions[b["id"]] = p
            if not ok:
                break
        if ok or size <= 6:
            break
        size -= 1
    if not ok:
        warn("too many entries in one ring/quadrant - some blips may overlap")

    q_index = {q["id"]: i for i, q in enumerate(quadrants)}
    for b in edition["blips"]:
        if b["id"] not in positions:
            continue
        x, y = positions[b["id"]]
        color = QUADRANT_COLORS[q_index[b["quadrant"]]]
        title = f'{b["label"]} - {next(r["name"] for r in rings if r["id"] == b["ring"])}'
        out.append(f'<g class="blip" data-id="{b["id"]}" transform="translate({x:.1f},{y:.1f})" tabindex="0"><title>{esc(title)}</title>')
        if b.get("status") == "new":
            out.append(f'<circle r="{size + 4:.1f}" fill="none" stroke="{color}" stroke-width="2"/>')
        if b.get("status") in ("moved-in", "moved-out"):
            s = size + 3
            out.append(f'<path d="M0,{-s:.1f} L{s:.1f},{s * 0.75:.1f} L{-s:.1f},{s * 0.75:.1f} Z" fill="{color}"/>')
        else:
            dash = ' stroke-dasharray="3 2" fill-opacity="0.75"' if b["source"] == "external" else ""
            out.append(f'<circle r="{size:.1f}" fill="{color}" stroke="#FFFFFF" stroke-width="1"{dash}/>')
        out.append(f'<text y="{size * 0.36:.1f}" text-anchor="middle" class="blip-num" style="font-size:{size * 0.95:.1f}px">{b["id"]}</text></g>')
    out.append("</svg>")
    return "\n".join(out)


STATUS_TEXT = {"new": "New", "moved-in": "Moved in", "moved-out": "Moved out"}


def render_entry(b: dict, rings: List[dict], by_key: Dict[str, dict]) -> str:
    ring_names = {r["id"]: r["name"] for r in rings}
    badges = []
    if b.get("status") in STATUS_TEXT:
        extra = f' (was {ring_names.get(b.get("previous_ring"), "")})' if b.get("previous_ring") else ""
        badges.append(f'<span class="badge badge-{b["status"]}">{STATUS_TEXT[b["status"]]}{esc(extra)}</span>')
    if b["source"] == "external":
        badges.append('<span class="badge badge-external">External</span>')
    elif b["source"] == "eclipse-other":
        badges.append('<span class="badge badge-eclipse">Eclipse project</span>')
    if b["overridden"]:
        badges.append('<span class="badge badge-review">Reviewed</span>')
    body = []
    if b["description"]:
        body.append(f'<p>{esc(b["description"])}</p>')
    if b["rationale"]:
        body.append(f'<p class="rationale"><strong>Rationale:</strong> {esc(b["rationale"])}</p>')
    if b["reasons"]:
        heading = "Computed ring" + (f': {esc(ring_names.get(b["computed_ring"], ""))} (replaced by review)' if b["overridden"] else "")
        items = "".join(f"<li>{esc(r)}</li>" for r in b["reasons"])
        body.append(f'<p class="reasons-title">{heading}</p><ul class="reasons">{items}</ul>')
    related = [by_key[k] for k in b.get("related", []) if k in by_key]
    if related:
        refs = ", ".join(f'<a href="#entry-{r["id"]}" class="related" data-id="{r["id"]}">{r["id"]} {esc(r["label"])}</a>' for r in related)
        body.append(f'<p class="links">Related: {refs}</p>')
    links = []
    if b["url"]:
        links.append(f'<a href="{esc(b["url"])}" target="_blank" rel="noopener">Website</a>')
    if b.get("release") and b["release"].get("url"):
        links.append(f'<a href="{esc(b["release"]["url"])}" target="_blank" rel="noopener">Release {esc(b["release"]["tag"])}</a>')
    if links:
        body.append(f'<p class="links">{" · ".join(links)}</p>')
    return (f'<li id="entry-{b["id"]}" data-id="{b["id"]}"><details><summary><span class="num">{b["id"]}</span>'
            f'<span class="name">{esc(b["label"])} {"".join(badges)}</span></summary>{"".join(body)}</details></li>')


# --------------------------------------------------------------------------
# Export for Thoughtworks "Build Your Own Radar" (BYOR)
# --------------------------------------------------------------------------
BYOR_FIELDS = ["name", "ring", "quadrant", "isNew", "status", "description"]
BYOR_STATUS = {"new": "New", "moved-in": "Moved In", "moved-out": "Moved Out"}
SOURCE_TEXT = {"eclipse": "Eclipse SDV project", "eclipse-other": "Eclipse project outside the SDV working group",
               "external": "External technology"}


def byor_rows(edition: dict) -> List[dict]:
    """One row per entry in BYOR's format (name, ring, quadrant, isNew, status, description).

    BYOR draws rings and quadrants in the order they first appear, so rows are
    sorted by ring (centre first) and quadrant. The description is HTML.
    """
    rings = {r["id"]: r["name"] for r in edition["rings"]}
    quadrants = {q["id"]: q["name"] for q in edition["quadrants"]}
    r_order = list(rings)
    q_order = list(quadrants)
    by_key = {b["key"]: b for b in edition["blips"]}
    rows = []
    for b in sorted(edition["blips"], key=lambda b: (r_order.index(b["ring"]), q_order.index(b["quadrant"]), b["id"])):
        parts = [f"<p><em>{esc(SOURCE_TEXT.get(b['source'], ''))}</em></p>"]
        if b["description"]:
            parts.append(f"<p>{esc(b['description'])}</p>")
        if b["rationale"]:
            parts.append(f"<p><strong>Rationale:</strong> {esc(b['rationale'])}</p>")
        if b["reasons"]:
            head = "Computed ring" + (f": {esc(rings.get(b['computed_ring'], ''))} (replaced by review)"
                                      if b["overridden"] else "")
            parts.append(f"<p><strong>{head}</strong></p><ul>" + "".join(f"<li>{esc(r)}</li>" for r in b["reasons"]) + "</ul>")
        related = [by_key[k]["label"] for k in b.get("related", []) if k in by_key]
        if related:
            parts.append(f"<p>Related: {esc(', '.join(related))}</p>")
        links = []
        if b["url"]:
            links.append(f'<a href="{esc(b["url"])}">Website</a>')
        if b.get("release") and b["release"].get("url"):
            links.append(f'<a href="{esc(b["release"]["url"])}">Release {esc(b["release"]["tag"])}</a>')
        if links:
            parts.append("<p>" + " · ".join(links) + "</p>")
        status = b.get("status", "unchanged")
        rows.append({
            "name": b["label"],
            "ring": rings[b["ring"]],
            "quadrant": quadrants[b["quadrant"]],
            "isNew": "TRUE" if status == "new" else "FALSE",
            "status": BYOR_STATUS.get(status, "No Change"),
            "description": "".join(parts),
        })
    return rows


def write_byor(edition: dict, out_dir: Path) -> None:
    rows = byor_rows(edition)
    with (out_dir / "byor.csv").open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=BYOR_FIELDS, quoting=csv.QUOTE_ALL)
        w.writeheader()
        w.writerows(rows)
    (out_dir / "byor.json").write_text(json.dumps(rows, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def render_html(edition: dict, draft: bool) -> str:
    quadrants, rings = edition["quadrants"], edition["rings"]
    by_key = {b["key"]: b for b in edition["blips"]}
    columns = []
    for qi, q in enumerate(quadrants):
        parts = [f'<section class="quadrant"><h2 style="color:{QUADRANT_COLORS[qi]}">{esc(q["name"])}</h2>']
        for r in rings:
            entries = [b for b in edition["blips"] if b["quadrant"] == q["id"] and b["ring"] == r["id"]]
            if not entries:
                continue
            parts.append(f'<h3>{esc(r["name"])}</h3><ol class="entries">')
            parts.extend(render_entry(b, rings, by_key) for b in entries)
            parts.append("</ol>")
        parts.append("</section>")
        columns.append("".join(parts))
    ring_legend = "".join(f'<li><strong>{esc(r["name"])}</strong> – {esc(r["description"])}</li>' for r in rings)
    if draft:
        since = f' Movement is shown compared with edition {esc(edition["previous_edition"])}.' if edition.get("previous_edition") else ""
        banner = (f'<p class="banner">Draft of edition {esc(edition["edition"])}, computed on {esc(edition["date"])} '
                  f'from the current landscape data. It is not reviewed yet.{since}</p>')
    else:
        since = f' compared with edition {esc(edition["previous_edition"])}' if edition.get("previous_edition") else ""
        banner = f'<p class="meta">Edition {esc(edition["edition"])}, published {esc(edition["date"])}. Movement{since}.</p>' if since else \
            f'<p class="meta">Edition {esc(edition["edition"])}, published {esc(edition["date"])}.</p>'

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{esc(edition["title"])} – {esc(edition["edition"])}{" (draft)" if draft else ""}</title>
<style>
:root {{ --dark:#40225F; --purple:#6B2278; --orange:#E87322; --tint:#F3EEF6; --border:#DCD0E6; }}
* {{ box-sizing:border-box; }}
body {{ margin:0; font-family:Inter, "Segoe UI", Roboto, Helvetica, Arial, sans-serif; color:#1A1A1A; background:#fff; }}
header, main, footer {{ max-width:1280px; margin:0 auto; padding:0 24px; }}
header {{ padding-top:28px; }}
h1 {{ color:var(--dark); font-size:2rem; margin:0 0 4px; }}
.subtitle {{ color:var(--orange); font-weight:700; text-transform:uppercase; letter-spacing:.02em; margin:0 0 12px; }}
.banner {{ background:#FFF4E8; border-left:4px solid var(--orange); padding:10px 14px; margin:0 0 8px; }}
.meta {{ color:#595959; margin:0 0 8px; }}
.radar-wrap {{ display:grid; grid-template-columns:minmax(0,1fr) 300px; gap:24px; align-items:start; }}
#radar {{ width:100%; height:auto; max-height:88vh; }}
.ring-label {{ font-size:11px; font-weight:700; fill:#8C7A99; letter-spacing:.05em; }}
.quadrant-label {{ font-size:20px; font-weight:700; }}
.blip {{ cursor:pointer; }}
.blip-num {{ fill:#fff; font-weight:700; pointer-events:none; }}
.blip.active circle, .blip.active path {{ stroke:#1A1A1A; stroke-width:2.5; }}
.dim .blip:not(.active) {{ opacity:.25; }}
.legend {{ background:var(--tint); border-radius:10px; padding:14px 16px; font-size:.9rem; }}
.legend h2 {{ font-size:1rem; color:var(--dark); margin:0 0 8px; }}
.legend ul {{ padding-left:18px; margin:0 0 12px; }}
.legend li {{ margin-bottom:6px; }}
.symbols {{ list-style:none; padding:0 !important; }}
.symbols svg {{ vertical-align:middle; margin-right:6px; }}
.quadrants {{ display:grid; grid-template-columns:repeat(auto-fit, minmax(260px, 1fr)); gap:20px; margin:24px 0; }}
.quadrant {{ background:var(--tint); border-radius:10px; padding:14px 16px; }}
.quadrant h2 {{ font-size:1.15rem; margin:0 0 6px; }}
.quadrant h3 {{ font-size:.8rem; text-transform:uppercase; letter-spacing:.06em; color:#595959; margin:14px 0 6px; }}
.entries {{ list-style:none; padding:0; margin:0; }}
.entries li {{ background:#fff; border:1px solid var(--border); border-radius:8px; margin-bottom:6px; }}
.entries li.active {{ border-color:var(--purple); box-shadow:0 0 0 2px rgba(107,34,120,.25); }}
summary {{ cursor:pointer; padding:6px 10px; display:flex; align-items:flex-start; gap:8px; list-style:none; }}
summary::-webkit-details-marker {{ display:none; }}
.num {{ display:inline-block; min-width:24px; text-align:center; font-weight:700; color:#fff; background:var(--dark); border-radius:12px; font-size:.75rem; padding:2px 6px; }}
.name {{ font-weight:600; flex:1; min-width:0; }}
.num {{ flex:none; margin-top:1px; }}
.badge {{ display:inline-block; font-weight:400; margin:1px 0 1px 4px; font-size:.7rem; border-radius:10px; padding:1px 8px; background:#E9E1EF; color:var(--dark); }}
.badge-new {{ background:#FFE7D3; color:#8A3E00; }}
.badge-moved-in, .badge-moved-out {{ background:#E3F1E7; color:#1D5A2E; }}
.badge-external {{ background:#E6E6E6; color:#333; }}
.badge-eclipse {{ background:#E4E9F7; color:#2A3F7A; }}
details > p, details > ul {{ margin:6px 10px 8px; font-size:.88rem; }}
.reasons-title {{ font-weight:600; color:#595959; margin-bottom:2px !important; }}
.reasons {{ padding-left:30px !important; color:#595959; }}
.rationale {{ background:#FFF9F3; border-radius:6px; padding:6px 8px; }}
.links a {{ color:var(--purple); }}
footer {{ color:#595959; font-size:.8rem; padding-bottom:24px; }}
@media (max-width: 900px) {{ .radar-wrap {{ grid-template-columns:1fr; }} }}
@media print {{ .radar-wrap {{ grid-template-columns:1fr; }} details {{ break-inside:avoid; }} }}
</style>
</head>
<body>
<header>
<h1>{esc(edition["title"])}</h1>
<p class="subtitle">Eclipse SDV projects and the wider SDV ecosystem</p>
{banner}
</header>
<main>
<div class="radar-wrap">
{render_svg(edition)}
<aside class="legend">
<h2>Rings</h2>
<ul>{ring_legend}</ul>
<h2>Symbols</h2>
<ul class="symbols">
<li><svg width="22" height="22" viewBox="-11 -11 22 22"><circle r="8" fill="#6B2278"/></svg>No change</li>
<li><svg width="22" height="22" viewBox="-11 -11 22 22"><circle r="10" fill="none" stroke="#6B2278" stroke-width="2"/><circle r="6.5" fill="#6B2278"/></svg>New in this edition</li>
<li><svg width="22" height="22" viewBox="-11 -11 22 22"><path d="M0,-9 L9,7 L-9,7 Z" fill="#6B2278"/></svg>Moved to another ring</li>
<li><svg width="22" height="22" viewBox="-11 -11 22 22"><circle r="8" fill="#6B2278" fill-opacity=".75" stroke="#fff" stroke-dasharray="3 2"/></svg>External technology</li>
</ul>
<p>Rings of Eclipse projects are computed from their project phase and releases and can be changed by review; external technologies are placed by review. Select an entry for details.</p>
</aside>
</div>
<div class="quadrants">
{"".join(columns)}
</div>
</main>
<footer>
<p>Source: <a href="../">Eclipse SDV landscape</a> · Data: <a href="radar.json">radar.json</a>, for Build Your Own Radar: <a href="byor.csv">byor.csv</a> / <a href="byor.json">byor.json</a> · radar.yml in <a href="https://github.com/eclipse-sdv-landscape/sdv-landscape">eclipse-sdv-landscape/sdv-landscape</a> ·
Copyright© Eclipse Foundation AISBL and contributors. Made available under CC-BY-SA 4.0 International.</p>
</footer>
<script>
(function () {{
  var svg = document.getElementById('radar');
  function entry(id) {{ return document.getElementById('entry-' + id); }}
  function blip(id) {{ return svg.querySelector('.blip[data-id="' + id + '"]'); }}
  function highlight(id, on) {{
    var b = blip(id), e = entry(id);
    if (b) b.classList.toggle('active', on);
    if (e) e.classList.toggle('active', on);
    svg.classList.toggle('dim', on);
  }}
  function open(id) {{
    var e = entry(id);
    if (!e) return;
    e.querySelector('details').open = true;
    e.scrollIntoView({{behavior: 'smooth', block: 'center'}});
  }}
  svg.querySelectorAll('.blip').forEach(function (b) {{
    var id = b.getAttribute('data-id');
    b.addEventListener('mouseenter', function () {{ highlight(id, true); }});
    b.addEventListener('mouseleave', function () {{ highlight(id, false); }});
    b.addEventListener('click', function () {{ open(id); }});
    b.addEventListener('keydown', function (ev) {{ if (ev.key === 'Enter') open(id); }});
  }});
  document.querySelectorAll('a.related').forEach(function (a) {{
    a.addEventListener('click', function (ev) {{ ev.preventDefault(); open(a.getAttribute('data-id')); }});
  }});
  document.querySelectorAll('.entries li').forEach(function (e) {{
    var id = e.getAttribute('data-id');
    e.addEventListener('mouseenter', function () {{ highlight(id, true); }});
    e.addEventListener('mouseleave', function () {{ highlight(id, false); }});
  }});
}})();
</script>
</body>
</html>
"""


# --------------------------------------------------------------------------
# Main
# --------------------------------------------------------------------------
def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Generate the Eclipse SDV tech radar.")
    ap.add_argument("--config", type=Path, default=REPO / "radar.yml")
    ap.add_argument("--data", type=Path, default=REPO / "data.yml")
    ap.add_argument("--editions", type=Path, default=REPO / "radar" / "editions")
    ap.add_argument("--eclipse-projects", type=Path, default=REPO / "radar" / "eclipse-projects.yml",
                    help="rated Eclipse projects (default: radar/eclipse-projects.yml)")
    ap.add_argument("--output", "-o", type=Path, default=REPO / "build" / "radar",
                    help="output folder for index.html, radar.json and the BYOR export (default: build/radar)")
    ap.add_argument("--freeze", action="store_true",
                    help="save the current edition to radar/editions/<edition>.json (publish it)")
    ap.add_argument("--force", action="store_true", help="with --freeze: overwrite an existing frozen edition")
    ap.add_argument("--date", help="compute as of this date (YYYY-MM-DD) instead of today")
    ap.add_argument("--strict", action="store_true", help="exit with code 1 if there were warnings")
    args = ap.parse_args(argv)

    config = load_yaml(args.config)
    today = dt.date.fromisoformat(args.date) if args.date else dt.date.today()
    name = str(config.get("edition", "")).strip()
    if not name:
        print("error: radar.yml has no 'edition'", file=sys.stderr)
        return 1
    safe_name = re.sub(r"[^\w.\-]+", "_", name)
    frozen_file = args.editions / f"{safe_name}.json"

    editions = load_editions(args.editions)
    previous = next((e for e in reversed(editions) if e.get("edition") != name), None)

    if frozen_file.exists() and not (args.freeze and args.force):
        if args.freeze:
            print(f"error: edition {name} is already frozen ({frozen_file}); use --force to replace it", file=sys.stderr)
            return 1
        edition = json.loads(frozen_file.read_text(encoding="utf-8"))
        draft = False
        print(f"info: rendering frozen edition {name}", file=sys.stderr)
    else:
        rated_file = args.eclipse_projects
        eclipse_rated = load_yaml(rated_file) if rated_file.exists() else {}
        edition = build_edition(config, load_yaml(args.data), today, eclipse_rated)
        mark_movement(edition, previous)
        number_blips(edition)
        draft = not args.freeze
        if args.freeze:
            args.editions.mkdir(parents=True, exist_ok=True)
            frozen_file.write_text(json.dumps(edition, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
            print(f"froze edition {name} -> {frozen_file}")

    args.output.mkdir(parents=True, exist_ok=True)
    (args.output / "index.html").write_text(render_html(edition, draft), encoding="utf-8")
    (args.output / "radar.json").write_text(json.dumps(edition, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    write_byor(edition, args.output)

    counts = {r["id"]: sum(1 for b in edition["blips"] if b["ring"] == r["id"]) for r in edition["rings"]}
    summary = ", ".join(f"{r['name']}: {counts[r['id']]}" for r in edition["rings"])
    print(f"wrote {args.output / 'index.html'} ({'draft' if draft else 'edition'} {name}; {summary})")
    return 1 if (args.strict and WARNINGS) else 0


if __name__ == "__main__":
    sys.exit(main())
