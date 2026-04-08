# Book Highlight Digitizer

Converts photos of highlighted book pages into a clean Markdown note, organized by chapter — ready to import into Apple Notes.

NOTE: This app requires a .env file with your Anthropic API key. Do not commit this file.

## Setup

### 1. Prerequisites
- Python 3.11+
- An [Anthropic API key](https://console.anthropic.com/)

### 2. Install dependencies
```bash
pip install -r requirements.txt
```

### 3. Set your API key
```bash
export ANTHROPIC_API_KEY="sk-ant-..."
```
Add this to your `~/.zshrc` or `~/.bash_profile` to make it permanent.

## Usage

### Prepare your folder
Put the following in a single folder (e.g. `~/Books/Thinking-Fast-and-Slow/`):
- 📖 The EPUB file (exactly one)
- 🖼️ Your page photos (JPG, PNG, HEIC, or WebP)

**Photo naming:** Photos are processed in alphabetical/numerical filename order. If your camera produces files like `IMG_0042.jpg`, that's fine — just make sure the sequence matches the page order of the book.

### Run the script
```bash
python digitize_highlights.py ~/Books/Thinking-Fast-and-Slow/
```

This creates a file like:
```
~/Books/Thinking-Fast-and-Slow/Thinking-Fast-and-Slow_highlights.md
```

### Optional: specify output path
```bash
python digitize_highlights.py ~/Books/Thinking-Fast-and-Slow/ --output ~/Desktop/tfas.md
```

## Importing into Apple Notes

1. Open Apple Notes
2. **File → Import to Notes...**
3. Select the `.md` file
4. Done — your note will have chapter headings and formatted blockquotes.

> Requires macOS Sequoia (15) or later for Markdown import support.

## Output format

```markdown
# Thinking, Fast and Slow

## Chapter 1: The Characters of the Story

> A sentence that was highlighted in chapter one.

> Another highlight from chapter one.

## Chapter 5: Cognitive Ease

> A highlight from chapter five.

## Unmatched Highlights

*These highlights could not be located in the EPUB.*

> Some text the fuzzy matcher couldn't place.
```

## Troubleshooting

**Too many unmatched highlights**
- Your EPUB edition may differ significantly from your physical copy (different publisher, abridged, etc.)
- Try lowering `FUZZY_THRESHOLD` in the script (e.g. from `72` to `60`) — but watch for false matches.

**Highlights not detected in photos**
- Make sure photos are reasonably well-lit and in focus.
- Very faint or dry highlighter may not be detected — re-photograph with better lighting.

**Split highlights not stitching**
- The model flags `truncated_end` / `truncated_start` when it detects a mid-sentence cut. If stitching is off, the two halves will appear as separate quotes rather than one broken one.

**API costs**
- Each image costs roughly $0.003–0.008 to process with `claude-sonnet`.
- A 300-page book with ~100 highlighted pages costs roughly $0.30–0.80 total.