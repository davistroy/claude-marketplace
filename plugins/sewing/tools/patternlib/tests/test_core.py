"""Behaviour of ``patternlib.core`` on a synthetic pattern PDF with one feature per page.

Every geometric case renders real pages through ``pdftoppm`` at 400 dpi, so 1 inch is 400 px
and a page point ``(x in, y in from the top)`` is pixel ``(400 x, 400 y)``. Sizes are checked
to 0.03 in, the tolerance the line-centre tracing gives on a 1 pt line.
"""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

import numpy as np
import pytest

from patternlib import core

pytestmark = pytest.mark.skipif(shutil.which("pdftoppm") is None, reason="needs pdftoppm (poppler)")

TOL = 0.03
PT = 72.0  # points per inch
PH = 11 * PT  # Letter page height in points


def _y(inches: float) -> float:
    return PH - inches * PT


@pytest.fixture(scope="module")
def pattern(tmp_path_factory) -> tuple[str, str]:
    """A 7-page pattern PDF, one feature per page; returns (pdf path, render cache dir)."""
    from reportlab.pdfgen import canvas

    d = tmp_path_factory.mktemp("pattern")
    pdf = str(d / "pattern.pdf")
    c = canvas.Canvas(pdf, pagesize=(8.5 * PT, PH))
    c.setLineWidth(1)

    # page 1: a closed 5 x 4 in rectangle with a label and a 1 in test square inside
    c.rect(1 * PT, _y(5), 5 * PT, 4 * PT)
    c.rect(2 * PT, _y(3), 1 * PT, 1 * PT)
    c.drawString(4 * PT, _y(2), "PIECE ONE  FOLD")
    c.showPage()

    # page 2: a 5 x 3 in rectangle whose left edge is dashed (a join edge)
    c.line(1 * PT, _y(1), 6 * PT, _y(1))
    c.line(6 * PT, _y(1), 6 * PT, _y(4))
    c.line(6 * PT, _y(4), 1 * PT, _y(4))
    c.saveState()
    c.setDash(6, 4)
    c.line(1 * PT, _y(1), 1 * PT, _y(4))
    c.restoreState()
    c.showPage()

    # page 3: a 4 x 4 in square with a 0.05 in break in its top edge and a glue tab on its right
    c.line(1 * PT, _y(1), 2.95 * PT, _y(1))
    c.line(3.0 * PT, _y(1), 5 * PT, _y(1))
    c.line(5 * PT, _y(1), 5 * PT, _y(5))
    c.line(5 * PT, _y(5), 1 * PT, _y(5))
    c.line(1 * PT, _y(5), 1 * PT, _y(1))
    c.rect(5 * PT, _y(3), 0.5 * PT, 1 * PT)
    c.showPage()

    # page 4 (colour): a 4 x 3 in rectangle crossed by a red line that pokes past both sides
    c.rect(1 * PT, _y(4), 4 * PT, 3 * PT)
    c.saveState()
    c.setStrokeColorRGB(1, 0, 0)
    c.setLineWidth(2)
    c.line(0.5 * PT, _y(2.5), 5.5 * PT, _y(2.5))
    c.restoreState()
    c.showPage()

    # page 5: a 5 x 3 in rectangle with no ink at all on its left edge
    c.line(1 * PT, _y(1), 6 * PT, _y(1))
    c.line(6 * PT, _y(1), 6 * PT, _y(4))
    c.line(6 * PT, _y(4), 1 * PT, _y(4))
    c.showPage()

    # page 6: a 5 x 5 in outer outline with a 3 x 3 in dashed trim line inside it
    c.rect(1 * PT, _y(6), 5 * PT, 5 * PT)
    c.saveState()
    c.setDash(6, 4)
    c.rect(2 * PT, _y(5), 3 * PT, 3 * PT)
    c.restoreState()
    c.showPage()

    # page 7: blank
    c.drawString(1 * PT, _y(1), " ")
    c.showPage()
    c.save()
    return pdf, str(d / "cache")


def page(pattern, n: int, color: bool = False):
    pdf, cache = pattern
    return core.render(pdf, n, cache, color=color)


