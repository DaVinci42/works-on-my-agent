#!/usr/bin/env python3
"""Clean and reformat EPUB files for EPUB 3.3, WeRead, Apple Books, and Kindle."""

from __future__ import annotations

import argparse
import html
import json
import posixpath
import re
import sys
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import cast

XHTML_NS = "http://www.w3.org/1999/xhtml"
EPUB_NS = "http://www.idpf.org/2007/ops"
OPF_NS = "http://www.idpf.org/2007/opf"
DC_NS = "http://purl.org/dc/elements/1.1/"
XLINK_NS = "http://www.w3.org/1999/xlink"
SVG_NS = "http://www.w3.org/2000/svg"
CONTAINER_NS = "urn:oasis:names:tc:opendocument:xmlns:container"
XML_LANG = "{http://www.w3.org/XML/1998/namespace}lang"

DEFAULT_CSS_PATH = Path(__file__).resolve().parent.parent / "assets" / "style.css"
CONTAINER_XML = """<?xml version="1.0" encoding="utf-8"?>
<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
  <rootfiles>
    <rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/>
  </rootfiles>
</container>
"""

CJK = r"\u2e80-\u2eff\u2f00-\u2fdf\u3040-\u309f\u30a0-\u30fa\u30fc-\u30ff\u3100-\u312f\u3200-\u32ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff"
ANS = r"A-Za-z0-9\u00c0-\u00ff\u0370-\u03ff"
PANGU_RULES: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(rf"([{CJK}])([{ANS}])"), r"\1 \2"),
    (re.compile(rf"([{ANS}])([{CJK}])"), r"\1 \2"),
    (re.compile(rf"([{CJK}])([\(\[\{{])([{ANS}])"), r"\1 \2\3"),
    (re.compile(rf"([{ANS}])([\)\]}}])([{CJK}])"), r"\1\2 \3"),
    (re.compile(rf"([0-9][%°])([{CJK}])"), r"\1 \2"),
    (re.compile(r"[ \t]+([，。！？；：、）】》」』”’])"), r"\1"),
    (re.compile(r"([（【《「『“‘])[ \t]+"), r"\1"),
)
SKIP_PANGU = {"script", "style", "code", "pre", "kbd", "samp", "var"}
FONT_EXTS = {".ttf", ".otf", ".woff", ".woff2", ".eot"}
BRACKET_PAIRS = (
    ("（", "）"),
    ("《", "》"),
    ("【", "】"),
    ("「", "」"),
    ("『", "』"),
    ("“", "”"),
    ("‘", "’"),
)
PROOFREAD_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("残缺汉字年份(疑漏字)", re.compile(r"(?:一|二)[〇○零一二三四五六七八九]{2}年")),
    ("残缺数字年份(疑漏字)", re.compile(r"(?<![0-9])(?:19|20)[0-9] ?年")),
    ("重复标点", re.compile(r"([，。！？；：、])\1+")),
    ("中英括号混配", re.compile(r"（[^）\n]{1,40}\)|\([^)\n]{1,40}）")),
    ("异常替换符/私用区字符", re.compile(r"[\ufffd\ue000-\uf8ff]")),
    ("错位书名号/括号", re.compile(r"《[^》\n]{0,20}[）)】]|（[^《）\n]{0,20}[》】]")),
    (
        "疑似 OCR 夹杂字母/符号",
        re.compile(
            r"[\u4e00-\u9fff][ \t]?[\^~`|\\][ \t]?[\u4e00-\u9fff]|[\u4e00-\u9fff] [a-z] [\u4e00-\u9fff]"
        ),
    ),
    (
        "疑似繁简转换衍字(位元)",
        re.compile(r"[一二两三四五六七八九十这那某每]位元(?![组数])"),
    ),
)
ENG_APOSTROPHE = re.compile(r"(?<=[A-Za-z])’(?=[A-Za-z])")


@dataclass
class TocNode:
    title: str
    href: str
    level: int
    children: list[TocNode] = field(default_factory=list)


class CliArgs(argparse.Namespace):
    input: Path = Path()
    output: Path | None = None
    css: Path = DEFAULT_CSS_PATH
    noteref_symbol: str = "※"
    proofread: str | None = None
    apply_fixes: list[Path] | None = None


