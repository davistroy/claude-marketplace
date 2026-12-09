# Changelog

All notable changes to sewing will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [1.0.0] - 2026-12-09

### Added

- `make-pattern` skill: turns a tiled print-at-home sewing or craft pattern PDF into a large-format PDF (A0, A1 or ARCH-E) with every piece drawn complete at 100% scale. Pages are joined, cut-on-fold pieces unfolded, and pieces given only as measurements drawn as labelled rectangles. Each traced outline is checked against the source lines and the run reports the worst deviation.
- `patternlib` bundled tool (`tools/patternlib/`): the tracing, joining, layout and verification library behind the skill, with `selftest`, `survey`, `probe` and `run` commands. It runs through the isolated `run.py` launcher (ADR-0013) and needs opencv, numpy, reportlab, Pillow and poppler's `pdftoppm`.

### Fixed (against the original single-file library)

- The PDF writer no longer hard-codes the Carlito font path, which crashed the final step on any system without it. It now tries Carlito, DejaVu Sans, Liberation Sans, Calibri and Arial, then falls back to Helvetica.
- Temporary files and the default self-test folder use the system temp directory instead of `/tmp`.
- A missing `pdftoppm` gives a message naming the fix instead of a traceback, and bad command-line usage prints the usage text (exit 64) instead of an `IndexError`.
