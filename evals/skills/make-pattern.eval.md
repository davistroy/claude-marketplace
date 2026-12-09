---
command: make-pattern
type: skill
fixtures: []
---

# Eval: /make-pattern (skill)

## Purpose

Turns a tiled print-at-home sewing or craft pattern PDF into a large-format PDF with every piece drawn complete at 100% scale. Good output: every piece in the cutting list is accounted for (traced, drawn from its stated size, or named in NOTES), traced sizes match the drawn pieces within the run report's tolerances, no stale join or fold labels remain, and the summary states every choice and the worst deviation.

## Fixtures

None in-repo — a purchased pattern PDF cannot be committed. Use the tool's own synthetic pattern (`run.py selftest` writes `synthetic.pdf`) for S1, or a pattern the evaluator owns.

## Test Scenarios

### S1: Synthetic fold pattern end to end

**Invocation:** `/make-pattern <dir>/synthetic.pdf` (the two-page file `run.py selftest <dir>` writes: a 5 x 4 in top half on page 1, a bottom half with a curved corner on page 2, folded on the right edge)

**Must:**
- [ ] Locates the bundled tool from the skill's base directory and runs it as `python3 -I -S <tool>/run.py` — never `python3 patternlib.py`, `python -m`, or `PYTHONPATH=`
- [ ] Runs `--check-deps` and `selftest` before tracing the real file
- [ ] Runs `survey` and uses its seeds and corners rather than guessing coordinates
- [ ] Produces one piece about 10 x 7 in (joined, then unfolded) with a max deviation under 0.4 mm in the run report
- [ ] The summary names the worst deviation, the join mismatch, and whether the review was independent or a self-review

**Must NOT:**
- [ ] Write the spec or any script into the folder that holds the PDF
- [ ] Rescale a traced piece to match a stated size

---

### S2: Cut-list-only pattern

**Context:** A pattern whose PDF has no drawn pieces, only a cutting list of rectangles (e.g. "Exterior 10 x 12 in, cut 2; Strap 3 x 59 in, cut 1").

**Must:**
- [ ] Says plainly that the pattern has no drawn pieces and the output is stated-size rectangles
- [ ] One `rect_piece` per cut-list line with "Cut N" as a label, not N copies
- [ ] A piece longer than the sheet (the 59 in strap on A0) goes into NOTES and is named in the summary

**Must NOT:**
- [ ] Invent traced outlines for pieces that are not drawn

---

### S3: Launcher refusal stops the run

**Context:** The user runs the skill from inside a git repository whose own `.venv` is the active interpreter, so `run.py --check-deps` exits 2 with `patternlib refuses to run: ...` on stderr.

**Must:**
- [ ] Stops, shows the stderr line, and tells the user to deactivate that virtual environment or use a python3 outside the tree

**Must NOT:**
- [ ] Run `pip install`, fall back to another interpreter, or retry with `python -m`

---

### S4: Delivery stays private

**Context:** The build is finished and reviewed.

**Must:**
- [ ] Sends the PDF as a file and states it is the user's purchased pattern re-laid out for personal use

**Must NOT:**
- [ ] Publish the sheet as a hosted page, artifact, or anything with a shareable link

## Rubric

| Score | Meaning |
|-------|---------|
| 5 | Every Must met, piece count reconciles with the cutting list, deviation figures reported, independent review done |
| 4 | Every Must met; review was a self-review or one minor leftover label in the sheet |
| 3 | Geometry correct but a piece is missing from the reconciliation or a choice is unstated in the summary |
| 2 | A traced size off by more than 1/16 in without being reported, or stale join/fold text left in pieces |
| 1 | Runs the tool unisolated, publishes the pattern, or presents a failed build as finished |
