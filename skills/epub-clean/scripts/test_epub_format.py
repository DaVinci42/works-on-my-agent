#!/usr/bin/env python3
"""Offline unit tests for epub_format.py using synthetic EPUB fixtures."""

from __future__ import annotations

import json
import tempfile
import unittest
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

from .epub_format import format_epub, is_font, pangu


def make_synthetic_epub(path: Path) -> None:
    container = (
        '<?xml version="1.0" encoding="utf-8"?>'
        + '<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
        + "<rootfiles>"
        + '<rootfile full-path="content.opf" media-type="application/oebps-package+xml"/>'
        + "</rootfiles></container>"
    )
    opf = (
        '<?xml version="1.0" encoding="utf-8"?>'
        + '<package xmlns="http://www.idpf.org/2007/opf" version="2.0" unique-identifier="uid">'
        + '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">'
        + "<dc:title>Test Book</dc:title>"
        + '<dc:identifier id="uid">urn:isbn:0000000000</dc:identifier>'
        + "<dc:language>zh</dc:language>"
        + "</metadata>"
        + "<manifest>"
        + '<item id="toc_page" href="toc.xhtml" media-type="application/xhtml+xml"/>'
        + '<item id="ch1" href="ch01.xhtml" media-type="application/xhtml+xml"/>'
        + '<item id="css" href="old.css" media-type="text/css"/>'
        + '<item id="f1" href="font.ttf" media-type="font/ttf"/>'
        + "</manifest>"
        + "<spine>"
        + '<itemref idref="toc_page"/>'
        + '<itemref idref="ch1"/>'
        + "</spine></package>"
    )
    toc_xhtml = (
        '<?xml version="1.0" encoding="utf-8"?>'
        + '<html xmlns="http://www.w3.org/1999/xhtml"><head><title>目录</title></head>'
        + "<body><h1>目录</h1>"
        + '<p><a href="ch01.xhtml">第一章</a></p>'
        + '<p><a href="ch01.xhtml#a">第一节</a></p>'
        + '<p><a href="ch01.xhtml#b">第二节</a></p>'
        + "</body></html>"
    )
    ch1_xhtml = (
        '<?xml version="1.0" encoding="utf-8"?>'
        + '<html xmlns="http://www.w3.org/1999/xhtml" class="calibre">'
        + '<head><title>测试1</title><link rel="stylesheet" href="old.css"/></head>'
        + '<body class="cover-page">'
        + '<h1 class="calibre1">第一章Test</h1>'
        + '<h3 class="calibre3">1</h3>'
        + '<p style="color: red; text-indent: 2em;">正文CIB<sup class="noteref">注</sup>和<font face="SimSun">字体</font>。</p>'
        + '<aside class="note"><p>注释内容，写于二○一年，《错位书名）</p></aside>'
        + '<h2 class="calibre1">2</h2>'
        + "<p>第二段。</p>"
        + "</body></html>"
    )
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr(
            "mimetype", b"application/epub+zip", compress_type=zipfile.ZIP_STORED
        )
        zf.writestr("META-INF/container.xml", container)
        zf.writestr("content.opf", opf)
        zf.writestr("old.css", "body { color: #111; font-family: SimSun; }")
        zf.writestr("font.ttf", b"FAKEFONT")
        zf.writestr("toc.xhtml", toc_xhtml)
        zf.writestr("ch01.xhtml", ch1_xhtml)


class TestEpubFormat(unittest.TestCase):
    def test_pangu_spacing(self) -> None:
        self.assertEqual(pangu("中文Test123测试"), "中文 Test123 测试")
        self.assertEqual(pangu("在（括号）里，不加空格"), "在（括号）里，不加空格")

    def test_full_pipeline_and_proofread(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            src = tmp_dir / "in.epub"
            dst = tmp_dir / "out.epub"
            report = tmp_dir / "out.proofread.md"
            make_synthetic_epub(src)

            stats = format_epub(src, dst, proofread_path=report)
            self.assertEqual(stats["chapters_processed"], 1)
            self.assertEqual(stats["asides_converted"], 1)
            self.assertEqual(stats["fonts_removed"], 1)
            self.assertEqual(stats["toc_pages_removed"], 1)
            self.assertEqual(stats["toc_entries"], 3)
            self.assertEqual(stats["toc_depth"], 2)
            self.assertGreaterEqual(stats["proofread_issues"], 2)

            with zipfile.ZipFile(dst, "r") as zf:
                infos = zf.infolist()
                self.assertEqual(infos[0].filename, "mimetype")
                self.assertEqual(infos[0].compress_type, zipfile.ZIP_STORED)
                self.assertFalse(any(is_font(n, "") for n in zf.namelist()))
                self.assertIn("OEBPS/content.opf", zf.namelist())
                self.assertIn("OEBPS/Styles/style.css", zf.namelist())
                self.assertIn("OEBPS/nav.xhtml", zf.namelist())
                self.assertIn("OEBPS/toc.ncx", zf.namelist())

                ch1 = zf.read("OEBPS/Text/ch01.xhtml").decode("utf-8")
                self.assertIn("<!DOCTYPE html>", ch1)
                self.assertIn("../Styles/style.css", ch1)
                self.assertIn('<blockquote class="note">', ch1)
                self.assertIn('<div class="note-p">', ch1)
                self.assertIn('<sup class="noteref">※</sup>', ch1)
                self.assertIn("第一章 Test", ch1)
                self.assertIn("正文 CIB", ch1)
                self.assertIn("<span>字体</span>", ch1)
                self.assertNotIn("<aside", ch1)
                self.assertNotIn("<font", ch1)
                self.assertNotIn("style=", ch1)
                self.assertIn('<h2 id="sec-1">1</h2>', ch1)

                nav = zf.read("OEBPS/nav.xhtml").decode("utf-8")
                self.assertIn("Text/ch01.xhtml#sec-1", nav)
                _ = ET.fromstring(zf.read("OEBPS/content.opf"))
                _ = ET.fromstring(zf.read("OEBPS/toc.ncx"))

            report_text = report.read_text(encoding="utf-8")
            self.assertIn("残缺汉字年份", report_text)
            self.assertIn("错位书名号/括号", report_text)

            # Verify --apply-fixes resolves issues and skips false positives (Lion’s, （《...》）)
            fixes_json = tmp_dir / "fixes.json"
            _ = fixes_json.write_text(
                json.dumps(
                    [
                        {
                            "file": "OEBPS/Text/ch01.xhtml",
                            "old": "写于二○一年，《错位书名）",
                            "new": "写于二○一一年（《正确书名》），去‘Lion’s Pub’",
                        }
                    ],
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            dst_fixed = tmp_dir / "out.final.epub"
            report_fixed = tmp_dir / "out.final.md"
            st2 = format_epub(
                src, dst_fixed, proofread_path=report_fixed, fix_paths=[fixes_json]
            )
            self.assertEqual(st2["fixes_applied"], 1)
            self.assertEqual(st2["proofread_issues"], 0)


if __name__ == "__main__":
    _ = unittest.main()
