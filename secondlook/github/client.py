"""Thin GitHub REST/GraphQL client scoped to one installation.

Every request first takes tokens from the installation's bucket. Mutating
requests cost more (GitHub's secondary limits target content creation). We
read `x-ratelimit-*` / `retry-after` on every response and block the bucket
when GitHub tells us to back off, retrying transient failures with jitter.
"""
from __future__ import annotations

import logging
import random
import time
from typing import Any, Iterator

import httpx

from ..config import get_settings
from .auth import tokens
from .ratelimit import Bucket, PostgresTokenBucket

log = logging.getLogger(__name__)

_default_bucket: Bucket | None = None


def default_bucket() -> Bucket:
    global _default_bucket
    if _default_bucket is None:
        s = get_settings()
        _default_bucket = PostgresTokenBucket(s.gh_bucket_capacity, s.gh_bucket_refill_per_sec)
    return _default_bucket


from .errors import GitHubError  # noqa: E402,F401  (re-exported)


class GitHub:
    def __init__(
        self,
        installation_id: int,
        *,
        token: str | None = None,
        bucket: Bucket | None = None,
        http: httpx.Client | None = None,
        max_retries: int = 4,
        sleep=time.sleep,
    ):
        self.installation_id = installation_id
        self._static_token = token
        self.bucket = bucket or default_bucket()
        self.http = http or httpx.Client(base_url=get_settings().github_api, timeout=60)
        self.max_retries = max_retries
        self.sleep = sleep
        self.requests_made = 0

    # ---- plumbing -------------------------------------------------------
    def token(self) -> str:
        return self._static_token or tokens.get(self.installation_id)

    def request(self, method: str, path: str, *, accept: str = "application/vnd.github+json", **kw) -> httpx.Response:
        cost = 1.0 if method in ("GET", "HEAD") else 5.0
        for attempt in range(self.max_retries + 1):
            self.bucket.acquire(self.installation_id, cost)
            headers = {
                "Authorization": f"Bearer {self.token()}",
                "Accept": accept,
                "X-GitHub-Api-Version": "2022-11-28",
                "User-Agent": "second-look-app",
            }
            try:
                r = self.http.request(method, path, headers=headers, **kw)
            except httpx.TransportError as e:
                if attempt == self.max_retries:
                    raise
                self.sleep(min(30, 2**attempt + random.random()))
                log.warning("github transport error %s, retrying", e)
                continue
            self.requests_made += 1
            self._observe_limits(r)
            if r.status_code == 401 and not self._static_token and attempt == 0:
                tokens.invalidate(self.installation_id)
                continue
            if r.status_code in (403, 429) and self._is_rate_limited(r):
                wait = self._wait_seconds(r)
                self.bucket.block_until(self.installation_id, time.time() + wait)
                if attempt == self.max_retries:
                    raise GitHubError(r.status_code, "rate limited", retry_after=wait)
                log.warning("rate limited by GitHub; waiting %.0fs", wait)
                self.sleep(min(wait, 120))
                continue
            if r.status_code >= 500 and attempt < self.max_retries:
                self.sleep(min(30, 2**attempt + random.random()))
                continue
            if r.status_code >= 400:
                raise GitHubError(r.status_code, r.text[:500])
            return r
        raise GitHubError(599, "exhausted retries")

    @staticmethod
    def _is_rate_limited(r: httpx.Response) -> bool:
        if r.status_code == 429 or "retry-after" in r.headers:
            return True
        if r.headers.get("x-ratelimit-remaining") == "0":
            return True
        return "rate limit" in r.text.lower()

    @staticmethod
    def _wait_seconds(r: httpx.Response) -> float:
        if "retry-after" in r.headers:
            return float(r.headers["retry-after"])
        reset = r.headers.get("x-ratelimit-reset")
        if reset:
            return max(1.0, float(reset) - time.time() + 1)
        return 60.0  # secondary limit with no hint: GitHub recommends >= 1 minute

    def _observe_limits(self, r: httpx.Response) -> None:
        rem, reset = r.headers.get("x-ratelimit-remaining"), r.headers.get("x-ratelimit-reset")
        if rem is not None and reset is not None and int(rem) < 50:
            # Close to the hard limit: stop spending until the window resets.
            self.bucket.block_until(self.installation_id, float(reset))

    def get(self, path: str, **kw) -> Any:
        return self.request("GET", path, **kw).json()

    def paginate(self, path: str, params: dict | None = None) -> Iterator[Any]:
        params = dict(params or {}, per_page=100)
        page = 1
        while True:
            items = self.request("GET", path, params={**params, "page": page}).json()
            yield from items
            if len(items) < 100:
                return
            page += 1

    # ---- endpoints ------------------------------------------------------
    def pull(self, repo: str, number: int) -> dict:
        return self.get(f"/repos/{repo}/pulls/{number}")

    def pull_diff(self, repo: str, number: int) -> str:
        return self.request("GET", f"/repos/{repo}/pulls/{number}", accept="application/vnd.github.diff").text

    def file_content(self, repo: str, path: str, ref: str) -> str | None:
        try:
            r = self.request("GET", f"/repos/{repo}/contents/{path}", params={"ref": ref}, accept="application/vnd.github.raw")
            return r.text
        except GitHubError as e:
            if e.status == 404:
                return None
            raise

    def review_comments(self, repo: str, number: int) -> list[dict]:
        return list(self.paginate(f"/repos/{repo}/pulls/{number}/comments"))

    def create_review(self, repo: str, number: int, *, commit_id: str, body: str, comments: list[dict], event: str = "COMMENT") -> dict:
        return self.request(
            "POST",
            f"/repos/{repo}/pulls/{number}/reviews",
            json={"commit_id": commit_id, "body": body, "event": event, "comments": comments},
        ).json()

    def update_review_comment(self, repo: str, comment_id: int, body: str) -> dict:
        return self.request("PATCH", f"/repos/{repo}/pulls/comments/{comment_id}", json={"body": body}).json()

    def delete_review_comment(self, repo: str, comment_id: int) -> None:
        self.request("DELETE", f"/repos/{repo}/pulls/comments/{comment_id}")

    def comment_reactions(self, repo: str, comment_id: int) -> list[dict]:
        return list(self.paginate(f"/repos/{repo}/pulls/comments/{comment_id}/reactions"))

    def compare_files(self, repo: str, base: str, head: str) -> list[dict]:
        return self.get(f"/repos/{repo}/compare/{base}...{head}").get("files", [])

    def create_check_run(self, repo: str, head_sha: str, name: str = "Second Look", **fields) -> dict:
        return self.request("POST", f"/repos/{repo}/check-runs", json={"name": name, "head_sha": head_sha, **fields}).json()

    def update_check_run(self, repo: str, check_run_id: int, **fields) -> dict:
        return self.request("PATCH", f"/repos/{repo}/check-runs/{check_run_id}", json=fields).json()

    def graphql(self, query: str, variables: dict) -> dict:
        r = self.request("POST", "/graphql", json={"query": query, "variables": variables}).json()
        if r.get("errors"):
            raise GitHubError(400, str(r["errors"])[:500])
        return r["data"]

    def review_threads(self, repo: str, number: int) -> list[dict]:
        """Map review threads -> (thread id, isResolved, first comment databaseId)."""
        owner, name = repo.split("/")
        q = """
        query($owner:String!, $name:String!, $number:Int!, $after:String) {
          repository(owner:$owner, name:$name) { pullRequest(number:$number) {
            reviewThreads(first:100, after:$after) {
              pageInfo { hasNextPage endCursor }
              nodes { id isResolved isOutdated comments(first:1) { nodes { databaseId } } }
            } } } }"""
        out, after = [], None
        while True:
            d = self.graphql(q, {"owner": owner, "name": name, "number": number, "after": after})
            rt = d["repository"]["pullRequest"]["reviewThreads"]
            for n in rt["nodes"]:
                first = n["comments"]["nodes"][0]["databaseId"] if n["comments"]["nodes"] else None
                out.append({"thread_id": n["id"], "resolved": n["isResolved"], "outdated": n["isOutdated"], "comment_id": first})
            if not rt["pageInfo"]["hasNextPage"]:
                return out
            after = rt["pageInfo"]["endCursor"]

    def reply_to_review_comment(self, repo: str, pr: int, comment_id: int, body: str) -> dict:
        return self.request("POST", f"/repos/{repo}/pulls/{pr}/comments/{comment_id}/replies", json={"body": body}).json()

    def file_exists(self, repo: str, path: str, ref: str) -> bool:
        try:
            self.request("GET", f"/repos/{repo}/contents/{path}", params={"ref": ref})
            return True
        except GitHubError as e:
            if e.status == 404:
                return False
            raise

    def create_file(self, repo: str, path: str, *, branch: str, content: str, message: str) -> dict:
        import base64

        return self.request("PUT", f"/repos/{repo}/contents/{path}", json={
            "message": message, "branch": branch,
            "content": base64.b64encode(content.encode()).decode(),
        }).json()

    def resolve_thread(self, thread_id: str) -> None:
        self.graphql(
            "mutation($id:ID!){ resolveReviewThread(input:{threadId:$id}) { thread { id isResolved } } }",
            {"id": thread_id},
        )

    def clone_url(self, repo: str) -> str:
        return f"https://github.com/{repo}.git"

    def git_token(self) -> str:
        """Used by checkout.auth_env (header-based auth for git fetch)."""
        return self.token()
