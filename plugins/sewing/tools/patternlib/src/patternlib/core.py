"""patternlib - assemble full-size pattern pieces from a tiled pattern PDF.

  patternlib selftest [dir]                       synthetic check of the whole pipeline
  patternlib survey <pdf> <tag> <page,...> [gap]  list outlines with seed points, corners and inner boxes
  patternlib probe <pdf> <tag> <page,page,...>    gridded page views for reading coordinates
  patternlib run <spec.py> <outdir>               build, write the PDF, verify, print the report

Run it through the plugin's isolated launcher: ``python3 -I -S <tool>/run.py <command> ...``.

Everything is done on a 400 dpi render of the source pages, so it works the same
for scanned and vector PDFs.  A piece is built as a binary mask:

  fragment  = everything enclosed by the outline around a seed point
  join      = rigid transform that puts fragment B's match points on fragment A's
  unfold    = mirror image of the mask about the fold line
  cut       = keep one side of a line (derived pieces)

The final mask is vectorised into one closed outline.  The original page content
inside each fragment is carried along as a grey raster underlay, so no label or
marking is lost; stale labels (FOLD, tape here) are blanked with erase boxes.
"""

import math
import os
import subprocess
import sys
import tempfile

import cv2
import numpy as np

DPI = 400
# seconds; a 400 dpi page render takes a few seconds, so this only trips on a hang
PDFTOPPM_TIMEOUT = 300


# ------------------------------------------------------------------ source pages
def _pdftoppm(args):
    try:
        subprocess.run(["pdftoppm"] + args, check=True, timeout=PDFTOPPM_TIMEOUT)
    except FileNotFoundError:
        raise SystemExit(
            "patternlib: pdftoppm not found - install poppler-utils (Linux), poppler (macOS) "
            "or poppler for Windows, and put it on PATH"
        ) from None
    except subprocess.TimeoutExpired:
        # Every call site passes "-f <page>" and ends with "<pdf> <output prefix>".
        page = args[args.index("-f") + 1] if "-f" in args else "?"
        pdf = args[-2] if len(args) >= 2 else "?"
        raise SystemExit(
            f"patternlib: pdftoppm timed out after {PDFTOPPM_TIMEOUT} s on {pdf} page {page}"
        ) from None


def render(pdf, page, cache, dpi=DPI, color=False):
    """Page as a grey image (default) or a BGR colour image."""
    os.makedirs(cache, exist_ok=True)
    out = os.path.join(cache, f"p{page:03d}_{dpi}" + ("c" if color else ""))
    if not os.path.exists(out + ".png"):
        _pdftoppm(
            ["-r", str(dpi)]
            + ([] if color else ["-gray"])
            + ["-png", "-f", str(page), "-l", str(page), "-singlefile", pdf, out]
        )
    return cv2.imread(out + ".png", 1 if color else 0)


def drop_coloured(bgr, chroma=50):
    """Grey image of a colour page with every coloured mark removed (made white); black and grey ink is kept.
    Use it before tracing when coloured lines (quilting lines, guides) cross a piece or poke past its outline."""
    g = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
    g[(bgr.max(2).astype(np.int16) - bgr.min(2)) > chroma] = 255
    return g


def dark(gray, thr=170):
    return (gray < thr).astype(np.uint8)


def fit_dashed(d, p, q, band=45, trim=60):
    """Fit a line to the dark pixels around rough segment p-q (a dashed edge): wide band first, then a tight refit."""
    p = np.array(p, float)
    q = np.array(q, float)
    for bw in (band, 12, 8):
        L = np.linalg.norm(q - p)
        u = (q - p) / L
        n = np.array([-u[1], u[0]])
        x0, x1 = max(int(min(p[0], q[0]) - bw - 2), 0), int(max(p[0], q[0]) + bw + 3)
        y0, y1 = max(int(min(p[1], q[1]) - bw - 2), 0), int(max(p[1], q[1]) + bw + 3)
        ys, xs = np.nonzero(d[y0:y1, x0:x1])
        pts = np.c_[xs + x0, ys + y0].astype(float)
        t = (pts - p) @ u
        s = (pts - p) @ n
        pts = pts[(np.abs(s) < bw) & (t > trim) & (t < L - trim)]
        if len(pts) < 50:
            raise ValueError(f"no dashed line found near {tuple(p)} - {tuple(q)}")
        if bw == band:  # first pass: the line is where the dark pixels pile up across the band
            s = (pts - p) @ n
            hist, edges = np.histogram(s, bins=np.arange(-bw, bw + 1, 2.0))
            off = edges[hist.argmax()] + 1.0
            p = p + n * off
            q = q + n * off
            continue
        c = pts.mean(0)
        _, _, vt = np.linalg.svd(pts - c, full_matrices=False)
        v = vt[0]
        if v @ u < 0:
            v = -v
        p, q = c + v * ((p - c) @ v), c + v * ((q - c) @ v)
    return tuple(p), tuple(q), len(pts)


