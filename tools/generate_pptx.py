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
generate_pptx.py
================

Generates a one-slide PowerPoint overview of the Eclipse SDV project landscape
in the Eclipse SDV slide design (category blocks with project "chips" and small
project logos).

Inputs (all from this repository):

* ``static_categories.yml`` - categories, subcategories and their order
* ``data.yml``              - project metadata (logo, homepage URL)
* ``logos/``                - project logo files referenced from ``data.yml``
* ``tools/templates/sdv-template.pptx`` - Eclipse SDV master/layout (footer,
  logo, fonts). Without it, a plain 16:9 slide is used.

Usage::

    python tools/generate_pptx.py --output build/sdv-landscape.pptx

Projects listed in ``static_categories.yml`` but missing from ``data.yml`` are
skipped; projects in ``data.yml`` that are not in ``static_categories.yml`` are
collected in an "Other" block. Both cases are reported as warnings.

Dependencies: python-pptx, PyYAML, Pillow. Optional: cairosvg (to embed real
SVG logos; generated text-only placeholder SVGs are replaced by a dot).
"""

from __future__ import annotations

import argparse
import datetime as dt
import io
import os
import re
import sys
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Tuple
from urllib.parse import unquote

import yaml
from PIL import Image, ImageChops, ImageFont
from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_SHAPE
from pptx.enum.text import MSO_ANCHOR, MSO_AUTO_SIZE, PP_ALIGN
from pptx.oxml.ns import qn
from pptx.util import Emu, Pt

REPO = Path(__file__).resolve().parent.parent

# --------------------------------------------------------------------------
# Design
# --------------------------------------------------------------------------
ORANGE = RGBColor(0xE8, 0x73, 0x22)
LILAC = RGBColor(0x8C, 0x6B, 0xAA)
PURPLE = RGBColor(0x6B, 0x22, 0x78)
DARK = RGBColor(0x40, 0x22, 0x5F)
GREY = RGBColor(0x99, 0x99, 0x99)
TEXT = RGBColor(0x1A, 0x1A, 0x1A)
MUTED = RGBColor(0x59, 0x59, 0x59)
WHITE = RGBColor(0xFF, 0xFF, 0xFF)
TINT = RGBColor(0xF3, 0xEE, 0xF6)
CHIP_BORDER = RGBColor(0xDC, 0xD0, 0xE6)
FONT = "Inter"

# Category label and header colour. Unknown categories get a derived label
# ("A and B" -> "A & B", upper case) and the purple colour.
CATEGORY_STYLE: Dict[str, Tuple[str, RGBColor]] = {
    "Tooling Devops": ("TOOLING & DEVOPS", ORANGE),
    "Example Applications": ("EXAMPLE APPLICATIONS", LILAC),
    "AI": ("AI", LILAC),
    "Service Fabric and Communication": ("SERVICE FABRIC & COMMUNICATION", PURPLE),
    "Runtime and Orchestration": ("RUNTIME & ORCHESTRATION", PURPLE),
    "Distributions and Frameworks": ("DISTRIBUTIONS & FRAMEWORKS", DARK),
    "RTOS": ("RTOS", DARK),
    "Taxonomy": ("Taxonomy", GREY),
    "Other": ("OTHER", GREY),
}

# Slide grid: columns (relative width) holding rows of categories.
# "stack": subcategories one below the other; otherwise small subcategories
# are placed side by side. Categories not listed here are appended to the
# widest column.
LAYOUT = [
    {"width": 1.05, "rows": [["Tooling Devops"]], "stack": {"Tooling Devops"}},
    {
        "width": 2.08,
        "rows": [
            ["Example Applications", "AI"],
            ["Service Fabric and Communication"],
            ["Runtime and Orchestration", "RTOS"],
        ],
    },
    {"width": 1.0, "rows": [["Distributions and Frameworks"], ["Taxonomy"]]},
]

# Slide geometry in inches (template is 10 x 5.625)
SLIDE_W, SLIDE_H = 10.0, 5.625
GRID_L, GRID_R, GRID_T, GRID_B = 0.24, 9.72, 1.15, 4.72
COL_GAP, ROW_GAP = 0.12, 0.12


# --------------------------------------------------------------------------
# Text measurement
# --------------------------------------------------------------------------
def _load_font(bold: bool):
    """Return (PIL font at 100pt, width factor relative to Inter)."""
    suffix = "-Bold" if bold else "-Regular"
    candidates = [
        (f"/usr/share/fonts/opentype/inter/Inter{suffix}.otf", 1.0),
        (f"/usr/share/fonts/truetype/inter/Inter{suffix}.ttf", 1.0),
        (os.path.expandvars(f"%LOCALAPPDATA%/Microsoft/Windows/Fonts/Inter{suffix}.ttf"), 1.0),
        (f"C:/Windows/Fonts/Inter{suffix}.ttf", 1.0),
        ("/usr/share/fonts/truetype/dejavu/DejaVuSans" + ("-Bold" if bold else "") + ".ttf", 0.97),
        ("/usr/share/fonts/truetype/liberation/LiberationSans" + suffix + ".ttf", 1.07),
        ("C:/Windows/Fonts/arial" + ("bd" if bold else "") + ".ttf", 1.07),
        ("/Library/Fonts/Arial" + (" Bold" if bold else "") + ".ttf", 1.07),
    ]
    for path, factor in candidates:
        if os.path.exists(path):
            return ImageFont.truetype(path, 100), factor
    return None, 1.0


_FONTS = {False: _load_font(False), True: _load_font(True)}


def text_width(text: str, pt: float, bold: bool = False) -> float:
    """Approximate rendered width of ``text`` in inches."""
    font, factor = _FONTS[bold]
    if font is None:
        return len(text) * pt * (0.62 if bold else 0.57) / 72
    return font.getlength(text) * factor * pt / 100 / 72


# --------------------------------------------------------------------------
# Data
# --------------------------------------------------------------------------
@dataclass
class Project:
    name: str
    label: str
    url: Optional[str] = None
    logo: Optional[Path] = None


@dataclass
class Subcategory:
    name: str
    projects: List[Project] = field(default_factory=list)


@dataclass
class Category:
    name: str
    subcategories: List[Subcategory] = field(default_factory=list)

    @property
    def projects(self) -> List[Project]:
        return [p for s in self.subcategories for p in s.projects]


def norm(name: str) -> str:
    return re.sub(r"\s+", " ", name.replace("™", "")).strip().casefold()


def display_name(name: str) -> str:
    """'Eclipse eCAL (enhanced ...)' -> 'eCAL', 'Eclipse BlueChi™' -> 'BlueChi'."""
    s = name.replace("™", "").strip()
    s = re.sub(r"\s*\(.*?\)\s*$", "", s)
    s = re.sub(r"^Eclipse\s+", "", s)
    return s.strip() or name.strip()


def find_logo(logo: Optional[str], logos_dir: Path) -> Optional[Path]:
    if not logo:
        return None
    for candidate in (logo, unquote(logo)):
        p = logos_dir / candidate
        if p.is_file():
            return p
    return None


def load_landscape(static_path: Path, data_path: Path, logos_dir: Path) -> List[Category]:
    static = yaml.safe_load(static_path.read_text(encoding="utf-8")) or {}
    data = yaml.safe_load(data_path.read_text(encoding="utf-8")) or {}

    items: Dict[str, dict] = {}
    for cat in data.get("categories", []) or []:
        for sub in cat.get("subcategories", []) or []:
            for item in sub.get("items", []) or []:
                items.setdefault(norm(item["name"]), item)

    def make_project(item: dict) -> Project:
        logo = find_logo(item.get("logo"), logos_dir)
        if item.get("logo") and logo is None:
            warn(f"logo file not found for {item['name']!r}: {item.get('logo')}")
        return Project(
            name=item["name"].strip(),
            label=display_name(item["name"]),
            url=item.get("homepage_url"),
            logo=logo,
        )

    categories: List[Category] = []
    placed = set()
    for cat in static.get("categories", []) or []:
        c = Category(cat["name"].strip())
        for sub in cat.get("subcategories", []) or []:
            s = Subcategory(sub["name"].strip())
            for name in sub.get("items", []) or []:
                item = items.get(norm(name))
                if item is None:
                    warn(f"{name.strip()!r} is in static_categories.yml but not in data.yml - skipped")
                    continue
                placed.add(norm(name))
                s.projects.append(make_project(item))
            if s.projects:
                c.subcategories.append(s)
        if c.subcategories:
            categories.append(c)

    unplaced = [item for key, item in items.items() if key not in placed]
    if unplaced:
        for item in unplaced:
            warn(f"{item['name'].strip()!r} is in data.yml but not in static_categories.yml - shown under 'Other'")
        categories.append(Category("Other", [Subcategory("Other", [make_project(i) for i in unplaced])]))
    return categories


WARNINGS: List[str] = []


def warn(msg: str) -> None:
    WARNINGS.append(msg)
    print(f"WARNING: {msg}", file=sys.stderr)


# --------------------------------------------------------------------------
# Logos
# --------------------------------------------------------------------------
_SVG_DRAWING_TAGS = {"path", "polygon", "polyline", "circle", "ellipse", "line", "image", "use"}


def _is_text_placeholder_svg(path: Path) -> bool:
    """True for generated logos that only contain a background and text."""
    try:
        root = ET.parse(path).getroot()
    except ET.ParseError:
        return False
    tags = {el.tag.rsplit("}", 1)[-1] for el in root.iter()}
    return not (tags & _SVG_DRAWING_TAGS)


def _trim(img: Image.Image) -> Image.Image:
    """Crop transparent and white margins."""
    img = img.convert("RGBA")
    bg = Image.new("RGBA", img.size, (255, 255, 255, 255))
    flat = Image.alpha_composite(bg, img).convert("RGB")
    diff = ImageChops.difference(flat, Image.new("RGB", img.size, (255, 255, 255)))
    bbox = ImageChops.add(diff, diff, 2.0, -12).getbbox()
    return img.crop(bbox) if bbox else img


_LOGO_CACHE: Dict[Path, Optional[Tuple[bytes, float]]] = {}


def load_logo(path: Optional[Path]) -> Optional[Tuple[bytes, float]]:
    """Return (PNG bytes, aspect ratio w/h) or None if no usable logo."""
    if path is None:
        return None
    if path in _LOGO_CACHE:
        return _LOGO_CACHE[path]
    result = None
    try:
        if path.suffix.lower() == ".svg":
            if _is_text_placeholder_svg(path):
                result = None
            else:
                try:
                    import cairosvg  # optional dependency

                    png = cairosvg.svg2png(url=str(path), output_width=400)
                    img = Image.open(io.BytesIO(png))
                except Exception as exc:  # cairo missing or broken SVG
                    warn(f"cannot render SVG logo {path.name}: {exc}")
                    img = None
                if img is not None:
                    result = _encode(img)
        else:
            with Image.open(path) as img:
                img.load()
                result = _encode(img)
    except Exception as exc:
        warn(f"cannot read logo {path.name}: {exc}")
        result = None
    _LOGO_CACHE[path] = result
    return result


def _encode(img: Image.Image) -> Optional[Tuple[bytes, float]]:
    img = _trim(img)
    if img.width < 2 or img.height < 2:
        return None
    img.thumbnail((300, 300))
    buf = io.BytesIO()
    img.save(buf, "PNG", optimize=True)
    return buf.getvalue(), img.width / img.height


# --------------------------------------------------------------------------
# Layout model (all sizes in inches, multiplied by the global scale)
# --------------------------------------------------------------------------
@dataclass
class Metrics:
    s: float = 1.0

    @property
    def chip_h(self): return 0.24 * self.s
    @property
    def chip_pt(self): return 7.5 * self.s
    @property
    def chip_pad(self): return 0.07 * self.s
    @property
    def logo_h(self): return 0.15 * self.s
    @property
    def logo_max_w(self): return 0.30 * self.s
    @property
    def dot(self): return 0.055 * self.s
    @property
    def gap_x(self): return 0.06 * self.s
    @property
    def gap_y(self): return 0.05 * self.s
    @property
    def head_h(self): return 0.25 * self.s
    @property
    def head_pt(self): return 7.5 * self.s
    @property
    def pad(self): return 0.09 * self.s
    @property
    def sub_h(self): return 0.155 * self.s
    @property
    def sub_pt(self): return 6.5 * self.s
    @property
    def sub_gap(self): return 0.05 * self.s
    @property
    def sub_col_gap(self): return 0.15 * self.s

    def icon_w(self, project: Project) -> float:
        logo = load_logo(project.logo)
        if logo is None:
            return self.dot
        return min(self.logo_h * logo[1], self.logo_max_w)

    def chip_w(self, project: Project) -> float:
        return (self.chip_pad + self.icon_w(project) + 0.05 * self.s
                + text_width(project.label, self.chip_pt) + self.chip_pad + 0.02 * self.s)


def flow(widths: List[float], avail: float, gap: float) -> List[List[int]]:
    """Wrap chip indices into lines."""
    lines: List[List[int]] = []
    cur: List[int] = []
    used = 0.0
    for i, w in enumerate(widths):
        need = w if not cur else used + gap + w
        if cur and need > avail:
            lines.append(cur)
            cur, used = [i], w
        else:
            cur.append(i)
            used = need
    if cur:
        lines.append(cur)
    return lines


def flow_height(n_lines: int, m: Metrics) -> float:
    return n_lines * m.chip_h + max(0, n_lines - 1) * m.gap_y


def show_sub_labels(cat: Category) -> bool:
    return len(cat.subcategories) > 1


def sub_natural_w(cat: Category, sub: Subcategory, m: Metrics) -> float:
    chips = [m.chip_w(p) for p in sub.projects]
    w = sum(chips) + m.gap_x * (len(chips) - 1)
    if show_sub_labels(cat):
        w = max(w, text_width(sub.name, m.sub_pt, bold=True))
    return w


def sub_rows(cat: Category, inner_w: float, m: Metrics, stack: bool) -> List[List[Tuple[Subcategory, float]]]:
    """Group subcategories into rows; returns [(sub, width), ...] per row."""
    rows: List[List[Tuple[Subcategory, float]]] = []
    cur: List[Tuple[Subcategory, float]] = []
    for sub in cat.subcategories:
        nat = min(sub_natural_w(cat, sub, m), inner_w)
        if stack or nat >= inner_w:
            if cur:
                rows.append(cur)
                cur = []
            rows.append([(sub, inner_w)])
            continue
        used = sum(w for _, w in cur) + m.sub_col_gap * len(cur)
        if cur and used + nat > inner_w:
            rows.append(cur)
            cur = []
        cur.append((sub, nat))
    if cur:
        rows.append(cur)
    # spread spare width over the subcategories of each row
    out = []
    for row in rows:
        total = sum(w for _, w in row)
        spare = inner_w - total - m.sub_col_gap * (len(row) - 1)
        out.append([(s, w + spare * (w / total if total else 1 / len(row))) for s, w in row])
    return out


def block_height(cat: Category, width: float, m: Metrics, stack: bool) -> float:
    inner = width - 2 * m.pad
    h = m.head_h + m.pad
    labels = show_sub_labels(cat)
    rows = sub_rows(cat, inner, m, stack)
    for i, row in enumerate(rows):
        row_h = 0.0
        for sub, w in row:
            lines = flow([m.chip_w(p) for p in sub.projects], w, m.gap_x)
            row_h = max(row_h, (m.sub_h if labels else 0) + flow_height(len(lines), m))
        h += row_h + (m.sub_gap if i < len(rows) - 1 else 0)
    return h + m.pad


def block_min_w(cat: Category, m: Metrics) -> float:
    """Narrowest width at which the header and every chip still fit."""
    head = text_width(CATEGORY_STYLE.get(cat.name, (cat.name.upper(),))[0], m.head_pt, True)
    return max([head] + [m.chip_w(p) for p in cat.projects]) + 2 * m.pad


def block_natural_w(cat: Category, m: Metrics) -> float:
    head = text_width(CATEGORY_STYLE.get(cat.name, (cat.name.upper(),))[0], m.head_pt, True) + 2 * m.pad
    widest = max(sub_natural_w(cat, s, m) for s in cat.subcategories) + 2 * m.pad
    return max(head, min(widest, 3.0), 1.0, block_min_w(cat, m))


def split_row(cats: List[Category], inner: float, m: Metrics, stack) -> Tuple[List[float], float]:
    """Share a row's width between its blocks so that the row is as low as possible."""
    def height(widths):
        return max(block_height(c, w, m, c.name in stack) for c, w in zip(cats, widths))

    nat = [block_natural_w(c, m) for c in cats]
    best = [inner * n / sum(nat) for n in nat]
    if len(cats) != 2:
        return best, height(best)
    best_h = height(best)
    mins = [block_min_w(c, m) for c in cats]
    prop = best[0] / inner
    candidates = sorted((f / 100 for f in range(10, 91)), key=lambda f: abs(f - prop))
    for f in candidates:
        widths = [inner * f, inner * (1 - f)]
        if any(w < mn for w, mn in zip(widths, mins)):
            continue
        h = height(widths)
        if h < best_h - 1e-6:
            best, best_h = widths, h
    return best, best_h