def whole(pattern, n: int = 1, **kw) -> core.Fragment:
    return core.Fragment(page(pattern, n), [(1400, 1800)], **kw)


# ------------------------------------------------------------------ tracing
def test_a_closed_outline_traces_to_its_drawn_size(pattern) -> None:
    P = core.Piece("A", "whole")
    P.add(whole(pattern))
    P.build()
    assert P.W == pytest.approx(5, abs=TOL) and P.H == pytest.approx(4, abs=TOL)
    assert (
        P.under.shape[0] > 0 and P.under.min() < 128
    )  # the label and test square are carried along


def test_render_caches_the_page(pattern) -> None:
    pdf, cache = pattern
    core.render(pdf, 1, cache)
    before = os.path.getmtime(os.path.join(cache, "p001_400.png"))
    core.render(pdf, 1, cache)
    assert os.path.getmtime(os.path.join(cache, "p001_400.png")) == before


def test_a_seed_outside_every_outline_is_refused(pattern) -> None:
    with pytest.raises(ValueError, match="outside every closed outline"):
        core.Fragment(page(pattern, 1), [(3000, 4000)])


def test_a_dashed_edge_is_fitted_and_sealed(pattern) -> None:
    with pytest.raises(ValueError, match="outside every closed outline"):
        core.Fragment(page(pattern, 2), [(1400, 1000)])
    f = core.Fragment(page(pattern, 2), [(1400, 1000)], dashed=[((400, 400), (400, 1600))])
    P = core.Piece("D", "dashed")
    P.add(f)
    P.build()
    assert P.W == pytest.approx(5, abs=TOL) and P.H == pytest.approx(3, abs=TOL)
    assert f.seal_lines and f.seal_lines[0][2] > 50


def test_fit_dashed_finds_the_line_and_refuses_blank_paper(pattern) -> None:
    d = core.dark(page(pattern, 2))
    p, q, n = core.fit_dashed(d, (420, 400), (380, 1600))
    assert abs(p[0] - 400) < 4 and abs(q[0] - 400) < 4 and n > 50
    with pytest.raises(ValueError, match="no dashed line found"):
        core.fit_dashed(core.dark(page(pattern, 7)), (1000, 1000), (1000, 2000))


def test_a_plain_seal_closes_an_edge_with_no_ink(pattern) -> None:
    f = core.Fragment(page(pattern, 5), [(1400, 1000)], seals=[((400, 400), (400, 1600))])
    P = core.Piece("S", "sealed")
    P.add(f)
    P.build()
    assert P.W == pytest.approx(5, abs=TOL) and P.H == pytest.approx(3, abs=TOL)


def test_gap_bridges_a_break_and_clip_drops_the_glue_tab(pattern) -> None:
    with pytest.raises(ValueError, match="outside every closed outline"):
        core.Fragment(page(pattern, 3), [(1200, 1200)])
    tabbed = core.Fragment(page(pattern, 3), [(1200, 1200)], gap=12)
    P = core.Piece("G", "gap")
    P.add(tabbed)
    P.build()
    assert P.W == pytest.approx(4.5, abs=TOL)  # the tab is still attached
    clipped = core.Fragment(
        page(pattern, 3), [(1200, 1200)], gap=12, clip=[((2000, 300), (2000, 2100), (1200, 1200))]
    )
    P = core.Piece("C", "clip")
    P.add(clipped)
    P.build()
    assert P.W == pytest.approx(4, abs=TOL) and P.H == pytest.approx(4, abs=TOL)


def test_inside_traces_a_dashed_trim_line_inside_a_larger_outline(pattern) -> None:
    seeds = [(x, y) for x in range(900, 2000, 200) for y in range(900, 2000, 200)]
    f = core.Fragment(page(pattern, 6), seeds, inside=True, gap=14)
    P = core.Piece("IN", "inside")
    P.add(f)
    P.build()
    assert P.W == pytest.approx(3, abs=0.06) and P.H == pytest.approx(3, abs=0.06)


def test_inside_refuses_a_leak_and_seeds_that_are_all_on_ink(pattern) -> None:
    with pytest.raises(ValueError, match="leaked to the page border"):
        core.Fragment(page(pattern, 7), [(1000, 1000)], inside=True)
    with pytest.raises(ValueError, match="every seed is on a line"):
        core.Fragment(page(pattern, 1), [(400, 400)], inside=True)