class Fragment:
    """Everything enclosed by the outline around the seed points on one source page."""

    def __init__(
        self,
        gray,
        seeds,
        seals=(),
        dashed=(),
        erase=(),
        keep_mirror=(),
        thr=170,
        ext=30,
        seal_w=3,
        gap=0,
        clip=(),
        inside=False,
        page=None,
    ):
        self.gap = gap
        self.clip = clip
        self.inside = inside
        self.page = gray if page is None else page
        self._init(gray, seeds, seals, dashed, erase, keep_mirror, thr, ext, seal_w)
        if (seals or dashed) and self.line_w > seal_w + 1:
            # redo with seals nearly as thick as the outline; a hair thinner, so the part sticking out past a corner erodes away
            self._init(
                gray,
                seeds,
                seals,
                dashed,
                erase,
                keep_mirror,
                thr,
                ext,
                max(3, int(self.line_w) - 2),
            )

    def _init(self, gray, seeds, seals, dashed, erase, keep_mirror, thr, ext, seal_w):
        self.gray = gray
        d = dark(gray, thr)
        barrier = d.copy()
        self.seal_lines = []
        for p, q in dashed:  # dashed edge: fit, then seal
            a, b, n = fit_dashed(d, p, q)
            a = np.array(a)
            b = np.array(b)
            u = (b - a) / np.linalg.norm(b - a)
            a2 = a - u * ext
            b2 = b + u * ext
            self.seal_lines.append((tuple(a2), tuple(b2), n))
        for p, q in seals:  # plain seal exactly as given
            self.seal_lines.append((tuple(p), tuple(q), -1))
        for a, b, _ in self.seal_lines:
            cv2.line(
                barrier,
                (int(round(a[0])), int(round(a[1]))),
                (int(round(b[0])), int(round(b[1]))),
                1,
                seal_w,
            )
        h, w = barrier.shape
        # gap > 0 bridges breaks in the outline up to 2*gap px wide (hand-drawn or scanned templates)
        g_ = self.gap
        kg = np.ones((2 * g_ + 1, 2 * g_ + 1), np.uint8)
        bar = cv2.dilate(barrier, kg) if g_ else barrier
        if self.inside:
            # the piece is bounded by an INNER line (for example a dashed trim line inside a larger outline):
            # fill outward from the seeds until the first line is met
            region = np.zeros((h, w), np.uint8)
            if all(bar[int(sy), int(sx)] for sx, sy in seeds):
                raise ValueError("every seed is on a line")
            for (
                sx,
                sy,
            ) in seeds:  # several seeds are normal here: text lines can wall off parts of the piece
                if bar[int(sy), int(sx)] or region[int(sy), int(sx)]:
                    continue
                f2 = np.zeros((h + 2, w + 2), np.uint8)
                cv2.floodFill(
                    bar.copy(),
                    f2,
                    (int(sx), int(sy)),
                    1,
                    flags=4 | (1 << 8) | cv2.FLOODFILL_MASK_ONLY,
                )
                region |= f2[1:-1, 1:-1]
            if region[0].any() or region[-1].any() or region[:, 0].any() or region[:, -1].any():
                raise ValueError(
                    "inside fill leaked to the page border: the inner line is not closed (raise gap)"
                )
            if g_:
                region = cv2.dilate(region, kg)
            prev = region
            lw = 0  # grow from the inner edge of the line to its centre
            for lw in range(1, 40):
                cur = cv2.dilate(prev, np.ones((3, 3), np.uint8))
                ring = (cur > 0) & (prev == 0)
                if ring.sum() == 0 or d[ring].mean() < 0.3:
                    lw -= 1
                    break
                prev = cur
            self.line_w = max(lw, 0)
            k = max(1, int(round(self.line_w / 2)))
            m = cv2.dilate(region, np.ones((2 * k + 1, 2 * k + 1), np.uint8))
        else:
            # everything that the page background cannot reach = outlines plus all they enclose
            ff = np.zeros((h + 2, w + 2), np.uint8)
            for cx, cy in ((0, 0), (w - 1, 0), (0, h - 1), (w - 1, h - 1)):
                if not bar[cy, cx] and not ff[cy + 1, cx + 1]:
                    cv2.floodFill(
                        bar.copy(), ff, (cx, cy), 1, flags=4 | (1 << 8) | cv2.FLOODFILL_MASK_ONLY
                    )
            outside = ff[1:-1, 1:-1]
            if g_:
                outside = cv2.dilate(outside, kg)
            enclosed = (outside == 0).astype(np.uint8)
            if g_:
                # bridging also fills narrow notches (dart cut-outs). Give those back: a white pocket that
                # opens to the outside and holds no seed is not part of the piece.
                cand = (enclosed > 0) & (barrier == 0)
                _, labw = cv2.connectedComponents(cand.astype(np.uint8), connectivity=4)
                seedl = {int(labw[int(sy), int(sx)]) for sx, sy in seeds}
                touch = np.unique(labw[(cv2.dilate(outside, np.ones((3, 3), np.uint8)) > 0) & cand])
                drop = [t for t in touch if t and t not in seedl]
                if drop:
                    enclosed[np.isin(labw, drop)] = 0
            _, lab = cv2.connectedComponents(enclosed, connectivity=8)
            comp = np.zeros((h, w), np.uint8)
            for sx, sy in seeds:
                if lab[int(sy), int(sx)] == 0:
                    raise ValueError(
                        f"seed {(sx, sy)} is outside every closed outline (add a seal or dashed edge)"
                    )
                comp |= (lab == lab[int(sy), int(sx)]).astype(np.uint8)
            # shrink from the outer edge of the outline to its centre; this also removes lines sticking out
            self.line_w = self._line_width_in(comp, d)
            k = max(1, int(round(self.line_w / 2)))
            m = cv2.erode(comp, np.ones((2 * k + 1, 2 * k + 1), np.uint8))
            _, lab2 = cv2.connectedComponents(m, connectivity=4)
            keep = np.zeros_like(m)
            for sx, sy in seeds:
                if lab2[int(sy), int(sx)]:
                    keep |= (lab2 == lab2[int(sy), int(sx)]).astype(np.uint8)
            m = keep
        # fill holes (text, enclosed boxes)
        cs, _ = cv2.findContours(m, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
        self.mask = np.zeros_like(m)
        cv2.drawContours(self.mask, cs, -1, 1, -1)
        for (
            p,
            q,
            kp,
        ) in self.clip:  # keep only the side of line p-q holding point kp (drops glue tabs)
            p = np.array(p, float)
            q = np.array(q, float)
            kp = np.array(kp, float)
            nn = np.array([-(q - p)[1], (q - p)[0]])
            sgn = np.sign((kp - p) @ nn)
            yy, xx = np.mgrid[0:h, 0:w]
            self.mask[((xx - p[0]) * nn[0] + (yy - p[1]) * nn[1]) * sgn < 0] = 0
        if self.clip:
            cs, _ = cv2.findContours(self.mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
        self.contour = max(cs, key=cv2.contourArea)[:, 0, :].astype(float)
        self.corners = cv2.approxPolyDP(self.contour.astype(np.float32).reshape(-1, 1, 2), 8, True)[
            :, 0, :
        ].astype(float)
        # underlay: page content strictly inside the outline, with erase boxes blanked
        inner = cv2.erode(self.mask, np.ones((2 * (k + 3) + 1,) * 2, np.uint8))
        u = self.page.copy()
        u[inner == 0] = 255
        for x0, y0, x1, y1 in erase:
            u[int(y0) : int(y1), int(x0) : int(x1)] = 255
        self.underlay = u
        um = np.full_like(u, 255)
        for x0, y0, x1, y1 in keep_mirror:
            um[int(y0) : int(y1), int(x0) : int(x1)] = u[int(y0) : int(y1), int(x0) : int(x1)]
        self.underlay_mirror = um
        self.dark = dark(self.page, thr)

    @staticmethod
    def _line_width_in(comp, d):
        prev = comp
        n = 0
        for n in range(1, 40):
            cur = cv2.erode(prev, np.ones((3, 3), np.uint8))
            ring = (prev > 0) & (cur == 0)
            if ring.sum() == 0 or d[ring].mean() < 0.5:
                return n - 1
            prev = cur
        return n

    def snap(self, p, radius=70):
        """Nearest outline corner to a rough point, refined by intersecting lines fitted to the two edges."""
        dd = np.hypot(self.corners[:, 0] - p[0], self.corners[:, 1] - p[1])
        i = int(dd.argmin())
        if dd[i] > radius:
            raise ValueError(
                f"no corner within {radius}px of {p} (nearest {self.corners[i]} at {dd[i]:.0f}px)"
            )
        c = self.corners[i]
        C = self.contour
        n = len(C)
        j = int(np.hypot(C[:, 0] - c[0], C[:, 1] - c[1]).argmin())
        lines = []
        for sgn in (-1, 1):
            idx = [(j + sgn * t) % n for t in range(25, 170)]
            pts = C[idx]
            m = pts.mean(0)
            _, sv, vt = np.linalg.svd(pts - m, full_matrices=False)
            if sv[1] / max(sv[0], 1e-9) > 0.03:  # edge is curved here: keep the raw corner
                return c.copy()
            lines.append((m, vt[0]))
        (m1, v1), (m2, v2) = lines
        A = np.array([v1, -v2]).T
        if abs(np.linalg.det(A)) < 0.05:
            return c.copy()
        t = np.linalg.solve(A, m2 - m1)
        x = m1 + t[0] * v1
        return x if np.hypot(*(x - c)) < 15 else c.copy()


# ------------------------------------------------------------------ transforms (3x3, page px -> piece px)
def T(dx, dy):
    return np.array([[1, 0, dx], [0, 1, dy], [0, 0, 1.0]])


def Rz(deg):
    a = math.radians(deg)
    return np.array([[math.cos(a), -math.sin(a), 0], [math.sin(a), math.cos(a), 0], [0, 0, 1.0]])


def apply(M, p):
    p = np.atleast_2d(np.asarray(p, float))
    return (np.c_[p, np.ones(len(p))] @ M.T)[:, :2]


def rigid(src, dst):
    """Rigid transform (no scale, no mirror) taking 2 src points onto 2 dst points; returns M, length mismatch."""
    s0, s1 = np.array(src, float)
    d0, d1 = np.array(dst, float)
    a = math.atan2(*(d1 - d0)[::-1]) - math.atan2(*(s1 - s0)[::-1])
    R = Rz(math.degrees(a))
    sm = (s0 + s1) / 2
    dm = (d0 + d1) / 2
    M = T(*dm) @ R @ T(*(-sm))
    return M, np.linalg.norm(d1 - d0) - np.linalg.norm(s1 - s0)


def reflect(p, q):
    """Mirror about the line through p and q."""
    p = np.array(p, float)
    q = np.array(q, float)
    u = (q - p) / np.linalg.norm(q - p)
    A = 2 * np.outer(u, u) - np.eye(2)
    M = np.eye(3)
    M[:2, :2] = A
    M[:2, 2] = p - A @ p
    return M


# ------------------------------------------------------------------ piece assembly
class Piece:
    def __init__(self, name, title="", edge="centre"):
        self.name = name
        self.title = title
        self.items = []  # (fragment, M, underlay flag)
        self.cuts = []  # (p, q, keep_point) in piece px
        self.centres = []  # fold lines in piece px
        self.notes = []  # verification notes
        self.rect = None
        self.labels = []
        self.edge = edge  # 'outer' when the designer says to cut on the outside edge of the line (set before joining)

    def add(self, frag, M=None, underlay=True):
        self.items.append((frag, np.eye(3) if M is None else M, underlay))
        return len(self.items) - 1

    def join(self, frag, b_pts, to_idx, a_pts, underlay=True):
        """Place frag so its points b_pts land on points a_pts of item to_idx (both in their page px)."""
        fa, Ma, _ = self.items[to_idx]
        a = apply(Ma, [fa.snap(p) for p in a_pts])
        b = [frag.snap(p) for p in b_pts]
        M, mis = rigid(b, a)
        if (
            self.edge == "outer"
        ):  # pages cut on the outer edge of the line butt one line width further apart
            ca = apply(Ma, [fa.contour.mean(0)])[0]
            e = a[1] - a[0]
            n = np.array([-e[1], e[0]]) / np.linalg.norm(e)
            if (ca - a[0]) @ n > 0:
                n = -n
            M = T(*(n * (fa.line_w + frag.line_w) / 2)) @ M
        self.notes.append(f"join length mismatch {mis / DPI * 25.4:+.2f} mm")
        return self.add(frag, M, underlay)

    def unfold(self, idx, p, q, underlay=False):
        """Mirror everything placed so far about the fold edge p-q of item idx (page px, snapped to corners)."""
        f, M, _ = self.items[idx]
        a, b = apply(M, [f.snap(p), f.snap(q)])
        Rf = reflect(a, b)
        for fr, Mi, _u in list(self.items):
            self.items.append((fr, Rf @ Mi, "mirror"))
        self.centres.append((a, b))

    def rotate(self, deg):
        R = Rz(deg)
        self.items = [(f, R @ M, u) for f, M, u in self.items]
        self.centres = [tuple(apply(R, [a, b])) for a, b in self.centres]

    def cut(self, idx, p, q, keep):
        """Keep only the side of line p-q (item idx page px, NOT snapped) that contains point keep."""
        f, M, _ = self.items[idx]
        self.cuts.append(tuple(apply(M, [p, q, keep])))

    def build(self, pad=30):
        allpts = np.vstack([apply(M, f.contour) for f, M, _ in self.items])
        mn = np.floor(allpts.min(0)) - pad
        mx = np.ceil(allpts.max(0)) + pad
        S = T(-mn[0], -mn[1])
        W, H = int(mx[0] - mn[0]), int(mx[1] - mn[1])
        if W * H > 3.0e8:
            raise ValueError(
                f"{self.name}: assembled piece would be {W / DPI:.0f} x {H / DPI:.0f} in - a join or fold is wrong"
            )
        mask = np.zeros((H, W), np.uint8)
        under = np.full((H, W), 255, np.uint8)
        src = np.zeros((H, W), np.uint8)
        for f, M, u in self.items:
            A = (S @ M)[:2]
            mask |= (cv2.warpAffine(f.mask * 255, A, (W, H), flags=cv2.INTER_LINEAR) > 127).astype(
                np.uint8
            )
            src |= (cv2.warpAffine(f.dark * 255, A, (W, H), flags=cv2.INTER_LINEAR) > 100).astype(
                np.uint8
            )
            if u:
                img = f.underlay_mirror if u == "mirror" else f.underlay
                under = np.minimum(
                    under, cv2.warpAffine(img, A, (W, H), flags=cv2.INTER_LINEAR, borderValue=255)
                )
        mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((9, 9), np.uint8))  # weld joins
        for p, q, keep in self.cuts:
            p, q, keep = apply(S, [p, q, keep])
            n = np.array([-(q - p)[1], (q - p)[0]])
            sgn = np.sign((keep - p) @ n)
            yy, xx = np.mgrid[0:H, 0:W]
            side = ((xx - p[0]) * n[0] + (yy - p[1]) * n[1]) * sgn >= 0
            mask[~side] = 0
            under[~side] = 255
        if (
            self.edge == "outer"
        ):  # joins and folds are done on line centres; move out at the very end
            r = int(round(np.median([f.line_w for f, _, _ in self.items]) / 2))
            mask = cv2.dilate(
                mask, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * r + 1, 2 * r + 1))
            )
            mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8))
            self.notes.append(
                f"outline moved to the outer edge of the line (+{r / DPI * 25.4:.2f} mm)"
            )
        cs, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
        c = max(cs, key=cv2.contourArea)
        poly = cv2.approxPolyDP(c, 1.0, True)[:, 0, :].astype(float)
        # tight crop
        x0, y0 = poly.min(0)
        x1, y1 = poly.max(0)
        self.poly = (poly - [x0, y0]) / DPI  # inches, y down
        self.W = (x1 - x0) / DPI
        self.H = (y1 - y0) / DPI
        x0i, y0i = int(x0), int(y0)
        x1i, y1i = int(math.ceil(x1)) + 1, int(math.ceil(y1)) + 1
        self.under = under[y0i:y1i, x0i:x1i]
        self.under_off = ((x0i - x0) / DPI, (y0i - y0) / DPI)
        self.src = src[y0i:y1i, x0i:x1i]
        self.centre_lines = []
        for a, b in self.centres:  # keep only the part of each centre line that lies on the piece
            a, b = apply(S, [a, b])
            ts = np.linspace(0, 1, 2001)
            pts = a + np.outer(ts, b - a)
            xi = np.clip(pts[:, 0].round().astype(int), 0, W - 1)
            yi = np.clip(pts[:, 1].round().astype(int), 0, H - 1)
            on = ts[mask[yi, xi] > 0]
            if len(on):
                self.centre_lines.append(
                    tuple(
                        (np.array([a + on.min() * (b - a), a + on.max() * (b - a)]) - [x0, y0])
                        / DPI
                    )
                )
        return self