def local_name(tag: str) -> str:
    return tag.split("}", 1)[1] if "}" in tag else tag


def pangu(text: str) -> str:
    for pattern, repl in PANGU_RULES:
        text = pattern.sub(repl, text)
    return text


def apply_pangu(elem: ET.Element, skip: bool = False) -> None:
    skip_here = skip or local_name(elem.tag).lower() in SKIP_PANGU
    if not skip_here and elem.text:
        elem.text = pangu(elem.text)
    for child in elem:
        apply_pangu(child, skip_here)
        if not skip_here and child.tail:
            child.tail = pangu(child.tail)


def serialize_xhtml(root: ET.Element) -> bytes:
    ET.register_namespace("", XHTML_NS)
    ET.register_namespace("epub", EPUB_NS)
    ET.register_namespace("svg", SVG_NS)
    ET.register_namespace("xlink", XLINK_NS)
    body = ET.tostring(root, encoding="unicode", xml_declaration=False)
    return f'<?xml version="1.0" encoding="utf-8"?>\n<!DOCTYPE html>\n{body}\n'.encode()


def serialize_opf(root: ET.Element) -> bytes:
    ET.register_namespace("", OPF_NS)
    ET.register_namespace("dc", DC_NS)
    xml_str = ET.tostring(root, encoding="unicode", xml_declaration=False)
    return f'<?xml version="1.0" encoding="utf-8"?>\n{xml_str}\n'.encode()


def is_font(href: str, media_type: str) -> bool:
    mtype = media_type.lower()
    return (
        any(tok in mtype for tok in ("font", "opentype", "truetype"))
        or posixpath.splitext(href)[1].lower() in FONT_EXTS
    )


def is_cover(item_id: str, href: str, props: str, root: ET.Element) -> bool:
    if "calibre:title-page" in props:
        return True
    name_l = f"{item_id} {posixpath.basename(href)}".lower()
    if not any(k in name_l for k in ("cover", "titlepage")):
        return False
    body = root.find(f"{{{XHTML_NS}}}body")
    if body is None:
        return False
    has_media = any(local_name(e.tag).lower() in {"img", "svg"} for e in body.iter())
    return has_media and len("".join(body.itertext()).strip()) < 40


def is_toc_page(item_id: str, href: str, props: str, root: ET.Element) -> bool:
    if "nav" in props.split():
        return True
    body = root.find(f"{{{XHTML_NS}}}body")
    if body is None:
        return False
    name_l = f"{item_id} {posixpath.basename(href)}".lower()
    headings = [
        "".join(e.itertext()).strip()
        for e in body.iter()
        if local_name(e.tag).lower() in {"h1", "h2", "h3"}
    ]
    first_h = re.sub(r"\s+", "", headings[0]).lower() if headings else ""
    hint = any(
        k in name_l for k in ("toc", "contents", "catalog", "mulu")
    ) or first_h in {"目录", "目錄", "contents", "tableofcontents"}
    links = [e for e in body.iter() if local_name(e.tag).lower() == "a"]
    if not hint or len(links) < 3:
        return False
    all_len = len(re.sub(r"\s+", "", "".join(body.itertext())))
    link_len = len(re.sub(r"\s+", "", "".join("".join(a.itertext()) for a in links)))
    return all_len > 0 and link_len / all_len > 0.55


def rewrite_refs(
    root: ET.Element, old_doc: str, new_doc: str, remap: dict[str, str]
) -> None:
    old_dir, new_dir = posixpath.dirname(old_doc), posixpath.dirname(new_doc)
    for el in root.iter():
        for attr in ("src", "href", f"{{{XLINK_NS}}}href"):
            val = el.attrib.get(attr)
            if not val or val.startswith(
                ("#", "http://", "https://", "mailto:", "data:")
            ):
                continue
            path_part, sep, frag = val.partition("#")
            target = remap.get(posixpath.normpath(posixpath.join(old_dir, path_part)))
            if target:
                rel = posixpath.relpath(target, new_dir or ".")
                el.attrib[attr] = f"{rel}{sep}{frag}" if sep else rel


