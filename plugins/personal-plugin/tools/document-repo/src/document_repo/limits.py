"""Size caps shared by the verifier (``verify``) and the trap harvest (``traps``).

``traps`` imports ``verify``, so these live here, in a module that imports neither: both read the
same numbers, and a cap changed here changes both.

The two use them differently. ``traps`` is advisory: over a byte cap it skips the file and lists
it, and over a line or pair cap it asks ``git diff`` for the added lines instead of difflib. The
verifier cannot fall back: its proof is difflib's opcodes, and nothing else may stand in for
them. Over any cap it fails the file with ``TOO_LARGE``, so a file it cannot judge in bounded time
and memory is reverted, never passed (a false failure costs one reverted file).

The byte caps are decided before the content is read, from sizes git reports (``ls-tree -l``,
``cat-file --batch-check``) or ``os.lstat`` for a work-tree file. The line and pair caps need the
lines, so they are decided after the read and before difflib runs.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable

#: A file larger than this (or whose base version is) is not read. Peak RSS of the real CLI on this
#: machine for a file of that size (a header and then nothing but comment lines, the worst case
#: for a scanner), alone: 16 MiB of JavaScript 105 MB with ``--before`` and 59 MB without; 16 MiB of
#: shell 317 MB, mostly its list of lines. All three probes below in one run took 570 MB, so the
#: files do not add up: each file's memory is freed before the next is read.
MAX_BYTES = 16 * 1024 * 1024
#: The same limit for Python, whose syntax tree costs about 110 times the file. A 4 MiB Python file
#: of code peaked at 486 MB (a 9.4 MB one at 1.1 GB, and 1.6 GB while the tokens were kept in a
#: list), which is why Python has the lower limit. Together with the 16 MiB JavaScript and shell
#: files the whole run peaked at 570 MB, inside the 1.5 GB ceiling.
MAX_PYTHON_BYTES = 4 * 1024 * 1024

#: Above this many lines, both sides together, git finds the added lines in ``traps``, and the
#: verifier refuses the file.
MAX_DIFF_LINES = 200_000
#: difflib (as the verifier calls it, without its popular-line shortcut) does work in proportion to
#: the pairs of equal lines between the two sides: about 50 ns each on the machine ``traps`` was
#: measured on, so 25 million pairs is 1.3 s and 400 million is 25 s. A file of identical comment
#: lines against its base has that many pairs and ran over 150 s. Above this many pairs git finds
#: the added lines in ``traps`` instead, and the verifier refuses the file.
#:
#: The verifier keeps the same number although it has no fallback, because the pair count is a
#: floor on its cost, not the cost. Re-measured for plan v15 item 6.4 on the development VM
#: (Python 3.12): identical lines cost about 170 ns a pair (25 million pairs 4.3 s, 100 million
#: 17.7 s), and every inserted chunk splits the matcher's search, so a 4,000-line file with a
#: comment every 50 lines took 2.5 s for only 0.53 million pairs. A file at this cap can still
#: take minutes; a higher cap would let one file eat the 10-minute ``backstop`` budget. A file
#: over it has thousands of equal lines on each side (5,000 blank lines each, for example), and
#: failing it costs one reverted file.
MAX_DIFF_PAIRS = 25_000_000

#: The detail every over-cap failure of the verifier starts with.
TOO_LARGE = "too large to verify"


def byte_limit(verify_method: str, max_bytes: int, max_python_bytes: int) -> int:
    """The byte cap for a file judged by ``verify_method``: Python's syntax tree costs more."""
    return max_python_bytes if verify_method == "python-ast" else max_bytes


def matching_pairs(before: Iterable[str], after: Iterable[str]) -> int:
    """How many pairs of equal lines there are between the two sides: difflib's cost."""
    counts = Counter(after)
    return sum(n * counts[line] for line, n in Counter(before).items() if line in counts)
