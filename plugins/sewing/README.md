# sewing

Sewing and craft pattern tools for Claude Code.

## Installation

```text
/plugin install sewing@troys-plugins
```

See [root README](../../README.md) for marketplace setup instructions.

## What's Included

- **`/make-pattern`** — turns a tiled print-at-home pattern PDF (pieces split across Letter/A4 pages, drawn half on the fold, or given only as measurements) into a large-format PDF with every piece drawn complete at 100% scale. The output keeps the designer's own labels and markings as a grey underlay, marks the original fold lines, and draws text-only pieces as labelled rectangles. Every traced outline is checked against the source lines.
- **`patternlib`** (`tools/patternlib/`) — the bundled Python library the skill drives. It renders pages at 400 dpi, traces each piece as a mask, joins and unfolds the masks, vectorises the result and verifies it.

## Requirements

- Python 3.10 or newer with `opencv-python-headless`, `numpy`, `reportlab` and `Pillow`. The skill checks for them and asks before it installs anything.
- Poppler's `pdftoppm`, `pdftotext`, `pdfinfo` and `pdfimages` on `PATH` (`poppler-utils` on Debian/Ubuntu, `poppler` on Homebrew).

Check an install by hand:

```bash
python3 -I -S plugins/sewing/tools/patternlib/run.py --check-deps
python3 -I -S plugins/sewing/tools/patternlib/run.py selftest
```

## Use

The output is your purchased pattern, re-laid out for your own use. Do not share or publish it: pattern designers forbid redistribution.

## License

MIT — see [LICENSE](LICENSE)
