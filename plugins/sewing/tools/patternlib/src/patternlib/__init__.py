"""Assemble full-size pattern pieces from a tiled print-at-home pattern PDF.

The library renders the pattern pages at 400 dpi, traces each piece fragment as a
mask, joins, unfolds and cuts the masks, vectorises the result and writes a
large-format PDF with a verification report. See ``patternlib.core``.
"""

__version__ = "1.0.0"