def test_drop_coloured_removes_the_red_line_and_keeps_the_black_one(pattern) -> None:
    col = page(pattern, 4, color=True)
    assert col.ndim == 3
    g = core.drop_coloured(col)
    assert g[1000, 1200] == 255  # the red line is gone
    assert g[400, 1200] < 128  # the black top edge stays
    with pytest.raises(ValueError, match="outside every closed outline"):
        core.Fragment(g, [(1200, 800)])  # removing the red line also cut the black one
    f = core.Fragment(g, [(1200, 800)], gap=8, page=page(pattern, 4))
    P = core.Piece("R", "red")
    P.add(f)
    P.build()
    assert P.W == pytest.approx(4, abs=TOL) and P.H == pytest.approx(3, abs=TOL)


def test_erase_and_keep_mirror_change_only_the_underlay(pattern) -> None:
    plain = whole(pattern)
    blank = whole(pattern, erase=[(0, 0, 3400, 4400)], keep_mirror=[(800, 800, 1200, 1200)])
    assert np.array_equal(plain.mask, blank.mask)
    assert blank.underlay.min() == 255
    assert plain.underlay_mirror.min() == 255
    assert (
        blank.underlay_mirror[790:1210, 790:1210].min() == 255
    )  # copied from the (erased) underlay


def test_snap_refuses_a_point_far_from_any_corner(pattern) -> None:
    f = whole(pattern)
    assert np.hypot(*(f.snap((410, 390)) - [400, 400])) < 4
    with pytest.raises(ValueError, match="no corner within"):
        f.snap((1400, 1200))


# ------------------------------------------------------------------ assembly
def test_join_unfold_rotate_and_cut(pattern) -> None:
    top = whole(pattern)
    bottom = core.Fragment(page(pattern, 2), [(1400, 1000)], dashed=[((400, 400), (400, 1600))])
    P = core.Piece("J", "joined")
    i = P.add(top)
    P.join(bottom, [(400, 400), (2400, 400)], i, [(400, 2000), (2400, 2000)])
    P.build()
    assert P.W == pytest.approx(5, abs=TOL) and P.H == pytest.approx(7, abs=TOL)
    assert any("join length mismatch" in n for n in P.notes)

    U = core.Piece("U", "unfolded")
    i = U.add(whole(pattern))
    U.unfold(i, (2400, 400), (2400, 2000))
    U.rotate(90)
    U.build()
    assert U.W == pytest.approx(4, abs=TOL) and U.H == pytest.approx(10, abs=TOL)
    assert len(U.centre_lines) == 1

    K = core.Piece("K", "cut")
    i = K.add(whole(pattern))
    K.cut(i, (1400, 0), (1400, 4400), (800, 800))
    K.build()
    assert K.W == pytest.approx(2.5, abs=TOL) and K.H == pytest.approx(4, abs=TOL)


def test_outer_edge_moves_the_outline_out_by_half_a_line(pattern) -> None:
    def joined(edge: str) -> core.Piece:
        P = core.Piece("O", "outer", edge=edge)
        i = P.add(whole(pattern))
        P.join(whole(pattern), [(400, 400), (2400, 400)], i, [(400, 2000), (2400, 2000)])
        return P.build()

    centre, outer = joined("centre"), joined("outer")
    lw = whole(pattern).line_w / core.DPI
    assert lw > 0
    # Both directions grow by one line width when the outline moves out; across the join the two
    # pages also butt one line width further apart, so the height grows by about one more.
    assert outer.W - centre.W == pytest.approx(lw, abs=0.6 * lw)
    assert (outer.H - centre.H) - (outer.W - centre.W) == pytest.approx(lw, abs=0.4 * lw)
    assert any("outer edge" in n for n in outer.notes)


def test_a_wrong_join_that_explodes_the_piece_is_refused(pattern) -> None:
    P = core.Piece("X", "exploded")
    f = whole(pattern)
    P.add(f)
    P.add(f, core.T(90000, 90000))
    with pytest.raises(ValueError, match="a join or fold is wrong"):
        P.build()


