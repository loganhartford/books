#!/usr/bin/env python3
"""
digitize_highlights.py

Given a folder containing:
  - One EPUB file
  - One or more page photos (jpg/jpeg/png/heic), ordered by filename

Produces a Markdown file with all highlights grouped by chapter,
ready to import into Apple Notes on macOS Sequoia+.

Usage:
    python digitize_highlights.py <folder_path> [--output <output.md>]
"""

import anthropic
import argparse
from dotenv import load_dotenv
import pillow_heif
pillow_heif.register_heif_opener()  # enables Pillow to open .heic files
load_dotenv()  # loads ANTHROPIC_API_KEY from .env if present, falls back to env var
import base64
import json
import re
import sys
from pathlib import Path

import ebooklib
from ebooklib import epub
from bs4 import BeautifulSoup
from rapidfuzz import fuzz


# ── Constants ────────────────────────────────────────────────────────────────

IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".heic", ".webp"}
EPUB_EXTENSIONS  = {".epub"}

# A fuzzy match score (0-100) above which we consider a quote found in the epub.
FUZZY_THRESHOLD = 72

# How many characters of epub text to use as a search window around a candidate.
SEARCH_WINDOW = 400

# Minimum characters for a highlight to be considered valid (filters out noise).
MIN_HIGHLIGHT_LEN = 15


# ── EPUB helpers ─────────────────────────────────────────────────────────────

def extract_epub_chapters(epub_path: Path) -> list[dict]:
    """
    Returns a list of chapters in reading order:
      [{"title": str, "text": str, "id": str}, ...]
    """
    book = epub.read_epub(str(epub_path), options={"ignore_ncx": False})

    # Build an ordered spine of document items
    spine_ids = [item_id for item_id, _ in book.spine]
    spine_items = []
    for sid in spine_ids:
        item = book.get_item_with_id(sid)
        if item and item.get_type() == ebooklib.ITEM_DOCUMENT:
            spine_items.append(item)

    # Build title map from TOC (best-effort)
    toc_map = {}  # file_name -> chapter title
    def walk_toc(toc_nodes):
        for node in toc_nodes:
            if isinstance(node, epub.Link):
                # href may contain '#', strip the anchor
                href = node.href.split("#")[0]
                toc_map[href] = node.title
            elif isinstance(node, tuple):
                section, children = node
                href = section.href.split("#")[0]
                toc_map[href] = section.title
                walk_toc(children)
    walk_toc(book.toc)

    chapters = []
    for item in spine_items:
        soup = BeautifulSoup(item.get_content(), "html.parser")
        text = soup.get_text(separator=" ", strip=True)
        if len(text) < 50:          # skip near-empty spine items (cover, etc.)
            continue

        file_name = item.file_name.split("/")[-1]   # normalize path
        title = (
            toc_map.get(item.file_name)
            or toc_map.get(file_name)
            or _infer_title_from_html(soup)
            or f"Section {len(chapters) + 1}"
        )

        chapters.append({
            "title": title,
            "text":  text,
            "id":    item.file_name,
        })

    return chapters


def _infer_title_from_html(soup: BeautifulSoup) -> str | None:
    """Try to pull a heading from the HTML as a fallback chapter title."""
    for tag in ("h1", "h2", "h3"):
        el = soup.find(tag)
        if el and el.get_text(strip=True):
            return el.get_text(strip=True)
    return None


def build_epub_index(chapters: list[dict]) -> list[dict]:
    """
    Returns a flat list of {chapter_index, chapter_title, text_offset, snippet}
    so we can binary-search for where a quote lands.
    (We store the full chapter text on each chapter dict and search linearly —
    good enough for book-sized texts.)
    """
    return chapters  # chapters already contain everything we need