def rect_piece(name, title, w, h, labels=()):
    """A piece the text gives only as a measurement: a stated-size rectangle with typed labels."""
    p = Piece(name, title)
    p.rect = (w, h)
    p.labels = list(labels)
    p.poly = np.array([[0, 0], [w, 0], [w, h], [0, h]], float)
    p.W = w
    p.H = h
    p.under = None
    p.src = None
    p.centre_lines = []
    return p


def labels_fit(p):
    widest = max([len(l) for l in p.labels] or [0])
    return p.W >= 0.4 + 0.062 * widest and p.H >= 0.35 + 0.19 * len(p.labels)


def caption_text(p):
    """Caption above a piece. Labels of a stated-size rectangle too small to hold them move into the caption."""
    if p.rect and p.labels and not labels_fit(p):
        return p.title + "  -  " + ";  ".join(p.labels)
    return p.title


# ------------------------------------------------------------------ layout + PDF
SHEETS = {"A0": (33.110, 46.811), "A1": (23.386, 33.110), "ARCH-E": (36.0, 48.0)}


def layout(
    pieces, sheet=(33.110, 46.811), margin=0.8, gap=0.7, header=2.6, caption=0.35, sort=True
):
    """Pack pieces onto sheets: rows of columns, tallest pieces first, shorter pieces stacked under narrower-or-equal ones.
    Returns a list of sheets, each a list of (piece, x, y)."""
    SW, SH = sheet
    order = sorted(pieces, key=lambda p: (-p.H, -p.W)) if sort else list(pieces)
    sheets = [[]]
    shelves = [[]]  # per sheet: rows as dict(y, h, x, cols=[[x, width, next y]])
    for p in order:
        if p.W > SW - 2 * margin or p.H + caption > SH - 2 * margin - header:
            raise ValueError(f"{p.name} ({p.W:.1f} x {p.H:.1f} in) does not fit the sheet")
        w = max(
            p.W, min(0.09 * len(caption_text(p)) + 2.1, SW - 2 * margin)
        )  # leave room for the caption
        hgt = p.H + caption
        done = False
        for si in range(len(sheets)):
            for sh in shelves[si]:
                for col in sh["cols"]:  # stack under an earlier piece
                    if w <= col[1] + 1e-6 and col[2] + hgt <= sh["y"] + sh["h"] + 1e-6:
                        sheets[si].append((p, col[0], col[2] + caption))
                        col[2] += hgt + gap
                        done = True
                        break
                if done:
                    break
                if hgt <= sh["h"] + 1e-6 and sh["x"] + w <= SW - margin:  # new column in this row
                    sh["cols"].append([sh["x"], w, sh["y"] + hgt + gap])
                    sheets[si].append((p, sh["x"], sh["y"] + caption))
                    sh["x"] += w + gap
                    done = True
                    break
            if done:
                break
            y = (
                margin + header
                if not shelves[si]
                else shelves[si][-1]["y"] + shelves[si][-1]["h"] + gap
            )
            if y + hgt <= SH - margin:  # new row on this sheet
                shelves[si].append(
                    dict(y=y, h=hgt, x=margin + w + gap, cols=[[margin, w, y + hgt + gap]])
                )
                sheets[si].append((p, margin, y + caption))
                done = True
                break
        if not done:  # new sheet
            y = margin + header
            shelves.append(
                [dict(y=y, h=hgt, x=margin + w + gap, cols=[[margin, w, y + hgt + gap]])]
            )
            sheets.append([(p, margin, y + caption)])
    return sheets


