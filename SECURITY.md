# Security

Second Look executes code from pull requests, so its security model matters. See also
`docs/ARCHITECTURE.md` → *Security notes*.

## Threat model in one paragraph

Untrusted input is everything in a PR: code, tests, file names, symlinks, `package.json` scripts, commit
messages. It is executed only inside the sandbox: Docker with `--network none`, all capabilities dropped,
`no-new-privileges`, memory/CPU/PID limits, a wall-clock timeout, on a throw-away copy of the checkout. The
dependency-install step is the only one with network, and it never sees credentials: installation tokens are
passed to git as an environment-configured HTTP header and are never written to the checkout. Host-side
reads of PR files refuse symlinks and paths outside the checkout, so a PR can't get host files (environment,
private key) pasted into model prompts or comments.

## Reporting a vulnerability

Please don't open a public issue. Use GitHub's private vulnerability reporting: the repository's **Security**
tab → **Report a vulnerability**. Include the review id (dashboard `/reviews/<id>`) or a minimal PR that reproduces it.

## Operational guidance

- Keep `GITHUB_PRIVATE_KEY`, `GITHUB_WEBHOOK_SECRET`, `ANTHROPIC_API_KEY` / `OPENROUTER_API_KEY` and
  `DATABASE_URL` in the platform's secret store (Fly secrets), never in files or images.
- Set `DASHBOARD_TOKEN`; the dashboard shows repository names and finding text.
- `SANDBOX_BACKEND=unshare` and `SANDBOX_SETUP_NETWORK=host` weaken isolation and are for development only.
- Rotate any key that was ever pasted into a chat, an issue or a log.