def test_rigid_and_reflect_transforms() -> None:
    M, mis = core.rigid([(0, 0), (10, 0)], [(5, 5), (5, 15)])
    assert np.allclose(core.apply(M, [(0, 0), (10, 0)]), [(5, 5), (5, 15)])
    assert mis == pytest.approx(0)
    R = core.reflect((0, 0), (0, 10))
    assert np.allclose(core.apply(R, [(3, 4)]), [(-3, 4)])


# ------------------------------------------------------------------ layout, labels, fonts
def test_rect_piece_labels_go_inside_or_into_the_caption() -> None:
    big = core.rect_piece("B", "Strap", 6, 3, ["Cut 2 from Lining", "from the cutting list"])
    small = core.rect_piece("T", "Tab", 1, 0.5, ["Cut 4 from Exterior fabric", "from step 8"])
    assert core.labels_fit(big) and core.caption_text(big) == "Strap"
    assert not core.labels_fit(small) and "Cut 4" in core.caption_text(small)
    assert core.labels_fit(core.rect_piece("E", "Empty", 2, 2))


def test_layout_stacks_rows_columns_and_new_sheets() -> None:
    pieces = [core.rect_piece(f"P{i}", f"P{i}", 8, 10) for i in range(12)]
    pieces += [core.rect_piece(f"S{i}", f"S{i}", 2, 3) for i in range(6)]
    sheets = core.layout(pieces, core.SHEETS["A1"])
    assert len(sheets) > 1
    assert sum(len(s) for s in sheets) == len(pieces)
    with pytest.raises(ValueError, match="does not fit the sheet"):
        core.layout([core.rect_piece("L", "Strap", 6, 59)], core.SHEETS["A0"])


def test_find_fonts_takes_the_first_complete_pair(tmp_path: Path) -> None:
    reg, bold = tmp_path / "r.ttf", tmp_path / "b.ttf"
    reg.write_bytes(b"x")
    assert core.find_fonts([(str(reg), str(bold))]) is None  # bold missing
    bold.write_bytes(b"x")
    assert core.find_fonts([("/nope.ttf", "/nope-b.ttf"), (str(reg), str(bold))]) == (
        str(reg),
        str(bold),
    )
    assert core.find_fonts([]) is None