# Regular / bold TrueType pairs tried in order; the first pair whose files both exist is used.
# Carlito is metric-compatible with Calibri (the font the library was tuned with). If none is
# found, the PDF falls back to the built-in Helvetica, which cannot draw the inch-mark glyph.
FONT_CANDIDATES = (
    (
        "/usr/share/fonts/truetype/crosextra/Carlito-Regular.ttf",
        "/usr/share/fonts/truetype/crosextra/Carlito-Bold.ttf",
    ),
    (
        "/usr/share/fonts/truetype/carlito/Carlito-Regular.ttf",
        "/usr/share/fonts/truetype/carlito/Carlito-Bold.ttf",
    ),
    (
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    ),
    ("/usr/share/fonts/TTF/DejaVuSans.ttf", "/usr/share/fonts/TTF/DejaVuSans-Bold.ttf"),
    (
        "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    ),
    ("C:/Windows/Fonts/calibri.ttf", "C:/Windows/Fonts/calibrib.ttf"),
    ("C:/Windows/Fonts/arial.ttf", "C:/Windows/Fonts/arialbd.ttf"),
    (
        "/System/Library/Fonts/Supplemental/Arial.ttf",
        "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
    ),
    ("/Library/Fonts/Arial.ttf", "/Library/Fonts/Arial Bold.ttf"),
)


def find_fonts(candidates=FONT_CANDIDATES):
    """First (regular, bold) TrueType pair that exists, or None for the built-in Helvetica."""
    for reg, bold in candidates:
        if os.path.isfile(reg) and os.path.isfile(bold):
            return reg, bold
    return None


def write_pdf(
    path,
    sheets,
    sheet=(33.110, 46.811),
    title="",
    credit="",
    notes=(),
    outline_only=False,
    font=None,
    fontb=None,
    tmp=None,
    under_dpi=300,
    grey=70,
):
    from PIL import Image
    from reportlab.lib.utils import ImageReader
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.pdfgen import canvas

    if tmp is None:
        tmp = tempfile.gettempdir()
    if font is None or fontb is None:
        pair = find_fonts()
        if pair:
            font, fontb = font or pair[0], fontb or pair[1]
    if font and fontb:
        pdfmetrics.registerFont(TTFont("Lab", font))
        pdfmetrics.registerFont(TTFont("LabB", fontb))
        F, FB, inch_mark, dot = "Lab", "LabB", "″", "·"
    else:
        F, FB, inch_mark, dot = "Helvetica", "Helvetica-Bold", " in", "-"
    IN = 72.0
    PW, PH = sheet[0] * IN, sheet[1] * IN
    c = canvas.Canvas(path, pagesize=(PW, PH))
    c.setTitle(title)
    placed = {}
    for si, items in enumerate(sheets):
        if not outline_only:
            c.setFont(FB, 30)
            c.drawString(0.8 * IN, PH - 1.2 * IN, title)
            c.setFont(F, 14)
            c.drawString(
                0.8 * IN,
                PH - 1.2 * IN - 24,
                f"Sheet {si + 1} of {len(sheets)}  {dot}  print at 100% / actual size, no scaling  {dot}  "
                "every piece is drawn complete: nothing is cut on the fold, nothing needs taping",
            )
            c.drawString(
                0.8 * IN,
                PH - 1.2 * IN - 42,
                "Black outline = cutting line.  Grey = original labels and markings from the designer.  "
                "Grey dash-dot line = centre (the original fold line), not a cut line.",
            )
            c.setFont(F, 10.5)
            c.setFillGray(0.35)
            yy = PH - 1.2 * IN - 58
            for n in list(notes) + [credit]:
                c.drawString(0.8 * IN, yy, n)
                yy -= 13
            c.setFillGray(0)
            sx = PW - 0.8 * IN - 72 - 30 - 141.732
            sy = PH - 0.6 * IN
            mmsz = 50 / 25.4 * 72
            c.setLineWidth(0.9)
            c.rect(sx, sy - 72, 72, 72)
            c.rect(sx + 102, sy - mmsz, mmsz, mmsz)
            c.setFont(FB, 11)
            c.drawCentredString(sx + 36, sy - 40, "1 inch")
            c.drawCentredString(sx + 102 + mmsz / 2, sy - mmsz / 2 - 4, "5 cm")
        for p, ox, oy in items:
            placed[p.name] = (si + 1, ox, oy)
            X = lambda x: (ox + x) * IN
            Y = lambda y: PH - (oy + y) * IN
            if not outline_only:
                if p.under is not None:
                    u = p.under
                    if under_dpi != DPI:
                        u = cv2.resize(
                            u,
                            None,
                            fx=under_dpi / DPI,
                            fy=under_dpi / DPI,
                            interpolation=cv2.INTER_AREA,
                        )
                    u = (255 - (255 - u.astype(np.float32)) * (1 - grey / 255.0)).astype(np.uint8)
                    f = os.path.join(tmp, f"under_{p.name}.png")
                    Image.fromarray(u).save(f)
                    uw, uh = p.under.shape[1] / DPI, p.under.shape[0] / DPI
                    c.drawImage(
                        ImageReader(f),
                        X(p.under_off[0]),
                        Y(p.under_off[1] + uh),
                        uw * IN,
                        uh * IN,
                        mask=[254, 255],
                    )
                for a, b in p.centre_lines:
                    c.saveState()
                    c.setStrokeGray(0.5)
                    c.setLineWidth(0.5)
                    c.setDash([14, 4, 2, 4])
                    c.line(X(a[0]), Y(a[1]), X(b[0]), Y(b[1]))
                    c.restoreState()
                cap = caption_text(p)
                c.setFont(FB, 13)
                c.drawString(X(0), Y(-0.12), cap)
                tw = c.stringWidth(cap, FB, 13)
                c.setFont(F, 9)
                c.setFillGray(0.35)
                c.drawString(
                    X(0) + tw + 10,
                    Y(-0.12),
                    f"{p.W:.2f}{inch_mark} × {p.H:.2f}{inch_mark} ({p.W * 25.4:.0f} × {p.H * 25.4:.0f} mm)",
                )
                c.setFillGray(0)
                if p.rect and labels_fit(p):
                    c.setFont(F, 10)
                    yy = Y(0.35)
                    for l in p.labels:
                        c.drawString(X(0.25), yy, l)
                        yy -= 13
            c.setLineWidth(0.9)
            c.setLineJoin(0)
            path_ = c.beginPath()
            path_.moveTo(X(p.poly[0][0]), Y(p.poly[0][1]))
            for x, y in p.poly[1:]:
                path_.lineTo(X(x), Y(y))
            path_.close()
            c.drawPath(path_, stroke=1, fill=0)
        c.showPage()
    c.save()
    return placed


# ------------------------------------------------------------------ verification
def verify(outline_pdf, pieces, placed, outdir, tol_px=5):
    """Every outline pixel of the output must lie on a source line (direct or mirrored). Returns report rows."""
    os.makedirs(outdir, exist_ok=True)
    rows = []
    for p in pieces:
        if p.src is None:
            continue
        page, ox, oy = placed[p.name]
        pad = 20
        x = int(round(ox * DPI)) - pad
        y = int(round(oy * DPI)) - pad
        w = p.src.shape[1] + 2 * pad
        h = p.src.shape[0] + 2 * pad
        out = os.path.join(outdir, f"v_{p.name}")
        _pdftoppm(
            [
                "-r",
                str(DPI),
                "-gray",
                "-png",
                "-f",
                str(page),
                "-l",
                str(page),
                "-x",
                str(x),
                "-y",
                str(y),
                "-W",
                str(w),
                "-H",
                str(h),
                "-singlefile",
                outline_pdf,
                out,
            ]
        )
        mine = (cv2.imread(out + ".png", 0) < 160).astype(np.uint8)
        src = np.zeros_like(mine)
        dx = int(round(pad + (ox * DPI - round(ox * DPI)) + p.under_off[0] * DPI))
        dy = int(round(pad + p.under_off[1] * DPI))
        hh = min(p.src.shape[0], src.shape[0] - dy)
        ww = min(p.src.shape[1], src.shape[1] - dx)
        src[dy : dy + hh, dx : dx + ww] = p.src[:hh, :ww]
        dS = cv2.distanceTransform(1 - src, cv2.DIST_L2, 5)
        dist = dS[mine > 0]
        off = float((dist > tol_px).mean())
        rows.append(
            dict(
                piece=p.name,
                size_in=(round(p.W, 3), round(p.H, 3)),
                max_px=float(dist.max()),
                p99_px=float(np.percentile(dist, 99)),
                frac_off=off,
                max_mm=float(dist.max()) / DPI * 25.4,
                notes=p.notes,
            )
        )
        ov = np.full(src.shape + (3,), 255, np.uint8)
        k = np.ones((5, 5), np.uint8)
        sd = cv2.dilate(src, k) > 0
        md = cv2.dilate(mine, k) > 0
        ov[sd] = (0, 0, 255)
        ov[md & sd] = (0, 0, 0)
        ov[md & ~sd] = (255, 120, 0)
        far = (
            cv2.dilate(((dS > tol_px) & (mine > 0)).astype(np.uint8), np.ones((25, 25), np.uint8))
            > 0
        )
        ov[far & ~md & ~sd] = (0, 220, 255)  # yellow halo where the outline is off the source
        yy, xx = np.unravel_index(
            np.argmax(np.where(mine > 0, dS, 0)), dS.shape
        )  # close-up of the worst spot
        y0 = int(np.clip(yy - 220, 0, max(ov.shape[0] - 440, 0)))
        x0 = int(np.clip(xx - 220, 0, max(ov.shape[1] - 440, 0)))
        cv2.imwrite(os.path.join(outdir, f"worst_{p.name}.png"), ov[y0 : y0 + 440, x0 : x0 + 440])
        sc = 1000 / max(ov.shape[:2])
        cv2.imwrite(
            os.path.join(outdir, f"ov_{p.name}.png"),
            cv2.resize(ov, None, fx=sc, fy=sc, interpolation=cv2.INTER_AREA),
        )
    return rows


def probe(gray, path, step=500, scale=0.22):
    """Save a small copy of a page with a labelled pixel grid, for reading rough coordinates."""
    im = cv2.cvtColor(
        cv2.resize(gray, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA), cv2.COLOR_GRAY2BGR
    )
    for v in range(0, gray.shape[1], step):
        cv2.line(im, (int(v * scale), 0), (int(v * scale), im.shape[0]), (255, 170, 80), 1)
        cv2.putText(
            im, str(v), (int(v * scale) + 2, 11), cv2.FONT_HERSHEY_SIMPLEX, 0.38, (200, 60, 0), 1
        )
    for v in range(0, gray.shape[0], step):
        cv2.line(im, (0, int(v * scale)), (im.shape[1], int(v * scale)), (255, 170, 80), 1)
        cv2.putText(
            im, str(v), (2, int(v * scale) - 2), cv2.FONT_HERSHEY_SIMPLEX, 0.38, (200, 60, 0), 1
        )
    cv2.imwrite(path, im)


# ------------------------------------------------------------------ command line
def _probe(pdf, tag, pages):
    ims = []
    for p in pages:
        g = render(pdf, p, f"{tag}/cache")
        f = f"{tag}/probe{p}.png"
        probe(g, f)
        im = cv2.imread(f)
        cv2.putText(
            im,
            f"page {p}",
            (im.shape[1] // 2 - 40, 28),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.8,
            (0, 0, 255),
            2,
        )
        ims.append(im)
    h = max(i.shape[0] for i in ims)
    ims = [
        cv2.copyMakeBorder(i, 0, h - i.shape[0], 0, 8, cv2.BORDER_CONSTANT, value=(120, 120, 120))
        for i in ims
    ]
    out = tag + "/probe_" + "_".join(map(str, pages)) + ".png"
    cv2.imwrite(out, np.hstack(ims))
    print(out, "(page px = image px / 0.22; each page tile is offset by its width + 8)")
    return out


def _survey(pdf, tag, pages, gap=0):
    """List every closed outline on the pages: bounding box, size, a seed point, its corners, and boxes drawn inside it."""
    for pg in pages:
        g = render(pdf, pg, f"{tag}/cache")
        d = dark(g)
        h, w = d.shape
        kg = np.ones((2 * gap + 1,) * 2, np.uint8)
        bar = cv2.dilate(d, kg) if gap else d
        ff = np.zeros((h + 2, w + 2), np.uint8)
        for cx, cy in ((0, 0), (w - 1, 0), (0, h - 1), (w - 1, h - 1)):
            if not bar[cy, cx] and not ff[cy + 1, cx + 1]:
                cv2.floodFill(
                    bar.copy(), ff, (cx, cy), 1, flags=4 | (1 << 8) | cv2.FLOODFILL_MASK_ONLY
                )
        outside = cv2.dilate(ff[1:-1, 1:-1], kg) if gap else ff[1:-1, 1:-1]
        n, lab, st, _ = cv2.connectedComponentsWithStats((outside == 0).astype(np.uint8), 8)
        print(f"-- page {pg} ({w}x{h} px)")
        for i in range(1, n):
            x, y, ww, hh, a = st[i]
            if max(ww, hh) < 300 or min(ww, hh) < 80 or a < 0.3 * ww * hh:
                continue
            comp = (lab == i).astype(np.uint8)
            dt = cv2.distanceTransform(((comp > 0) & (d == 0)).astype(np.uint8), cv2.DIST_L2, 5)
            sy, sx = np.unravel_index(dt.argmax(), dt.shape)
            cs, _ = cv2.findContours(
                cv2.erode(comp, np.ones((7, 7), np.uint8)), cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE
            )
            if not cs:
                continue
            ap = cv2.approxPolyDP(max(cs, key=cv2.contourArea), 10, True)[:, 0, :]
            print(
                f"  outline x{x}-{x + ww} y{y}-{y + hh}  {ww / DPI:.2f} x {hh / DPI:.2f} in  seed ({sx},{sy})  corners",
                [tuple(int(v) for v in p) for p in ap][:24],
            )
            n2, lab2, st2, _ = cv2.connectedComponentsWithStats(
                ((comp > 0) & (d == 0)).astype(np.uint8), 4
            )
            big = 1 + int(np.argmax(st2[1:, 4])) if n2 > 1 else 0
            for j in range(
                1, n2
            ):  # boxes drawn inside the piece: test squares, marker squares, zip boxes
                bx, by, bw, bh, ba = st2[j]
                if j != big and min(bw, bh) >= 150 and ba > 0.6 * bw * bh:
                    print(
                        f"      box inside: erase/keep box ({bx - 15},{by - 15},{bx + bw + 15},{by + bh + 15})  {bw / DPI:.2f} x {bh / DPI:.2f} in"
                    )


def _run(spec_path, out):
    import importlib.util

    os.makedirs(out, exist_ok=True)
    sp = importlib.util.spec_from_file_location("spec", spec_path)
    spec = importlib.util.module_from_spec(sp)
    sp.loader.exec_module(spec)
    pieces = spec.build(sys.modules[__name__])
    sheet = SHEETS[getattr(spec, "SHEET", "A0")]
    sheets = layout(pieces, sheet)
    kw = dict(
        sheet=sheet, title=spec.TITLE, credit=spec.CREDIT, notes=getattr(spec, "NOTES", ()), tmp=out
    )
    placed = write_pdf(os.path.join(out, spec.OUT), sheets, **kw)
    write_pdf(os.path.join(out, "outline_only.pdf"), sheets, outline_only=True, **kw)
    rows = verify(os.path.join(out, "outline_only.pdf"), pieces, placed, os.path.join(out, "v"))
    print(f"{len(pieces)} pieces on {len(sheets)} sheet(s)")
    for p in pieces:
        r = next((r for r in rows if r["piece"] == p.name), None)
        v = "stated-size rectangle"
        if r:
            v = "max %.2f mm, p99 %.1fpx, off-source %.1f%%  " % (
                r["max_mm"],
                r["p99_px"],
                100 * r["frac_off"],
            ) + " ".join(r["notes"])
        print("  %-10s %6.3f x %6.3f in   %s" % (p.name, p.W, p.H, v))
    return pieces, rows


def _selftest(out=None):
    """Synthetic pattern: a half piece on the fold, split over two pages. Checks join, unfold, scale and verify."""
    from reportlab.pdfgen import canvas

    if out is None:
        out = os.path.join(tempfile.gettempdir(), "patternlib_selftest")
    os.makedirs(out, exist_ok=True)
    pdf = os.path.join(out, "synthetic.pdf")
    I = 72.0
    PH = 11 * I
    c = canvas.Canvas(pdf, pagesize=(8.5 * I, PH))
    c.setLineWidth(1)
    c.rect(1 * I, PH - 5 * I, 5 * I, 4 * I)
    c.drawString(2 * I, PH - 3 * I, "TOP HALF")
    c.showPage()
    p = c.beginPath()
    p.moveTo(1 * I, PH - 1 * I)
    p.lineTo(6 * I, PH - 1 * I)
    p.lineTo(6 * I, PH - 4 * I)
    p.lineTo(3 * I, PH - 4 * I)
    k = 0.5523 * 2 * I
    p.curveTo(3 * I - k, PH - 4 * I, 1 * I, PH - 2 * I - k, 1 * I, PH - 2 * I)
    p.close()
    c.setLineWidth(1)
    c.drawPath(p)
    c.drawString(3 * I, PH - 2 * I, "BOTTOM HALF")
    c.showPage()
    c.save()
    g1 = render(pdf, 1, out + "/cache")
    g2 = render(pdf, 2, out + "/cache")
    P = Piece("T", "self-test")
    i = P.add(Fragment(g1, [(1400, 800)]))
    P.join(Fragment(g2, [(1600, 600)]), [(400, 400), (2400, 400)], i, [(400, 2000), (2400, 2000)])
    P.unfold(i, (2400, 400), (2400, 2000))
    P.build()
    R = rect_piece("R", "rect", 1, 2, ["label"])
    sheets = layout([P, R], SHEETS["A1"])
    placed = write_pdf(out + "/t.pdf", sheets, SHEETS["A1"], tmp=out)
    placed = write_pdf(out + "/o.pdf", sheets, SHEETS["A1"], outline_only=True, tmp=out)
    r = verify(out + "/o.pdf", [P, R], placed, out + "/v")[0]
    ok = abs(P.W - 10) < 0.02 and abs(P.H - 7) < 0.02 and r["max_mm"] < 0.4
    print(
        "self-test",
        "PASSED" if ok else "FAILED",
        "size %.3f x %.3f in (expect 10 x 7), max deviation %.2f mm" % (P.W, P.H, r["max_mm"]),
    )
    return ok


USAGE = """  selftest [dir]                       synthetic check of the whole pipeline
  survey <pdf> <tag> <page,...> [gap]  list outlines with seed points, corners and inner boxes
  probe <pdf> <tag> <page,page,...>    gridded page views for reading coordinates
  run <spec.py> <outdir>               build, write the PDF, verify, print the report"""


def _pages(s):
    return [int(x) for x in s.split(",")]


def main(argv=None):
    """Command-line entry. Returns the process exit code."""
    a = list(sys.argv[1:] if argv is None else argv)
    cmd = a[0] if a else ""
    if cmd in ("-h", "--help"):
        print("usage: patternlib <command> ...\n" + USAGE)
        return 0
    if cmd == "selftest" and len(a) <= 2:
        return 0 if _selftest(a[1] if len(a) > 1 else None) else 1
    if cmd == "survey" and len(a) in (4, 5):
        _survey(a[1], a[2], _pages(a[3]), int(a[4]) if len(a) > 4 else 0)
        return 0
    if cmd == "probe" and len(a) == 4:
        _probe(a[1], a[2], _pages(a[3]))
        return 0
    if cmd == "run" and len(a) == 3:
        _run(a[1], a[2])
        return 0
    print("usage:\n" + USAGE, file=sys.stderr)
    return 64
