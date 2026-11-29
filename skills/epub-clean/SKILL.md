---
name: epub-clean
description: Clean and reformat EPUB ebooks for EPUB 3.3 compliance and cross-reader compatibility across WeRead (微信读书), Apple Books, and Kindle, plus optional non-destructive OCR/typo proofreading. Use whenever the user asks to "清洗 EPUB", "排版 EPUB", "重排电子书", "修复微信读书 EPUB 注释/排版", "clean epub", "format epub", or prepare an EPUB with left alignment, no first-line indent, no text colors, no embedded fonts, inline notes, multi-level TOC, Pangu spacing, and proofreading.
---

# EPUB Clean

Reformat an EPUB into a single cross-reader package compatible with **WeRead (微信读书)**, **Apple Books**, and **Kindle** using the bundled zero-dependency script and stylesheet.

## What It Applies

1. **Canonical EPUB 3.3 / OEBPS layout** (required by WeRead's C++ layout engine; reference: [weread-epub-style](https://github.com/ShannonChenCHN/weread-epub-style)):
   - `mimetype` stored uncompressed first, `META-INF/container.xml` -> `OEBPS/content.opf`.
   - `OEBPS/Styles/style.css`, `OEBPS/Text/*.xhtml` (with `<!DOCTYPE html>` and `xml:lang="zh-CN"`), `OEBPS/Images/*`, `OEBPS/nav.xhtml`, and `OEBPS/toc.ncx`.
2. **WeRead + Apple Books + Kindle single-CSS compatibility** (`assets/style.css`):
   - Strictly flat single-selector CSS rules with a space after every colon; no inline `style="..."` and no `currentColor`.
   - `p { text-align: left; margin: 0; }` for WeRead (which injects its own base paragraph gap), plus a trailing `body p { text-indent: 0; margin-bottom: 0.6em; }` ignored by WeRead and applied by Apple Books and Kindle.
3. **Personal typography & hygiene rules**:
   - Left-aligned text, no first-line indent, and no text `color` anywhere (follows light/sepia/dark reader themes).
   - Strip all embedded font files (`.ttf`/`.otf`/`.woff*`), `@font-face`/`font-family`, and legacy `<font>` tags.
   - Convert `<aside>` notes to `<blockquote class="note">` (left gray border `#999999`) with `<div class="note-p">` (`font-size: 0.85em`), and replace unnumbered `注`/`註` superscripts with uncolored `※` (`U+203B`).
   - Normalize skipped heading levels (`h1` -> `h2` -> `h3`), rebuild multi-level (non-flat) `nav.xhtml` and `toc.ncx`, and remove front-matter TOC pages from `<spine>`.
   - Apply Pangu spacing between CJK and Latin/digit characters in text nodes.
   - Optional non-destructive `--proofread` report flagging mismatched brackets/quotes, broken years, repeated punctuation, and garbled characters without auto-mutating prose.

## Workflow

1. Locate the target `.epub` file(s) and confirm output path (default: `<input>.formatted.epub`; never overwrite the original unless requested).
2. Run the bundled formatter script from the skill directory:

```bash
python3 "<skill-dir>/scripts/epub_format.py" "/path/to/book.epub" --proofread
```

Optional flags:
- `-o /path/to/out.epub`: custom output path.
- `--noteref-symbol "※"`: override unnumbered note marker symbol.
- `--css /path/to/custom.css`: override bundled `assets/style.css`.
- `--proofread [report.md]`: write Markdown proofreading report (omit flag to skip).
- `--apply-fixes fixes1.json [fixes2.json ...]`: apply verified JSON replacement lists (`[{"file": "OEBPS/Text/ch01.xhtml", "old": "...", "new": "..."}]`) with strict unique-match assertion and XML validation.

3. Verify the generated EPUB:
   - Confirm `chapters_processed`, `asides_converted`, `fonts_removed`, `toc_entries`, `toc_depth`, `fixes_applied`, and `proofread_issues` in command output.
4. Optional deep AI proofreading (only when the user asks to fix OCR/typos):
   - **Shard by single chapter** (never pack multiple large chapters into one subagent) and dispatch parallel subagents to write verified `[{"file", "old", "new", "reason"}]` JSON files to `/tmp/epub_fixes_<ch>.json` instead of printing huge JSON blobs in chat.
   - Preserve regional/dialect variants (e.g., 员警, 讯息, 萤幕, 年分, 身分, 著); fix only high-confidence OCR/punctuation errors and flag ambiguous items separately.
   - Apply all chapter JSON files in one command via `--apply-fixes /tmp/epub_fixes_*.json --proofread` and verify `proofread_issues` drops near zero before delivering `<book>.final.epub`.
5. Remind the user to delete any previously imported same-name copy in WeRead before re-importing so WeRead does not serve cached layout.