@dataclass
class Box:
    cat: Category
    x: float
    y: float
    w: float
    h: float
    stack: bool


def plan(categories: List[Category]) -> Tuple[List[Box], Metrics]:
    by_name = {c.name: c for c in categories}
    columns = [{"width": c["width"], "rows": [[n for n in r if n in by_name] for r in c["rows"]],
                "stack": c.get("stack", set())} for c in LAYOUT]
    for col in columns:
        col["rows"] = [r for r in col["rows"] if r]
    listed = {n for c in LAYOUT for r in c["rows"] for n in r}
    extra = [c.name for c in categories if c.name not in listed]
    if extra:
        widest = max(columns, key=lambda c: c["width"])
        for name in extra:
            if name != "Other":
                warn(f"category {name!r} has no place in LAYOUT - appended to the widest column")
            widest["rows"].append([name])
    columns = [c for c in columns if c["rows"]]

    total_w = GRID_R - GRID_L - COL_GAP * (len(columns) - 1)
    weight = sum(c["width"] for c in columns)
    avail_h = GRID_B - GRID_T

    scale = 1.0
    while True:
        m = Metrics(scale)
        x = GRID_L
        layout = []
        fits = True
        for col in columns:
            cw = total_w * col["width"] / weight
            rows = []
            for row in col["rows"]:
                cats = [by_name[n] for n in row]
                widths, need = split_row(cats, cw - COL_GAP * (len(cats) - 1), m, col["stack"])
                rows.append((cats, widths, need))
            layout.append((x, cw, col, rows))
            if sum(r[2] for r in rows) + ROW_GAP * (len(rows) - 1) > avail_h + 1e-6:
                fits = False
            x += cw + COL_GAP
        if fits or scale <= 0.55:
            if not fits:
                warn("landscape does not fit on one slide even at 55% scale - blocks may overflow")
            break
        scale = round(scale - 0.03, 2)

    # align the bottom row of all multi-row columns, if possible
    multi = [rows for _, _, _, rows in layout if len(rows) > 1]
    if len(multi) > 1:
        bottom = max(rows[-1][2] for rows in multi)
        for rows in multi:
            rest = sum(r[2] for r in rows[:-1]) + ROW_GAP * (len(rows) - 1)
            if rest + bottom <= avail_h:
                cats, widths, _ = rows[-1]
                rows[-1] = (cats, widths, bottom)

    boxes: List[Box] = []
    for x, cw, col, rows in layout:
        heights = [r[2] for r in rows]
        spare = avail_h - sum(heights) - ROW_GAP * (len(rows) - 1)
        if spare > 0:
            # the row with the most projects absorbs the free space
            grow = max(range(len(rows)), key=lambda i: (len(rows) == 1 or i < len(rows) - 1,
                                                       sum(len(c.projects) for c in rows[i][0])))
            heights[grow] += spare
        y = GRID_T
        for (cats, widths, _), h in zip(rows, heights):
            bx = x
            for c, w in zip(cats, widths):
                boxes.append(Box(c, bx, y, w, h, c.name in col["stack"]))
                bx += w + COL_GAP
            y += h + ROW_GAP
    if scale < 1.0:
        print(f"info: scaled content to {scale:.0%} to fit the slide", file=sys.stderr)
    return boxes, m