def find_quote_in_epub(quote: str, chapters: list[dict]) -> dict | None:
    """
    Fuzzy-search for `quote` across all chapters.
    Returns {"chapter_index": int, "chapter_title": str, "position": int}
    or None if not found above threshold.
    """
    best = {"score": 0, "chapter_index": -1, "chapter_title": "", "position": -1}
    q = _normalize(quote)

    for ci, ch in enumerate(chapters):
        text = _normalize(ch["text"])
        # Slide a window across the chapter text
        win = len(q) + 60          # a little slack for OCR drift
        step = max(1, len(q) // 3)
        for start in range(0, max(1, len(text) - win + 1), step):
            window = text[start : start + win]
            score = fuzz.partial_ratio(q, window)
            if score > best["score"]:
                best = {
                    "score":         score,
                    "chapter_index": ci,
                    "chapter_title": ch["title"],
                    "position":      start,
                }
                if score == 100:
                    break
        if best["score"] == 100:
            break

    if best["score"] >= FUZZY_THRESHOLD:
        return best
    return None


def _normalize(text: str) -> str:
    """Collapse whitespace and lowercase for more robust matching."""
    return re.sub(r"\s+", " ", text).lower().strip()


# ── Image → highlights via Claude ────────────────────────────────────────────

MAX_IMAGE_PX = 1568   # matches Claude's internal rescale limit — no benefit sending more

def image_to_base64(path: Path) -> tuple[str, str]:
    """
    Opens the image, downscales it so the longest side <= MAX_IMAGE_PX
    (no-op if already smaller), then returns (base64_data, media_type).
    HEIC files are converted to JPEG via Pillow.
    """
    from PIL import Image
    import io

    img = Image.open(path)

    # Convert HEIC / non-RGB modes to JPEG-friendly RGB
    if img.mode not in ("RGB", "L"):
        img = img.convert("RGB")

    # Auto-rotate based on EXIF orientation (common with phone photos)
    try:
        from PIL.ExifTags import TAGS
        exif = img._getexif()
        if exif:
            for tag, val in exif.items():
                if TAGS.get(tag) == "Orientation":
                    rotations = {3: 180, 6: 270, 8: 90}
                    if val in rotations:
                        img = img.rotate(rotations[val], expand=True)
                    break
    except Exception:
        pass  # EXIF not available — not a problem

    # Downscale if needed
    w, h = img.size
    longest = max(w, h)
    if longest > MAX_IMAGE_PX:
        scale = MAX_IMAGE_PX / longest
        img = img.resize((int(w * scale), int(h * scale)), Image.LANCZOS)

    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=85)
    data = base64.standard_b64encode(buf.getvalue()).decode("utf-8")
    return data, "image/jpeg"


TRANSCRIBE_PROMPT = """You are a precise transcription assistant.

This is a photo of a book page. Your job is to extract ONLY the text that has been physically highlighted with a YELLOW highlighter.

Rules:
- Ignore all non-highlighted text. Ignore any pink, blue, or other color marks.
- If there are multiple separate yellow-highlighted sections on the page, return each as a separate item.
- Transcribe the highlighted text exactly as written, including punctuation.
- If a highlight clearly starts or ends mid-sentence (suggesting it continues on another page), note this with a JSON flag.
- Do NOT add commentary, summaries, or any extra text.

Return ONLY a JSON array like this (no markdown, no extra text):
[
  {
    "text": "the exact highlighted text here",
    "truncated_start": false,
    "truncated_end": false
  }
]

If there are no yellow highlights on this page, return an empty array: []
"""


def transcribe_image(client: anthropic.Anthropic, image_path: Path) -> list[dict]:
    """
    Calls Claude vision and returns a list of highlight dicts:
      [{"text": str, "truncated_start": bool, "truncated_end": bool}, ...]
    """
    b64, media_type = image_to_base64(image_path)

    messages = [
        {
            "role": "user",
            "content": [
                {
                    "type":  "image",
                    "source": {
                        "type":       "base64",
                        "media_type": media_type,
                        "data":       b64,
                    },
                },
                {"type": "text", "text": TRANSCRIBE_PROMPT},
            ],
        }
    ]

    try:
        response = client.messages.create(
            model="claude-sonnet-4-20250514",
            max_tokens=1000,
            messages=messages,
        )
    except anthropic.BadRequestError as e:
        if "content filtering" in str(e).lower() or "400" in str(e):
            print(f"  ⚠️  {image_path.name} was blocked by content filter — skipping.")
        else:
            print(f"  ⚠️  Bad request for {image_path.name}: {e} — skipping.")
        return []
    except anthropic.APIError as e:
        print(f"  ⚠️  API error for {image_path.name}: {e} — skipping.")
        return []

    raw = response.content[0].text.strip()
    try:
        highlights = json.loads(raw)
    except json.JSONDecodeError:
        # Sometimes the model wraps in ```json ... ``` despite instructions
        match = re.search(r"\[.*\]", raw, re.DOTALL)
        if match:
            highlights = json.loads(match.group())
        else:
            print(f"  ⚠️  Could not parse response for {image_path.name}, skipping.")
            highlights = []

    # Filter out noise
    return [
        h for h in highlights
        if isinstance(h.get("text"), str) and len(h["text"]) >= MIN_HIGHLIGHT_LEN
    ]


# ── Stitch split highlights ───────────────────────────────────────────────────

def stitch_highlights(all_highlights: list[dict]) -> list[dict]:
    """
    Walk through highlights in order. If highlight[i] has truncated_end=True
    and highlight[i+1] has truncated_start=True, merge their texts.
    """
    if not all_highlights:
        return []

    stitched = []
    i = 0
    while i < len(all_highlights):
        h = all_highlights[i]
        if h.get("truncated_end") and i + 1 < len(all_highlights):
            nxt = all_highlights[i + 1]
            if nxt.get("truncated_start"):
                merged = {
                    "text":            h["text"].rstrip() + " " + nxt["text"].lstrip(),
                    "truncated_start": h.get("truncated_start", False),
                    "truncated_end":   nxt.get("truncated_end", False),
                }
                stitched.append(merged)
                i += 2
                continue
        stitched.append(h)
        i += 1
    return stitched


# ── Markdown output ───────────────────────────────────────────────────────────