def normalize_head(root: ET.Element) -> None:
    _ = root.attrib.pop("class", None)
    root.attrib[XML_LANG] = "zh-CN"
    root.attrib["lang"] = "zh-CN"
    head = root.find(f"{{{XHTML_NS}}}head")
    if head is None:
        return
    for el in list(head):
        tag = local_name(el.tag).lower()
        if tag == "style" or (
            tag == "link" and el.attrib.get("rel", "").lower() == "stylesheet"
        ):
            head.remove(el)
    link = ET.SubElement(head, f"{{{XHTML_NS}}}link")
    link.attrib.update(
        {"rel": "stylesheet", "type": "text/css", "href": "../Styles/style.css"}
    )
    title_el = head.find(f"{{{XHTML_NS}}}title")
    if title_el is not None and title_el.text:
        title_el.text = pangu(title_el.text)


def clean_classes(cls: str | None) -> str | None:
    if not cls:
        return None
    kept = [
        c
        for c in cls.split()
        if not re.fullmatch(r"calibre\d*", c) and c != "cover-page"
    ]
    return " ".join(kept) or None


def process_xhtml(
    raw: bytes,
    old_path: str,
    new_path: str,
    remap: dict[str, str],
    href_from_oebps: str,
    *,
    cover: bool,
    noteref_symbol: str,
) -> tuple[bytes, list[tuple[int, str, str]], int]:
    root = ET.fromstring(raw)
    rewrite_refs(root, old_path, new_path, remap)
    normalize_head(root)
    body = root.find(f"{{{XHTML_NS}}}body")
    if body is None:
        return serialize_xhtml(root), [], 0
    if cover:
        body.attrib["class"] = "cover-c"
        return serialize_xhtml(root), [], 0

    _ = body.attrib.pop("class", None)
    _ = body.attrib.pop("style", None)
    used_ids = {e.attrib["id"] for e in body.iter() if "id" in e.attrib}
    headings: list[tuple[int, str, str]] = []
    prev_level, sec_num, asides = 0, 0, 0

    for el in body.iter():
        tag = local_name(el.tag).lower()
        _ = el.attrib.pop("style", None)
        if tag == "font":
            el.tag = f"{{{XHTML_NS}}}span"
            for attr in ("face", "color", "size"):
                _ = el.attrib.pop(attr, None)
            tag = "span"

        if tag == "aside":
            asides += 1
            el.tag = f"{{{XHTML_NS}}}blockquote"
            _ = el.attrib.pop(f"{{{EPUB_NS}}}type", None)
            if el.attrib.get("role") in {"doc-footnote", "doc-endnote"}:
                _ = el.attrib.pop("role", None)
            el.attrib["class"] = "note"
            for child in el:
                if local_name(child.tag).lower() == "p":
                    child.tag = f"{{{XHTML_NS}}}div"
                    child.attrib["class"] = "note-p"
            tag = "blockquote"
        else:
            cleaned = clean_classes(el.attrib.get("class"))
            if cleaned:
                el.attrib["class"] = cleaned
            else:
                _ = el.attrib.pop("class", None)
            if (
                noteref_symbol
                and tag == "sup"
                and "noteref" in el.attrib.get("class", "").split()
                and len(el) == 0
                and (el.text or "").strip() in {"注", "註"}
            ):
                el.text = noteref_symbol

        if tag in {"h1", "h2", "h3", "h4", "h5", "h6"}:
            raw_lvl = int(tag[1])
            norm_lvl = (
                1
                if prev_level == 0 and raw_lvl > 1
                else (raw_lvl if prev_level == 0 else min(raw_lvl, prev_level + 1))
            )
            prev_level = norm_lvl
            el.tag = f"{{{XHTML_NS}}}h{norm_lvl}"
            _ = el.attrib.pop("class", None)
            title = pangu(re.sub(r"\s+", " ", "".join(el.itertext())).strip())
            if title:
                if not headings and norm_lvl == 1:
                    href = href_from_oebps
                else:
                    el_id = el.attrib.get("id")
                    if not el_id:
                        sec_num += 1
                        while f"sec-{sec_num}" in used_ids:
                            sec_num += 1
                        el_id = f"sec-{sec_num}"
                        el.attrib["id"] = el_id
                        used_ids.add(el_id)
                    href = f"{href_from_oebps}#{el_id}"
                headings.append((norm_lvl, title, href))

    apply_pangu(body)
    return serialize_xhtml(root), headings, asides


