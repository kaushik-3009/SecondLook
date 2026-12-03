"""Generate docs/assets/how-it-works.svg: an animated walk through one review.

    python scripts/make_demo_svg.py

A pull request arrives; three suspicions appear; the first one's test fails on the
pull request and passes on main (proven), the second one's test passes (dropped),
the third is a style point (dropped); the proven bug is posted with its test output
and a checked fix. Pure SVG + CSS animation, so GitHub renders it in the README;
light and dark themes follow the viewer's setting, and with reduced motion the
final frame is shown.
"""
from __future__ import annotations

from pathlib import Path
from xml.sax.saxutils import escape

OUT = Path(__file__).resolve().parent.parent / "docs" / "assets" / "how-it-works.svg"
T = 14.0          # loop length, seconds
HOLD_END = 13.0   # everything visible until here, then fades out
W, H = 880, 400

anims: list[str] = []
shapes: list[str] = []


def _kf(name: str, stops: list[tuple[float, float]]) -> None:
    body = " ".join(f"{max(0.0, min(100.0, t / T * 100)):.2f}%{{opacity:{o}}}" for t, o in stops)
    anims.append(f"@keyframes {name}{{{body}}} .{name}{{animation:{name} {T}s linear infinite;}}")


def show(t: float, cls: str | None = None) -> str:
    """Class for an element that fades in at t and stays until the loop ends."""
    name = cls or f"s{len(anims)}"
    _kf(name, [(0, 0), (t, 0), (t + 0.35, 1), (HOLD_END, 1), (HOLD_END + 0.5, 0), (T, 0)])
    return name


def dim(t_in: float, t_dim: float) -> str:
    """Fades in at t_in, dims to 0.38 at t_dim (a dropped suspicion)."""
    name = f"d{len(anims)}"
    _kf(name, [(0, 0), (t_in, 0), (t_in + 0.35, 1), (t_dim, 1), (t_dim + 0.4, 0.38), (HOLD_END, 0.38),
               (HOLD_END + 0.5, 0), (T, 0)])
    return name


def text(x, y, s, cls, anim=None, anchor="start", weight=None):
    a = f' class="{cls}{" a " + anim if anim else ""}"'
    w = f' font-weight="{weight}"' if weight else ""
    shapes.append(f'<text x="{x}" y="{y}"{a} text-anchor="{anchor}"{w}>{escape(s)}</text>')