def _indent_paragraphs(text: str) -> str:
    """Add a non-breaking space indent to the first line of each paragraph."""
    lines = text.splitlines()
    out = []
    for i, line in enumerate(lines):
        if line.strip() and (i == 0 or not lines[i - 1].strip()):
            out.append("\u00a0\u00a0\u00a0\u00a0" + line)
        else:
            out.append(line)
    return "\n".join(out)


def build_markdown(book_title: str, book_author: str | None, placed: list[dict], unplaced: list[dict]) -> str:
    lines = [f"# {book_title}"]
    if book_author:
        lines.append(f"*{book_author}*")
    lines.append("")

    # Group placed highlights by chapter, preserving order
    seen_chapters = []
    chapters_map  = {}
    for item in placed:
        ct = item["chapter_title"]
        if ct not in chapters_map:
            chapters_map[ct] = []
            seen_chapters.append(ct)
        chapters_map[ct].append(item["text"])

    for chapter_title in seen_chapters:
        lines.append(f"## {chapter_title}")
        lines.append("")
        for text in chapters_map[chapter_title]:
            for line in _indent_paragraphs(text).splitlines():
                lines.append(f"> {line}")
            lines.append("")

    if unplaced:
        lines.append("## Unmatched Highlights")
        lines.append("")
        lines.append("*These highlights could not be located in the EPUB.*")
        lines.append("")
        for item in unplaced:
            for line in _indent_paragraphs(item["text"]).splitlines():
                lines.append(f"> {line}")
            lines.append("")

    return "\n".join(lines)


# ── Main ──────────────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(description="Digitize book highlights to Markdown.")
    parser.add_argument("folder", help="Path to folder containing images and one EPUB.")
    parser.add_argument("--output", "-o", help="Output markdown file path.", default=None)
    args = parser.parse_args()

    folder = Path(args.folder).expanduser().resolve()
    if not folder.is_dir():
        print(f"Error: {folder} is not a directory.")
        sys.exit(1)

    # Discover files
    images = sorted(
        p for p in folder.iterdir() if p.suffix.lower() in IMAGE_EXTENSIONS
    )
    epubs = [p for p in folder.iterdir() if p.suffix.lower() in EPUB_EXTENSIONS]

    if not images:
        print("Error: No image files found in folder.")
        sys.exit(1)
    if len(epubs) != 1:
        print(f"Error: Expected exactly one EPUB in folder, found {len(epubs)}.")
        sys.exit(1)

    epub_path = epubs[0]
    print(f"📚 EPUB:   {epub_path.name}")
    print(f"🖼️  Images: {len(images)} found")

    # Parse EPUB
    print("\nParsing EPUB...")
    chapters = extract_epub_chapters(epub_path)
    print(f"  → {len(chapters)} chapters found")
    book_title = epub_path.stem.replace("_", " ").replace("-", " ").title()

    # Try to get real title and author from epub metadata
    book_author = None
    try:
        book = epub.read_epub(str(epub_path))
        meta_title = book.get_metadata("DC", "title")
        if meta_title:
            book_title = meta_title[0][0]
        meta_author = book.get_metadata("DC", "creator")
        if meta_author:
            book_author = meta_author[0][0]
    except Exception:
        pass

    # Transcribe images
    client = anthropic.Anthropic()  # reads ANTHROPIC_API_KEY from env
    all_highlights = []

    print("\nTranscribing images...")
    for img_path in images:
        print(f"  → {img_path.name}")
        highlights = transcribe_image(client, img_path)
        print(f"     {len(highlights)} highlight(s) found")
        all_highlights.extend(highlights)

    print(f"\n  Total highlights extracted: {len(all_highlights)}")

    # Stitch split highlights across page turns
    all_highlights = stitch_highlights(all_highlights)
    print(f"  After stitching: {len(all_highlights)}")

    # Match highlights to chapters
    print("\nMatching highlights to EPUB chapters...")
    placed  = []   # [{"text", "chapter_index", "chapter_title", "position"}]
    unplaced = []

    for h in all_highlights:
        result = find_quote_in_epub(h["text"], chapters)
        if result:
            placed.append({
                "text":          h["text"],
                "chapter_index": result["chapter_index"],
                "chapter_title": result["chapter_title"],
                "position":      result["position"],
            })
        else:
            unplaced.append(h)

    # Sort placed highlights by chapter then position within chapter
    placed.sort(key=lambda x: (x["chapter_index"], x["position"]))

    print(f"  Matched:   {len(placed)}")
    print(f"  Unmatched: {len(unplaced)}")

    # Build markdown
    md = build_markdown(book_title, book_author, placed, unplaced)

    # Write output
    out_path = Path(args.output) if args.output else folder / f"{epub_path.stem}_highlights.md"
    out_path.write_text(md, encoding="utf-8")
    print(f"\n✅ Done! Output written to:\n   {out_path}")
    print("\nTo import into Apple Notes:")
    print("  File → Import to Notes... and select the .md file.")


if __name__ == "__main__":
    main()