def build_toc_tree(flat: list[tuple[int, str, str]]) -> list[TocNode]:
    roots: list[TocNode] = []
    stack: list[TocNode] = []
    for level, title, href in flat:
        node = TocNode(title, href, level)
        while stack and stack[-1].level >= level:
            _ = stack.pop()
        (stack[-1].children if stack else roots).append(node)
        stack.append(node)
    return roots


def build_nav_and_ncx(
    roots: list[TocNode],
    uid: str,
    title: str,
    cover_href: str | None,
    first_href: str | None,
) -> tuple[bytes, bytes]:
    def render_ol(nodes: list[TocNode], indent: int = 4) -> list[str]:
        pad = " " * indent
        lines = [f"{pad}<ol>"]
        for n in nodes:
            href, label = html.escape(n.href, quote=True), html.escape(n.title)
            if n.children:
                lines.append(f'{pad}  <li><a href="{href}">{label}</a>')
                lines.extend(render_ol(n.children, indent + 4))
                lines.append(f"{pad}  </li>")
            else:
                lines.append(f'{pad}  <li><a href="{href}">{label}</a></li>')
        lines.append(f"{pad}</ol>")
        return lines

    landmarks = [
        f'      <li><a href="{html.escape(href, quote=True)}" epub:type="{kind}">{lbl}</a></li>'
        for href, kind, lbl in (
            (cover_href, "cover", "封面"),
            (first_href, "bodymatter", "正文"),
        )
        if href
    ]
    lm_xml = (
        '\n  <nav epub:type="landmarks" hidden="">\n    <ol>\n'
        + "\n".join(landmarks)
        + "\n    </ol>\n  </nav>"
        if landmarks
        else ""
    )
    ol_xml = "\n".join(render_ol(roots))
    nav_xml = f"""<?xml version="1.0" encoding="utf-8"?>
<!DOCTYPE html>
<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops" xml:lang="zh-CN" lang="zh-CN">
  <head>
    <title>目录</title>
    <meta http-equiv="Content-Type" content="text/html; charset=utf-8"/>
    <link rel="stylesheet" type="text/css" href="Styles/style.css"/>
  </head>
  <body>
  <nav epub:type="toc" id="toc" role="doc-toc">
    <h1>目录</h1>
{ol_xml}
  </nav>{lm_xml}
  </body>
</html>
""".encode()

    order = 0

    def render_pts(nodes: list[TocNode], indent: int = 4) -> list[str]:
        nonlocal order
        pad = " " * indent
        out: list[str] = []
        for n in nodes:
            order += 1
            out.append(f'{pad}<navPoint id="navPoint-{order}" playOrder="{order}">')
            out.append(
                f"{pad}  <navLabel><text>{html.escape(n.title)}</text></navLabel>"
            )
            out.append(f'{pad}  <content src="{html.escape(n.href, quote=True)}"/>')
            out.extend(render_pts(n.children, indent + 2))
            out.append(f"{pad}</navPoint>")
        return out

    def max_depth(nodes: list[TocNode]) -> int:
        return 0 if not nodes else 1 + max(max_depth(n.children) for n in nodes)

    pts_xml = "\n".join(render_pts(roots))
    ncx_xml = f"""<?xml version="1.0" encoding="utf-8"?>
<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1">
  <head>
    <meta name="dtb:uid" content="{html.escape(uid, quote=True)}"/>
    <meta name="dtb:depth" content="{max(1, max_depth(roots))}"/>
    <meta name="dtb:totalPageCount" content="0"/>
    <meta name="dtb:maxPageNumber" content="0"/>
  </head>
  <docTitle><text>{html.escape(title)}</text></docTitle>
  <navMap>
{pts_xml}
  </navMap>
</ncx>
""".encode()
    return nav_xml, ncx_xml