def test_write_pdf_falls_back_to_helvetica_without_any_font(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(core, "find_fonts", lambda *a: None)
    p = core.rect_piece("R", "Pocket Lining", 9, 4, ["Cut 2"])
    out = tmp_path / "h.pdf"
    placed = core.write_pdf(
        str(out),
        core.layout([p], core.SHEETS["A1"]),
        core.SHEETS["A1"],
        title="t",
        credit="c",
        notes=["n"],
        tmp=str(tmp_path),
    )
    data = out.read_bytes()
    assert data[:5] == b"%PDF-" and b"Helvetica" in data and placed["R"][0] == 1


def test_write_pdf_default_tmp_is_the_system_temp_dir(tmp_path: Path, pattern) -> None:
    P = core.Piece("A", "whole")
    P.add(whole(pattern))
    P.build()
    out = tmp_path / "u.pdf"
    core.write_pdf(str(out), core.layout([P], core.SHEETS["A1"]), core.SHEETS["A1"])
    assert out.read_bytes()[:5] == b"%PDF-"


# ------------------------------------------------------------------ command line
SPEC = """
PDF = {pdf!r}; C = {cache!r}
TITLE = 'Synthetic - full-size pattern pieces'; OUT = 'synthetic_A1.pdf'; SHEET = 'A1'
CREDIT = 'test'; NOTES = ['Not drawn: Strap 1 x 59 in']
def build(pl):
    g = {{p: pl.render(PDF, p, C) for p in (1, 2)}}
    A = pl.Piece('A', 'A - joined'); i = A.add(pl.Fragment(g[1], [(1400, 1800)]))
    A.join(pl.Fragment(g[2], [(1400, 1000)], dashed=[((400, 400), (400, 1600))]),
           [(400, 400), (2400, 400)], i, [(400, 2000), (2400, 2000)])
    return [A.build(), pl.rect_piece('PL', 'Pocket Lining', 9, 4, ['Cut 2 from Lining'])]
"""


def test_main_run_builds_the_sheet_and_reports_each_piece(pattern, tmp_path: Path, capsys) -> None:
    pdf, cache = pattern
    spec = tmp_path / "spec.py"
    spec.write_text(SPEC.format(pdf=pdf, cache=cache), encoding="utf-8")
    assert core.main(["run", str(spec), str(tmp_path / "out")]) == 0
    out = capsys.readouterr().out
    assert "2 pieces on 1 sheet(s)" in out
    assert "stated-size rectangle" in out and "join length mismatch" in out
    assert (tmp_path / "out" / "synthetic_A1.pdf").read_bytes()[:5] == b"%PDF-"
    assert (tmp_path / "out" / "v" / "ov_A.png").is_file()
    assert (tmp_path / "out" / "v" / "worst_A.png").is_file()


def test_main_survey_lists_outlines_and_inner_boxes(pattern, tmp_path: Path, capsys) -> None:
    pdf, _ = pattern
    assert core.main(["survey", pdf, str(tmp_path), "1,3", "12"]) == 0
    out = capsys.readouterr().out
    assert "-- page 1" in out and "-- page 3" in out
    assert "outline x397-2403 y397-2003" in out  # page 1, measured to the outer edge of the line
    assert "box inside" in out


def test_main_probe_writes_a_gridded_image(pattern, tmp_path: Path, capsys) -> None:
    pdf, _ = pattern
    assert core.main(["probe", pdf, str(tmp_path), "1,2"]) == 0
    assert (tmp_path / "probe_1_2.png").is_file()
    assert "page px = image px / 0.22" in capsys.readouterr().out


def test_main_selftest_passes(tmp_path: Path, capsys) -> None:
    assert core.main(["selftest", str(tmp_path / "st")]) == 0
    assert "self-test PASSED" in capsys.readouterr().out


def test_main_selftest_defaults_to_the_temp_dir(tmp_path: Path, monkeypatch, capsys) -> None:
    monkeypatch.setattr(core.tempfile, "gettempdir", lambda: str(tmp_path))
    assert core.main(["selftest"]) == 0
    assert (tmp_path / "patternlib_selftest" / "t.pdf").is_file()


@pytest.mark.parametrize("argv", [[], ["bogus"], ["run", "only-one"], ["survey", "x"]])
def test_main_rejects_bad_usage(argv, capsys) -> None:
    assert core.main(argv) == 64
    assert "usage:" in capsys.readouterr().err


@pytest.mark.parametrize("flag", ["-h", "--help"])
def test_main_help(flag, capsys) -> None:
    assert core.main([flag]) == 0
    assert capsys.readouterr().out.startswith("usage: ")


def test_main_reads_sys_argv(monkeypatch, capsys) -> None:
    monkeypatch.setattr(sys, "argv", ["patternlib", "--help"])
    assert core.main() == 0


def test_missing_pdftoppm_names_the_remedy(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("PATH", str(tmp_path))
    with pytest.raises(SystemExit, match="pdftoppm not found"):
        core.render(str(tmp_path / "x.pdf"), 1, str(tmp_path / "cache"))


def test_pdftoppm_timeout_names_file_and_page(tmp_path: Path, monkeypatch) -> None:
    """A render past PDFTOPPM_TIMEOUT names the file and page, and passes the constant."""
    import subprocess

    seen: dict = {}

    def fake_run(argv, **kwargs):
        seen.update(kwargs)
        raise subprocess.TimeoutExpired(argv, kwargs.get("timeout"))

    monkeypatch.setattr(core.subprocess, "run", fake_run)
    pdf = str(tmp_path / "pattern.pdf")
    with pytest.raises(SystemExit) as excinfo:
        core.render(pdf, 7, str(tmp_path / "cache"))
    assert seen["timeout"] == core.PDFTOPPM_TIMEOUT
    assert str(excinfo.value) == (
        f"patternlib: pdftoppm timed out after {core.PDFTOPPM_TIMEOUT} s on {pdf} page 7"
    )