# --------------------------------------------------------------------------
# Rendering
# --------------------------------------------------------------------------
def E(inches: float) -> Emu:
    return Emu(int(round(inches * 914400)))


def _no_line(shape):
    shape.line.fill.background()


def _style_text(tf, text, pt, color, bold=False, align=PP_ALIGN.LEFT):
    tf.word_wrap = False
    tf.auto_size = MSO_AUTO_SIZE.NONE
    p = tf.paragraphs[0]
    p.alignment = align
    r = p.add_run()
    r.text = text
    r.font.size = Pt(pt)
    r.font.bold = bold
    r.font.name = FONT
    r.font.color.rgb = color
    return r


def add_text(slide, x, y, w, h, text, pt, color, bold=False, align=PP_ALIGN.LEFT, anchor=MSO_ANCHOR.MIDDLE):
    tb = slide.shapes.add_textbox(E(x), E(y), E(w), E(h))
    tf = tb.text_frame
    tf.margin_left = tf.margin_right = tf.margin_top = tf.margin_bottom = 0
    tf.vertical_anchor = anchor
    _style_text(tf, text, pt, color, bold, align)
    return tb


def rounded(slide, shape_type, x, y, w, h, fill, radius, line=None, line_pt=0.75):
    shp = slide.shapes.add_shape(shape_type, E(x), E(y), E(w), E(h))
    shp.fill.solid()
    shp.fill.fore_color.rgb = fill
    if line is None:
        _no_line(shp)
    else:
        shp.line.color.rgb = line
        shp.line.width = Pt(line_pt)
    shp.shadow.inherit = False
    try:
        shp.adjustments[0] = min(0.5, radius / min(w, h))
    except IndexError:
        pass
    shp.text_frame.text = ""
    return shp