def proofread_body(chapter: str, body: ET.Element) -> list[tuple[str, int, str, str]]:
    findings: list[tuple[str, int, str, str]] = []
    idx = 0
    for el in body.iter():
        tag = local_name(el.tag).lower()
        if tag not in {"p", "div", "h1", "h2", "h3", "h4", "li"}:
            continue
        if tag == "div" and any(local_name(c.tag).lower() in {"p", "div"} for c in el):
            continue
        text = re.sub(r"\s+", " ", "".join(el.itertext())).strip()
        if not text:
            continue
        idx += 1
        for left, right in BRACKET_PAIRS:
            check_text = ENG_APOSTROPHE.sub("", text) if left == "‘" else text
            lc, rc = check_text.count(left), check_text.count(right)
            if lc != rc and not (
                left in {"“", "「"} and lc == 1 and rc == 0 and text.startswith(left)
            ):
                findings.append(
                    (
                        chapter,
                        idx,
                        f"配对符号不平衡 {left}{right} ({lc}:{rc})",
                        text[:90] + ("…" if len(text) > 90 else ""),
                    )
                )
        for label, pat in PROOFREAD_PATTERNS:
            for m in pat.finditer(text):
                snippet = text[max(0, m.start() - 18) : min(len(text), m.end() + 18)]
                findings.append((chapter, idx, label, f"…{snippet}…"))
    return findings


def unique_dest(folder: str, name: str, used: set[str]) -> str:
    stem, ext = posixpath.splitext(name)
    cand, n = f"{folder}/{name}", 2
    while cand in used:
        cand = f"{folder}/{stem}_{n}{ext}"
        n += 1
    used.add(cand)
    return cand


def load_fixes(paths: list[Path]) -> dict[str, list[tuple[str, str]]]:
    by_file: dict[str, list[tuple[str, str]]] = {}
    for path in paths:
        raw_obj = cast(object, json.loads(path.read_text(encoding="utf-8")))
        if not isinstance(raw_obj, list):
            raise TypeError(f"Fix file must contain a JSON list: {path}")
        for entry in cast(list[object], raw_obj):
            if not isinstance(entry, dict):
                raise TypeError(f"Fix entry must be an object in {path}")
            row = cast(dict[str, object], entry)
            fname, old, new = row.get("file"), row.get("old"), row.get("new")
            if not (
                isinstance(fname, str) and isinstance(old, str) and isinstance(new, str)
            ):
                raise TypeError(
                    f"Invalid fix entry in {path}: requires file/old/new strings"
                )
            by_file.setdefault(fname, []).append((old, new))
    return by_file