def rect(x, y, w, h, cls, anim=None, r=8):
    a = f' class="{cls}{" a " + anim if anim else ""}"'
    shapes.append(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="{r}"{a}/>')


def group(anim, inner_fn):
    start = len(shapes)
    inner_fn()
    inner = "\n".join(shapes[start:])
    del shapes[start:]
    shapes.append(f'<g class="a {anim}">\n{inner}\n</g>')


# ---- timeline (seconds)
T_PR, T_COL1, T_COL2, T_COL3 = 0.2, 0.7, 3.4, 8.2
SUSPECTS = [  # (title, appear, dropped_at or None)
    ("last_n returns n−1 items", 1.2, None),
    ("total([]) raises an error", 1.8, 6.4),
    ("rename last_n for clarity", 2.4, 7.4),
]

# ---- frame
rect(0, 0, W, H, "bg", r=14)
group(show(T_PR), lambda: (
    rect(24, 18, W - 48, 44, "bar"),
    text(44, 45, "Pull request #482", "t"),
    text(178, 45, "Avoid negative slicing in last_n", "m"),
    text(W - 44, 45, "mylib/seq.py  +2 −1", "mono m", anchor="end"),
))

cols = [(24, "1 · Suspect", "the model reads the change", T_COL1),
        (314, "2 · Prove", "a test runs in the sandbox", T_COL2),
        (604, "3 · Speak", "only what was proven", T_COL3)]
for x, title, sub, t in cols:
    group(show(t), lambda x=x, title=title, sub=sub: (
        rect(x, 82, 252, 296, "col", r=12),
        text(x + 16, 108, title, "t"),
        text(x + 16, 126, sub, "m small"),
    ))

# arrows between columns
for x, t in ((276, T_COL2 - 0.2), (566, T_COL3 - 0.2)):
    group(show(t), lambda x=x: shapes.append(
        f'<path d="M{x + 6} 230 L{x + 32} 230" class="ln"/><path d="M{x + 32} 225 L{x + 38} 230 L{x + 32} 235 Z" class="arrowhead"/>'))

# suspects
ys = [146, 214, 282]
for (title, t, dropped), y in zip(SUSPECTS, ys):
    anim = dim(t, dropped) if dropped else show(t)
    group(anim, lambda title=title, y=y: (rect(40, y, 220, 52, "card"), text(54, y + 22, "suspected", "k"),
                                          text(54, y + 41, title, "mono b")))

# prove
group(show(3.8), lambda: (rect(330, 146, 220, 52, "card"), text(344, 168, "on this PR", "m small"),
                          text(536, 168, "✗ fails", "fail mono", anchor="end")))
group(show(4.6), lambda: text(344, 188, "same test on main", "m small"))
group(show(4.6), lambda: text(536, 188, "✓ passes", "pass mono", anchor="end"))
# proven: the suspicion and its test turn green
group(show(5.3), lambda: (rect(40, 146, 220, 52, "okline"), rect(330, 146, 220, 52, "okline")))
group(show(5.9), lambda: (rect(330, 214, 220, 52, "card"), text(344, 236, "on this PR", "m small"),
                          text(536, 236, "✓ passes", "pass mono", anchor="end"),
                          text(344, 256, "the code was right: dropped", "m small")))
group(show(6.9), lambda: (rect(330, 282, 220, 52, "card"), text(344, 304, "style, not a bug", "m small"),
                          text(344, 324, "dropped, never posted", "m small")))

# speak: the posted comment
group(show(8.7), lambda: (rect(620, 146, 220, 188, "comment", r=10),
                          rect(634, 160, 18, 18, "av", r=4), text(643, 173, "S", "avt small", anchor="middle", weight="700"),
                          text(660, 174, "second-look", "t small"),
                          text(634, 202, "last_n returns n−1 items", "t small")))
group(show(9.3), lambda: text(634, 224, "✓ confirmed by a failing test", "pass small"))
group(show(9.8), lambda: (rect(634, 234, 192, 26, "code", r=6), text(642, 251, "assert [5] == [4, 5]", "mono codet small")))
group(show(10.4), lambda: (text(634, 282, "fix checked: the test passes", "m small"),
                           rect(634, 290, 192, 26, "add", r=6), text(642, 307, "start = len(items) - n", "mono addt small")))
group(show(11.1), lambda: text(634, 360, "2 suspicions dropped", "m small"))

css = """
.bg{fill:var(--bg)} .bar{fill:var(--panel);stroke:var(--line)} .col{fill:var(--panel);stroke:var(--line)}
.card{fill:var(--bg);stroke:var(--line)} .comment{fill:var(--bg);stroke:var(--accent)} .code{fill:var(--codebg)}
.add{fill:var(--addbg)} .okline{fill:none;stroke:var(--pass);stroke-width:2} .av{fill:var(--accent)} .pillp{fill:var(--addbg)}
.ln{stroke:var(--muted);stroke-width:1.6;fill:none} .arrowhead{fill:var(--muted)}
text{font-family:system-ui,-apple-system,"Segoe UI",Helvetica,Arial,sans-serif;font-size:14px;fill:var(--ink)}
.mono{font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;font-size:13px}
.t{font-weight:600} .m{fill:var(--muted)} .small{font-size:12px} .b{fill:var(--ink)}
.k{font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;font-size:10px;letter-spacing:.08em;fill:var(--accent);text-transform:uppercase}
.fail{fill:var(--fail)} .pass{fill:var(--pass)} .avt{fill:#fff} .codet{fill:var(--fail)} .addt{fill:var(--pass)}
:root{--bg:#ffffff;--panel:#f5f7fa;--line:#dde2ea;--ink:#141a26;--muted:#5b6577;--accent:#2742c9;--pass:#1f7a43;
--fail:#b3261e;--codebg:#fcebea;--addbg:#e7f6ec}
@media (prefers-color-scheme: dark){:root{--bg:#0d1117;--panel:#161b22;--line:#30363d;--ink:#e6edf3;--muted:#9aa4b5;
--accent:#8ea2ff;--pass:#6fd08f;--fail:#f2837a;--codebg:#3a1716;--addbg:#12301e}}
"""
reduced = "@media (prefers-reduced-motion: reduce){.a{animation:none !important;opacity:1 !important}}"

svg = (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" width="{W}" height="{H}" role="img" '
       f'aria-label="One review, animated: three suspicions; the first is proven by a test that fails on the pull request '
       f'and passes on main, the other two are dropped; the proven bug is posted with its test output and a checked fix">\n'
       f"<style>{css}\n{chr(10).join(anims)}\n{reduced}</style>\n" + "\n".join(shapes) + "\n</svg>\n")
OUT.write_text(svg)
print(f"wrote {OUT} ({len(svg)} bytes)")