def draw_chip(slide, p: Project, x, y, color, m: Metrics) -> float:
    w = m.chip_w(p)
    chip = rounded(slide, MSO_SHAPE.ROUNDED_RECTANGLE, x, y, w, m.chip_h, WHITE, m.chip_h / 2, CHIP_BORDER)
    chip.name = f"Project: {p.label}"
    icon_w = m.icon_w(p)
    tf = chip.text_frame
    tf.margin_left = E(m.chip_pad + icon_w + 0.05 * m.s)
    tf.margin_right = E(m.chip_pad)
    tf.margin_top = tf.margin_bottom = 0
    tf.vertical_anchor = MSO_ANCHOR.MIDDLE
    _style_text(tf, p.label, m.chip_pt, TEXT)
    if p.url:
        chip.click_action.hyperlink.address = p.url

    logo = load_logo(p.logo)
    if logo is None:
        d = m.dot
        dot = slide.shapes.add_shape(MSO_SHAPE.OVAL, E(x + m.chip_pad), E(y + (m.chip_h - d) / 2), E(d), E(d))
        dot.fill.solid()
        dot.fill.fore_color.rgb = color
        _no_line(dot)
        dot.shadow.inherit = False
    else:
        data, aspect = logo
        lw = icon_w
        lh = min(m.logo_h, lw / aspect)
        pic = slide.shapes.add_picture(io.BytesIO(data), E(x + m.chip_pad), E(y + (m.chip_h - lh) / 2), E(lw), E(lh))
        pic.name = f"Logo: {p.label}"
        if p.url:
            pic.click_action.hyperlink.address = p.url
    return w