def format_epub(
    input_path: Path,
    output_path: Path,
    *,
    css_path: Path = DEFAULT_CSS_PATH,
    noteref_symbol: str = "※",
    proofread_path: Path | None = None,
    fix_paths: list[Path] | None = None,
) -> dict[str, int]:
    stats = {
        "chapters_processed": 0,
        "asides_converted": 0,
        "fonts_removed": 0,
        "toc_pages_removed": 0,
        "toc_entries": 0,
        "toc_depth": 0,
        "fixes_applied": 0,
        "proofread_issues": 0,
    }
    css_bytes = css_path.read_bytes()
    fixes_by_file = load_fixes(fix_paths) if fix_paths else {}

    with zipfile.ZipFile(input_path, "r") as zin:
        container = ET.fromstring(zin.read("META-INF/container.xml"))
        rootfile = container.find(f".//{{{CONTAINER_NS}}}rootfile")
        if rootfile is None or "full-path" not in rootfile.attrib:
            raise ValueError("Invalid EPUB: missing rootfile in META-INF/container.xml")
        opf_path = rootfile.attrib["full-path"]
        opf_dir = posixpath.dirname(opf_path)
        opf = ET.fromstring(zin.read(opf_path))
        manifest = opf.find(f"{{{OPF_NS}}}manifest")
        spine = opf.find(f"{{{OPF_NS}}}spine")
        metadata = opf.find(f"{{{OPF_NS}}}metadata")
        if manifest is None or spine is None:
            raise ValueError("Invalid OPF: missing manifest or spine")
        opf.attrib["version"] = "3.0"

        title_el = metadata.find(f"{{{DC_NS}}}title") if metadata is not None else None
        id_el = (
            metadata.find(f"{{{DC_NS}}}identifier") if metadata is not None else None
        )
        book_title = (
            (title_el.text or "Book").strip() if title_el is not None else "Book"
        )
        book_uid = (
            (id_el.text or "book-id-placeholder").strip()
            if id_el is not None
            else "book-id-placeholder"
        )

        orig = {n: zin.read(n) for n in zin.namelist()}
        used = {
            "OEBPS/content.opf",
            "OEBPS/Styles/style.css",
            "OEBPS/nav.xhtml",
            "OEBPS/toc.ncx",
        }
        items: dict[str, tuple[ET.Element, str, str]] = {}
        remap: dict[str, str] = {}
        old_nav_id: str | None = None
        out_files: dict[str, bytes] = {
            "META-INF/container.xml": CONTAINER_XML.encode(),
            "OEBPS/Styles/style.css": css_bytes,
        }

        for item in list(manifest.findall(f"{{{OPF_NS}}}item")):
            iid, href = item.attrib["id"], item.attrib["href"]
            mtype = item.attrib.get("media-type", "")
            props = item.attrib.get("properties", "")
            old_full = posixpath.normpath(posixpath.join(opf_dir, href))
            if "nav" in props.split():
                old_nav_id = iid
                manifest.remove(item)
                continue
            if mtype in ("application/x-dtbncx+xml", "text/css") or is_font(
                href, mtype
            ):
                if is_font(href, mtype):
                    stats["fonts_removed"] += 1
                manifest.remove(item)
                continue
            folder = (
                "OEBPS/Text"
                if mtype in ("application/xhtml+xml", "text/html")
                else ("OEBPS/Images" if mtype.startswith("image/") else "OEBPS/Misc")
            )
            new_full = unique_dest(folder, posixpath.basename(old_full), used)
            remap[old_full] = new_full
            item.attrib["href"] = posixpath.relpath(new_full, "OEBPS")
            items[iid] = (item, old_full, new_full)
            if folder != "OEBPS/Text" and old_full in orig:
                out_files[new_full] = orig[old_full]

        all_headings: list[tuple[int, str, str]] = []
        findings: list[tuple[str, int, str, str]] = []
        cover_href: str | None = None
        first_href: str | None = None

        for idx, ref in enumerate(list(spine.findall(f"{{{OPF_NS}}}itemref"))):
            idref = ref.attrib["idref"]
            if idref == old_nav_id:
                spine.remove(ref)
                stats["toc_pages_removed"] += 1
                continue
            entry = items.get(idref)
            if entry is None or entry[1] not in orig:
                continue
            item, old_full, new_full = entry
            href_rel = posixpath.relpath(new_full, "OEBPS")
            props = item.attrib.get("properties", "")
            raw = orig[old_full]
            try:
                parsed = ET.fromstring(raw)
            except ET.ParseError:
                out_files[new_full] = raw
                continue

            if idx <= 3 and is_toc_page(idref, href_rel, props, parsed):
                spine.remove(ref)
                manifest.remove(item)
                stats["toc_pages_removed"] += 1
                continue
            if is_cover(idref, href_rel, props, parsed):
                cover_href = href_rel
                out_files[new_full], _, _ = process_xhtml(
                    raw,
                    old_full,
                    new_full,
                    remap,
                    href_rel,
                    cover=True,
                    noteref_symbol=noteref_symbol,
                )
                continue

            first_href = first_href or href_rel
            new_bytes, ch_heads, asides = process_xhtml(
                raw,
                old_full,
                new_full,
                remap,
                href_rel,
                cover=False,
                noteref_symbol=noteref_symbol,
            )
            file_fixes = fixes_by_file.get(new_full, [])
            if file_fixes:
                text = new_bytes.decode("utf-8")
                for old_s, new_s in file_fixes:
                    cnt = text.count(old_s)
                    if cnt != 1:
                        raise ValueError(
                            f"Fix mismatch in {new_full}: expected 1 match, got {cnt} for {old_s[:40]!r}"
                        )
                    text = text.replace(old_s, new_s, 1)
                    stats["fixes_applied"] += 1
                _ = ET.fromstring(text.encode())
                new_bytes = text.encode()
            out_files[new_full] = new_bytes
            all_headings.extend(ch_heads)
            stats["asides_converted"] += asides
            stats["chapters_processed"] += 1
            if proofread_path is not None:
                body = ET.fromstring(new_bytes).find(f"{{{XHTML_NS}}}body")
                if body is not None:
                    ch_name = (
                        ch_heads[0][1] if ch_heads else posixpath.basename(new_full)
                    )
                    findings.extend(proofread_body(ch_name, body))

        toc_roots = build_toc_tree(all_headings)

        def count_tree(nodes: list[TocNode]) -> tuple[int, int]:
            if not nodes:
                return 0, 0
            sub = [count_tree(n.children) for n in nodes]
            return sum(1 + c for c, _ in sub), 1 + max(d for _, d in sub)

        stats["toc_entries"], stats["toc_depth"] = count_tree(toc_roots)
        out_files["OEBPS/nav.xhtml"], out_files["OEBPS/toc.ncx"] = build_nav_and_ncx(
            toc_roots, book_uid, book_title, cover_href, first_href
        )
        for attrs in (
            {"id": "style_css", "href": "Styles/style.css", "media-type": "text/css"},
            {
                "id": "nav",
                "href": "nav.xhtml",
                "media-type": "application/xhtml+xml",
                "properties": "nav",
            },
            {"id": "ncx", "href": "toc.ncx", "media-type": "application/x-dtbncx+xml"},
        ):
            _ = ET.SubElement(manifest, f"{{{OPF_NS}}}item", attrs)
        spine.attrib["toc"] = "ncx"
        out_files["OEBPS/content.opf"] = serialize_opf(opf)

        output_path.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(output_path, "w") as zout:
            zout.writestr(
                "mimetype", b"application/epub+zip", compress_type=zipfile.ZIP_STORED
            )
            for name in sorted(out_files):
                zout.writestr(name, out_files[name], compress_type=zipfile.ZIP_DEFLATED)

    if proofread_path is not None:
        stats["proofread_issues"] = len(findings)
        lines = [
            "# EPUB 校对报告（只读扫描，未自动修改正文）",
            "",
            f"共检出 **{len(findings)}** 处疑似问题：",
            "",
        ]
        cur = ""
        for ch, pidx, issue, excerpt in findings:
            if ch != cur:
                cur = ch
                lines.extend([f"## {ch}", ""])
            lines.append(f"- **第 {pidx} 段**｜`{issue}`：{excerpt}")
        _ = proofread_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    return stats


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Clean and reformat EPUB for WeRead, Apple Books, and Kindle."
    )
    _ = parser.add_argument("input", type=Path, help="Input .epub file")
    _ = parser.add_argument(
        "-o",
        "--output",
        type=Path,
        help="Output .epub path (default: <input>.formatted.epub)",
    )
    _ = parser.add_argument(
        "--css", type=Path, default=DEFAULT_CSS_PATH, help="Custom CSS file path"
    )
    _ = parser.add_argument(
        "--noteref-symbol",
        default="※",
        help="Replacement symbol for 注/註 markers (default: ※)",
    )
    _ = parser.add_argument(
        "--proofread",
        nargs="?",
        const="__AUTO__",
        default=None,
        help="Write proofreading report .md",
    )
    _ = parser.add_argument(
        "--apply-fixes",
        nargs="+",
        type=Path,
        default=None,
        help="JSON fix file(s) with [{file, old, new}] to apply with strict unique-match and XML checks",
    )
    args = parser.parse_args(namespace=CliArgs())

    if not args.input.exists():
        print(f"Error: file not found: {args.input}", file=sys.stderr)
        return 1
    out_path = args.output or args.input.with_name(f"{args.input.stem}.formatted.epub")
    pr_path = (
        None
        if args.proofread is None
        else (
            out_path.with_suffix(".proofread.md")
            if args.proofread == "__AUTO__"
            else Path(args.proofread)
        )
    )
    stats = format_epub(
        args.input,
        out_path,
        css_path=args.css,
        noteref_symbol=args.noteref_symbol,
        proofread_path=pr_path,
        fix_paths=args.apply_fixes,
    )
    print(f"Output: {out_path}")
    if pr_path is not None:
        print(f"Proofread report: {pr_path}")
    for k, v in stats.items():
        print(f"  {k}: {v}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
