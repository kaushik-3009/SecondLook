"""The website and README results are generated from scored benchmark data; make sure
generation works on the committed results and leaves nothing unfilled."""
import importlib.util
import json
import re
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _load(tmp_path):
    for d in ("web",):
        shutil.copytree(ROOT / d, tmp_path / d)
    (tmp_path / "bench" / "results").mkdir(parents=True)
    for f in ("summary.json", "oracle.json"):
        shutil.copy(ROOT / "bench" / "results" / f, tmp_path / "bench" / "results" / f)
    shutil.copy(ROOT / "README.md", tmp_path / "README.md")
    shutil.copytree(ROOT / "bench" / "runs", tmp_path / "bench" / "runs")
    spec = importlib.util.spec_from_file_location("build_site", ROOT / "scripts" / "build_site.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    mod.ROOT, mod.WEB = tmp_path, tmp_path / "web"
    return mod


def test_site_builds_from_committed_results(tmp_path):
    mod = _load(tmp_path)
    assert mod.main() == 0
    page = (tmp_path / "web" / "benchmarks.html").read_text()
    assert "{{" not in page and "}}" not in page
    summary = json.loads((tmp_path / "bench/results/summary.json").read_text())
    prec = summary["runs"][mod.CURRENT_RUN]["precision_auto"]
    assert f"{prec * 100:.0f}%" in page

    readme = (tmp_path / "README.md").read_text()
    block = re.search(r"<!-- bench:start -->(.*?)<!-- bench:end -->", readme, re.S).group(1)
    assert "| Reviewer |" in block and "Simple baseline" in block and f"Second Look {mod.CURRENT_VERSION}" in block

    index = (tmp_path / "web" / "index.html").read_text()
    shown = re.search(r'data-metric="precision">([^<]*)<', index).group(1)
    assert shown == f"{prec * 100:.0f}%"
    width = float(re.search(r'data-wmetric="precision_w" style="width:([0-9.]+)%', index).group(1))
    assert abs(width - prec * 100) < 0.11


def test_every_page_links_resolve(tmp_path):
    web = ROOT / "web"
    pages = {p.stem for p in web.glob("*.html") if not p.name.startswith("_")}
    for p in web.glob("*.html"):
        html = p.read_text()
        for href in re.findall(r'href="(/[^"#]*)', html):
            target = href.strip("/").split("?")[0]
            if not target:
                continue
            assert target in pages or (web / target).exists(), f"{p.name} links to missing {href}"
        for anchor in re.findall(r'href="/docs#([a-z-]+)"', html):
            assert f'id="{anchor}"' in (web / "docs.html").read_text(), f"{p.name}: /docs#{anchor} has no target"
