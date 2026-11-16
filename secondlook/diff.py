"""Unified-diff parsing.

GitHub only accepts inline review comments on lines that appear in a diff
hunk (added or context lines on the RIGHT side), so we keep that set per file
and snap/discard findings that fall outside it.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

_HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@(.*)$")


@dataclass
class Hunk:
    old_start: int
    old_len: int
    new_start: int
    new_len: int
    header: str
    lines: list[str] = field(default_factory=list)


@dataclass
class FileDiff:
    old_path: str | None
    new_path: str | None
    hunks: list[Hunk] = field(default_factory=list)
    is_binary: bool = False
    is_symlink: bool = False

    @property
    def path(self) -> str:
        return self.new_path or self.old_path or ""

    @property
    def deleted(self) -> bool:
        return self.new_path is None

    @property
    def added_lines(self) -> set[int]:
        out = set()
        for h in self.hunks:
            n = h.new_start
            for l in h.lines:
                if l.startswith("+"):
                    out.add(n)
                    n += 1
                elif l.startswith(" ") or l == "":
                    n += 1
        return out

    @property
    def commentable_lines(self) -> set[int]:
        out = set()
        for h in self.hunks:
            n = h.new_start
            for l in h.lines:
                if l.startswith("+") or l.startswith(" ") or l == "":
                    out.add(n)
                    n += 1
        return out

    @property
    def removed_old_lines(self) -> set[int]:
        out = set()
        for h in self.hunks:
            o = h.old_start
            for l in h.lines:
                if l.startswith("-"):
                    out.add(o)
                    o += 1
                elif l.startswith(" ") or l == "":
                    o += 1
        return out

    def text(self) -> str:
        parts = [f"--- {'a/' + self.old_path if self.old_path else '/dev/null'}",
                 f"+++ {'b/' + self.new_path if self.new_path else '/dev/null'}"]
        for h in self.hunks:
            parts.append(f"@@ -{h.old_start},{h.old_len} +{h.new_start},{h.new_len} @@{h.header}")
            parts.extend(h.lines)
        return "\n".join(parts)

    def annotated(self) -> str:
        """The diff with new-file line numbers in a gutter, so the model can
        cite exact lines (it is bad at counting from hunk headers)."""
        out = [f"### {self.path}"]
        for h in self.hunks:
            out.append(f"@@ -{h.old_start},{h.old_len} +{h.new_start},{h.new_len} @@{h.header}")
            n = h.new_start
            for l in h.lines:
                if l.startswith("+"):
                    out.append(f"{n:>5} + {l[1:]}")
                    n += 1
                elif l.startswith("-"):
                    out.append(f"      - {l[1:]}")
                elif l.startswith("\\"):
                    continue
                else:
                    out.append(f"{n:>5}   {l[1:] if l else ''}")
                    n += 1
        return "\n".join(out)

    def changed_line_count(self) -> int:
        return sum(1 for h in self.hunks for l in h.lines if l[:1] in "+-")


def _unquote(p: str) -> str:
    """Decode git's C-style quoted path ("caf\\303\\251.py" -> café.py)."""
    import codecs

    try:
        return codecs.escape_decode(p[1:-1].encode("utf-8"))[0].decode("utf-8")
    except (ValueError, UnicodeDecodeError):
        return p[1:-1]


def _strip(p: str) -> str | None:
    p = p.split("\t")[0].strip()
    if p == "/dev/null":
        return None
    if p.startswith('"') and p.endswith('"'):
        p = _unquote(p)
    return p[2:] if p[:2] in ("a/", "b/") else p


def parse(diff_text: str) -> list[FileDiff]:
    files: list[FileDiff] = []
    cur: FileDiff | None = None
    hunk: Hunk | None = None
    remaining_old = remaining_new = 0
    # split("\n"), not splitlines(): the latter also breaks on form feed, \x1c-\x1e,
    # \x85, U+2028/2029 and lone CR, which appear inside real source lines.
    lines = diff_text.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    for raw in lines:
        if raw.endswith("\r") and not (hunk is not None and (remaining_old > 0 or remaining_new > 0)):
            raw = raw[:-1]
        if hunk is not None and (remaining_old > 0 or remaining_new > 0):
            if raw.startswith("\\"):
                continue
            hunk.lines.append(raw)
            tag = raw[:1]
            if tag == "+":
                remaining_new -= 1
            elif tag == "-":
                remaining_old -= 1
            else:
                remaining_old -= 1
                remaining_new -= 1
            continue
        if raw.startswith("diff --git "):
            m = re.match(r'^diff --git ("a/.*?"|a/.*?) ("b/.*"|b/.*)$', raw)
            cur = FileDiff(old_path=_strip(m.group(1)) if m else None, new_path=_strip(m.group(2)) if m else None)
            files.append(cur)
            hunk = None
        elif raw.startswith("--- ") and cur is not None:
            cur.old_path = _strip(raw[4:])
        elif raw.startswith("+++ ") and cur is not None:
            cur.new_path = _strip(raw[4:])
        elif raw.startswith("Binary files") and cur is not None:
            cur.is_binary = True
        elif raw.startswith("new file mode") and cur is not None:
            cur.old_path = None
            cur.is_symlink = cur.is_symlink or raw.strip().endswith("120000")
        elif cur is not None and (raw.startswith("new mode 120000") or
                                  (raw.startswith("index ") and raw.strip().endswith(" 120000"))):
            cur.is_symlink = True
        elif raw.startswith("deleted file mode") and cur is not None:
            cur.new_path = None
        elif (m := _HUNK.match(raw)) and cur is not None:
            hunk = Hunk(int(m.group(1)), int(m.group(2) or 1), int(m.group(3)), int(m.group(4) or 1), m.group(5))
            remaining_old, remaining_new = hunk.old_len, hunk.new_len
            cur.hunks.append(hunk)
    return files


def nearest_commentable(fd: FileDiff, line: int, max_distance: int = 3) -> int | None:
    lines = fd.commentable_lines
    if line in lines:
        return line
    best = min(lines, key=lambda l: abs(l - line), default=None)
    if best is not None and abs(best - line) <= max_distance:
        return best
    return None
