"""Git checkouts for review: a bare-ish mirror cache per repo + per-review
worktrees at an exact SHA. Tokens are never left in .git/config (the sandbox
gets the checkout, so anything there is readable by untrusted code)."""
from __future__ import annotations

import fcntl
import os
import shutil
import subprocess
from contextlib import contextmanager
from pathlib import Path


def auth_env(token: str | None) -> dict[str, str]:
    """Pass the installation token as an HTTP header through git's env-based
    config, so it never appears in argv, URLs, .git/config or error messages."""
    if not token:
        return {}
    import base64

    basic = base64.b64encode(f"x-access-token:{token}".encode()).decode()
    return {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "http.https://github.com/.extraheader",
            "GIT_CONFIG_VALUE_0": f"AUTHORIZATION: basic {basic}"}


def _git(*args: str, cwd: str | None = None, timeout: int = 600, env: dict | None = None) -> str:
    # Bytes in, decode ourselves: text=True would apply universal newlines and turn
    # a lone CR inside a source line into a line break, corrupting diffs.
    p = subprocess.run(["git", "-c", "core.quotePath=false", *args], cwd=cwd, capture_output=True, timeout=timeout,
                       env={**os.environ, "GIT_TERMINAL_PROMPT": "0", **(env or {})})
    if p.returncode != 0:
        err = p.stderr.decode("utf-8", "replace")
        raise RuntimeError(f"git {' '.join(a if 'x-access-token' not in a else '<url>' for a in args)}: {err[-800:]}")
    return p.stdout.decode("utf-8", "replace")


def git_diff(repo_dir: str, base: str, head: str, *paths: str, context: int = 3) -> str:
    """Unified diff with unquoted UTF-8 paths and a/ b/ prefixes regardless of user config."""
    return _git("-C", repo_dir, "diff", "--no-color", "--no-ext-diff", "--no-renames", f"-U{context}",
                "--src-prefix=a/", "--dst-prefix=b/", base, head, *(["--", *paths] if paths else []))


@contextmanager
def _lock(path: str):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path + ".lock", "w") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        yield


def mirror(cache_root: str, repo: str, url: str, shas: list[str], token: str | None = None) -> str:
    """Ensure a cached clone of `repo` that contains `shas`. Returns its path."""
    path = os.path.join(cache_root, "mirrors", repo.replace("/", "__"))
    with _lock(path):
        if not os.path.exists(os.path.join(path, "HEAD")) and not os.path.exists(os.path.join(path, ".git")):
            _git("init", "--bare", "-q", path)
        for sha in shas:
            if sha and subprocess.run(["git", "-C", path, "cat-file", "-e", f"{sha}^{{commit}}"],
                                      capture_output=True).returncode != 0:
                # Fetch by URL (not a stored remote) so the token never persists.
                _git("-C", path, "fetch", "-q", url, sha, env=auth_env(token))
    return path


def worktree(mirror_path: str, sha: str, dest: str) -> str:
    if os.path.exists(dest):
        shutil.rmtree(dest)
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    _git("clone", "-q", "--no-checkout", "--shared", mirror_path, dest)
    _git("-C", dest, "checkout", "-q", "--detach", sha)
    _git("-C", dest, "remote", "remove", "origin")
    return dest


def apply_reverse(repo_dir: str, diff_text: str) -> None:
    """Turn a head checkout into the base tree by reverse-applying the PR diff."""
    p = subprocess.run(["git", "-C", repo_dir, "apply", "-R", "--whitespace=nowarn", "-"],
                       input=diff_text, text=True, capture_output=True)
    if p.returncode != 0:
        raise RuntimeError(f"reverse apply failed: {p.stderr[-500:]}")


def copy_tree(src: str, dest: str) -> str:
    if os.path.exists(dest):
        shutil.rmtree(dest)
    subprocess.run(["cp", "-a", "--reflink=auto", src, dest], check=True)
    return dest


def changed_lines_between(repo_dir: str, old: str, new: str, path: str) -> set[int]:
    """Old-side line numbers of `path` modified between two commits."""
    from . import diff as diffmod

    out = git_diff(repo_dir, old, new, path, context=0)
    fds = diffmod.parse(out)
    return set().union(*(f.removed_old_lines for f in fds)) if fds else set()