def draw_block(slide, b: Box, m: Metrics):
    label, color = CATEGORY_STYLE.get(b.cat.name, (b.cat.name.replace(" and ", " & ").upper(), PURPLE))
    r = 0.08 * m.s
    rounded(slide, MSO_SHAPE.ROUNDED_RECTANGLE, b.x, b.y, b.w, b.h, TINT, r).name = f"Category: {b.cat.name}"
    head = rounded(slide, MSO_SHAPE.ROUND_2_SAME_RECTANGLE, b.x, b.y, b.w, m.head_h, color, r)
    try:
        head.adjustments[1] = 0.0
    except IndexError:
        pass
    tf = head.text_frame
    tf.margin_left = tf.margin_right = E(m.pad)
    tf.margin_top = tf.margin_bottom = 0
    tf.vertical_anchor = MSO_ANCHOR.MIDDLE
    _style_text(tf, label, m.head_pt, WHITE, bold=True)

    inner = b.w - 2 * m.pad
    labels = show_sub_labels(b.cat)
    y = b.y + m.head_h + m.pad
    for row in sub_rows(b.cat, inner, m, b.stack):
        x = b.x + m.pad
        row_h = 0.0
        for sub, w in row:
            sy = y
            if labels:
                add_text(slide, x, sy, w, m.sub_h, sub.name, m.sub_pt, DARK, bold=True, anchor=MSO_ANCHOR.TOP)
                sy += m.sub_h
            widths = [m.chip_w(p) for p in sub.projects]
            lines = flow(widths, w, m.gap_x)
            for line in lines:
                cx = x
                for i in line:
                    cx += draw_chip(slide, sub.projects[i], cx, sy, color, m) + m.gap_x
                sy += m.chip_h + m.gap_y
            row_h = max(row_h, sy - m.gap_y - y)
            x += w + m.sub_col_gap
        y += row_h + m.sub_gap


