"""Cut a release: bump the version, date the changelog section, commit and tag.

    python scripts/release.py 0.4.0            # or: make release VERSION=0.4.0
    python scripts/release.py 0.4.0 --dry-run

Steps (all local; pushing is a separate, explicit step):
  1. working tree must be clean and tests must pass
  2. secondlook/__init__.py __version__ = VERSION (the single source; pyproject reads it)
  3. CHANGELOG.md: "## [Unreleased]" entries move under "## [VERSION] - today", compare links updated
  4. commit "Release vVERSION" and create annotated tag vVERSION with the changelog section as its message
Then: git push origin <branch> && git push origin vVERSION   (the tag triggers .github/workflows/release.yml)
"""
from __future__ import annotations

import argparse
import datetime as dt
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
INIT = ROOT / "secondlook" / "__init__.py"
CHANGELOG = ROOT / "CHANGELOG.md"
SEMVER = re.compile(r"^\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?$")


def sh(*args: str, check: bool = True) -> str:
    return subprocess.run(args, cwd=ROOT, check=check, capture_output=True, text=True).stdout


def current_version() -> str:
    return re.search(r'__version__ = "([^"]+)"', INIT.read_text()).group(1)


def changelog_section(text: str, version: str) -> str:
    m = re.search(rf"^## \[{re.escape(version)}\][^\n]*\n(.*?)(?=^## \[|^\[Unreleased\]:)", text, re.S | re.M)
    return m.group(1).strip() if m else ""


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("version")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--skip-tests", action="store_true")
    a = ap.parse_args(argv)
    new, old = a.version.lstrip("v"), current_version()
    if not SEMVER.match(new):
        sys.exit(f"not a semantic version: {new}")
    if tuple(map(int, new.split("-")[0].split("."))) <= tuple(map(int, old.split("-")[0].split("."))):
        sys.exit(f"{new} must be greater than the current {old}")
    if sh("git", "status", "--porcelain").strip():
        sys.exit("working tree is not clean")
    if sh("git", "tag", "-l", f"v{new}").strip():
        sys.exit(f"tag v{new} already exists")
    text = CHANGELOG.read_text()
    unreleased = re.search(r"^## \[Unreleased\]\n(.*?)(?=^## \[)", text, re.S | re.M)
    if not unreleased or not unreleased.group(1).strip():
        sys.exit("CHANGELOG.md has no entries under ## [Unreleased]")
    if not a.skip_tests:
        print("running tests…")
        if subprocess.run([sys.executable, "-m", "pytest", "-q"], cwd=ROOT).returncode:
            sys.exit("tests failed")

    today = dt.date.today().isoformat()
    text = text.replace("## [Unreleased]\n", f"## [Unreleased]\n\n## [{new}] - {today}\n", 1)
    text = re.sub(r"^\[Unreleased\]: (.*)/compare/v[^.]+\.[^.]+\.[^.]+\.\.\.HEAD$",
                  lambda m: f"[Unreleased]: {m.group(1)}/compare/v{new}...HEAD\n[{new}]: {m.group(1)}/compare/v{old}...v{new}",
                  text, count=1, flags=re.M)
    notes = changelog_section(text, new)
    if a.dry_run:
        print(f"would release {old} -> {new}\n\n{notes}")
        return 0
    INIT.write_text(re.sub(r'__version__ = "[^"]+"', f'__version__ = "{new}"', INIT.read_text()))
    CHANGELOG.write_text(text)
    sh("git", "add", str(INIT), str(CHANGELOG))
    sh("git", "commit", "-m", f"Release v{new}")
    sh("git", "tag", "-a", f"v{new}", "-m", f"Second Look v{new}\n\n{notes}")
    print(f"released v{new} locally. Push with:\n  git push origin HEAD && git push origin v{new}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
