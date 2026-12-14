# Changelog

All notable changes to sewing will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [1.0.4] - 2026-12-14

### Changed

- `patternlib`: the `pytest-xdist` dev requirement moves from >=3.8.0 to >=3.9.0 (Dependabot #305).

## [1.0.3] - 2026-12-10

### Changed

- `patternlib` is now tested on `windows-latest` as well as Ubuntu, with poppler 26.9.0 from Chocolatey: 68 passed, coverage 97.11%. No render tolerance needed widening.
- `make-pattern` known limits: on Windows, keep the PDF and the work directory on an ASCII-only path, because OpenCV cannot open other paths there.

## [1.0.2] - 2026-12-09

### Fixed

- `patternlib`: `pdftoppm` runs with a 300 s timeout (`PDFTOPPM_TIMEOUT`) and stops with a message naming the file and page.

## [1.0.1] - 2026-12-09

### Changed

- `patternlib` dev extra and build requirement: minimums raised to mypy 2.4.1, pytest 9.2.0, pytest-cov 7.1.0, pytest-xdist 3.8.0 and setuptools 84.2.1 (#279-#283). Development and build dependencies only; the runtime is unchanged.

## [1.0.0] - 2026-12-09

### Added

- `make-pattern` skill: turns a tiled print-at-home sewing or craft pattern PDF into a large-format PDF (A0, A1 or ARCH-E) with every piece drawn complete at 100% scale. Pages are joined, cut-on-fold pieces unfolded, and pieces given only as measurements drawn as labelled rectangles. Each traced outline is checked against the source lines and the run reports the worst deviation.
- `patternlib` bundled tool (`tools/patternlib/`): the tracing, joining, layout and verification library behind the skill, with `selftest`, `survey`, `probe` and `run` commands. It runs through the isolated `run.py` launcher (ADR-0013) and needs opencv, numpy, reportlab, Pillow and poppler's `pdftoppm`.

### Fixed (against the original single-file library)

- The PDF writer no longer hard-codes the Carlito font path, which crashed the final step on any system without it. It now tries Carlito, DejaVu Sans, Liberation Sans, Calibri and Arial, then falls back to Helvetica.
- Temporary files and the default self-test folder use the system temp directory instead of `/tmp`.
- A missing `pdftoppm` gives a message naming the fix instead of a traceback, and bad command-line usage prints the usage text (exit 64) instead of an `IndexError`.