def new_presentation(template: Optional[Path]):
    if template and template.is_file():
        prs = Presentation(str(template))
        # remove any slides shipped with the template
        lst = prs.slides._sldIdLst
        for sld in list(lst):
            prs.part.drop_rel(sld.get(qn("r:id")))
            lst.remove(sld)
        layout = next((l for l in prs.slide_layouts if l.name == "CUSTOM_8"), prs.slide_layouts[0])
        return prs, layout, True
    if template:
        warn(f"template {template} not found - using a plain slide")
    prs = Presentation()
    prs.slide_width, prs.slide_height = E(SLIDE_W), E(SLIDE_H)
    return prs, prs.slide_layouts[6], False


def build(categories: List[Category], output: Path, template: Optional[Path], title: str,
          subtitle: str, source: str) -> None:
    prs, layout, from_template = new_presentation(template)
    slide = prs.slides.add_slide(layout)

    title_shape = None
    for ph in list(slide.placeholders):
        if ph.placeholder_format.type == 1 and title_shape is None:  # TITLE
            title_shape = ph
        else:
            ph._element.getparent().remove(ph._element)
    if title_shape is not None:
        title_shape.left, title_shape.top = E(GRID_L), E(0.3)
        title_shape.width, title_shape.height = E(GRID_R - GRID_L), E(0.5)
        tf = title_shape.text_frame
        tf.margin_left = tf.margin_right = 0
        tf.text = title
        for r in tf.paragraphs[0].runs:
            r.font.size = Pt(22)
    else:
        add_text(slide, GRID_L, 0.3, GRID_R - GRID_L, 0.5, title, 22, DARK, bold=True)
    if subtitle:
        add_text(slide, GRID_L, 0.8, GRID_R - GRID_L, 0.25, subtitle, 10, ORANGE, bold=True)

    boxes, m = plan(categories)
    for b in boxes:
        draw_block(slide, b, m)

    if source:
        add_text(slide, GRID_L, GRID_B + 0.05, GRID_R - GRID_L, 0.18, source, 7, MUTED, align=PP_ALIGN.RIGHT)

    output.parent.mkdir(parents=True, exist_ok=True)
    prs.save(str(output))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[1].strip(),
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--static", type=Path, default=REPO / "static_categories.yml")
    ap.add_argument("--data", type=Path, default=REPO / "data.yml")
    ap.add_argument("--logos", type=Path, default=REPO / "logos")
    ap.add_argument("--template", type=Path, default=REPO / "tools" / "templates" / "sdv-template.pptx")
    ap.add_argument("--output", "-o", type=Path, default=REPO / "build" / "sdv-landscape.pptx")
    ap.add_argument("--title", default="Eclipse SDV project landscape")
    ap.add_argument("--subtitle", default="ALL PROJECTS ARE ECLIPSE PROJECTS")
    ap.add_argument("--source", default="Source: eclipse-sdv-landscape.github.io ({date})",
                    help="footnote at the bottom right; {date} is replaced with today's date")
    ap.add_argument("--strict", action="store_true", help="exit with code 1 if there were warnings")
    args = ap.parse_args(argv)

    categories = load_landscape(args.static, args.data, args.logos)
    if not categories:
        print("error: no projects found", file=sys.stderr)
        return 1
    source = args.source.replace("{date}", dt.date.today().isoformat())
    build(categories, args.output, args.template, args.title, args.subtitle, source)
    n = len({p.name for c in categories for p in c.projects})
    print(f"wrote {args.output} ({n} projects in {len(categories)} categories)")
    return 1 if (args.strict and WARNINGS) else 0


if __name__ == "__main__":
    sys.exit(main())
