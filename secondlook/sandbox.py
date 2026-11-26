"""Execution sandbox for verification tests.

Two phases, deliberately separated:

  prepare(): install the project's dependencies. Needs the network, so it runs
             in a container *with* network but *without* any credentials (the
             checkout has no token in .git/config, nothing secret is mounted).
  run():     execute a generated test against the code. Runs with
             `--network none`, all capabilities dropped, no-new-privileges,
             memory/CPU/PID limits and a wall-clock timeout, on a throw-away
             copy of the prepared checkout.

Backends: `docker` (production default), `unshare` (Linux user+net
namespaces, for hosts where Docker isn't available, e.g. inside a Fly
Machine; same no-network guarantee, weaker filesystem isolation), and `none`
(no isolation; local development only, refused unless explicitly chosen).
"""
from __future__ import annotations

import hashlib
import logging
import os
import shlex
import shutil
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger(__name__)

DEFAULT_IMAGES = {
    "python": "python:3.12-slim",
    "go": "golang:1.24",
    "javascript": "node:22-slim",
    "typescript": "node:22-slim",
    "java": "maven:3.9-eclipse-temurin-21",
}

# Setup commands run with network. They must be idempotent.
DEFAULT_SETUP = {
    "python": (
        "python -m venv /work/.slvenv && . /work/.slvenv/bin/activate && "
        "pip install -q --disable-pip-version-check -U pip pytest 2>&1 | tail -2; "
        "for f in requirements-dev.txt requirements_dev.txt requirements-test.txt requirements_test.txt "
        "test-requirements.txt dev-requirements.txt requirements/*test*.txt requirements/dev*.txt "
        "tests/requirements*.txt test/requirements*.txt; do "
        "  [ -f \"$f\" ] && pip install -q -r \"$f\" 2>&1 | tail -2; done; "
        # pip only *warns* about an unknown extra, so an `a || b || c` chain would stop at the
        # first name. Install the project, then every test-like extra that exists.
        "pip install -q -e . 2>&1 | tail -3; "
        "for e in test tests testing dev; do pip install -q -e \".[$e]\" 2>&1 | grep -v 'does not provide the extra' | tail -2; done; "
        # PEP 735 dependency groups (e.g. attrs: [dependency-groups] tests = [...]); pip >= 25.1.
        "for g in test tests testing dev; do pip install -q --group \"$g\" 2>/dev/null; done; "
        "python -c 'import pytest'"
    ),
    # Pre-modules repos get a go.mod (module path from SL_GO_MODULE). Compiling the
    # tests (`-run '^$'`) downloads test-only deps and warms the build cache.
    "go": "export GOFLAGS=-mod=mod GOMODCACHE=/work/.slgo/mod GOCACHE=/work/.slgo/cache GOTOOLCHAIN=auto "
          "GOPATH=/work/.slgo GOSUMDB=off; "
          "if [ ! -f go.mod ]; then go mod init \"${SL_GO_MODULE:-example.com/project}\" 2>&1 | tail -1; "
          "go mod edit -go=1.16; go mod tidy -e 2>&1 | tail -3; fi; "
          "go mod download 2>&1 | tail -3; go test -count=1 -run '^$' ./... 2>&1 | tail -5; "
          "go list -deps -test ./... >/dev/null",
    # Package manager from the lockfile; strict install first, then a tolerant one (lockfiles drift).
    # Dependencies' own install scripts never run; the project's own `build` script does, because
    # many packages test their build output (dist/, build/).
    "javascript": (
        "export npm_config_audit=false npm_config_fund=false npm_config_ignore_scripts=true; "
        "if [ -f pnpm-lock.yaml ]; then corepack enable >/dev/null 2>&1; "
        "  pnpm install --frozen-lockfile --ignore-scripts 2>&1 | tail -3 || pnpm install --ignore-scripts 2>&1 | tail -3; "
        "elif [ -f yarn.lock ]; then corepack enable >/dev/null 2>&1; "
        "  yarn install --frozen-lockfile --ignore-scripts 2>&1 | tail -3 || yarn install --ignore-scripts 2>&1 | tail -3; "
        "elif [ -f package-lock.json ] && npm ci 2>&1 | tail -3 && [ -d node_modules ]; then :; "
        "else npm install 2>&1 | tail -3; fi; "
        "if node -e \"process.exit(require('./package.json').scripts?.build ? 0 : 1)\" 2>/dev/null; then "
        "  npm_config_ignore_scripts=false timeout 300 npm run build 2>&1 | tail -5; fi; "
        "test -d node_modules"
    ),
    # Maven or Gradle: resolve dependencies and compile tests once, into caches inside the checkout.
    "java": (
        "if [ -f pom.xml ]; then mvn -q -B -Dmaven.repo.local=/work/.slm2 -DskipTests "
        "  dependency:go-offline test-compile 2>&1 | tail -10; "
        # Surefire resolves its test-framework provider (e.g. surefire-junit-platform) only when tests
        # actually run, so run the project's tests once now, while there is network (results ignored,
        # time-capped), or offline test runs can't start.
        "  timeout 600 mvn -q -B -Dmaven.repo.local=/work/.slm2 test -Dmaven.test.failure.ignore=true "
        "    -DfailIfNoTests=false 2>&1 | tail -5; "
        # JaCoCo agent + CLI, so test runs can report which lines executed (secondlook/coverage.py).
        "  for a in org.jacoco:org.jacoco.agent:0.8.12:jar:runtime org.jacoco:org.jacoco.cli:0.8.12:jar:nodeps; do "
        "    mvn -q -B -Dmaven.repo.local=/work/.slm2 dependency:get -Dartifact=$a -Dtransitive=false >/dev/null 2>&1 || true; done; "
        "elif [ -f gradlew ]; then chmod +x gradlew; GRADLE_USER_HOME=/work/.slgradle ./gradlew --no-daemon -q testClasses 2>&1 | tail -10; "
        "elif [ -f build.gradle ] || [ -f build.gradle.kts ]; then GRADLE_USER_HOME=/work/.slgradle gradle --no-daemon -q testClasses 2>&1 | tail -10; fi; "
        "test -d /work/.slm2 || test -d /work/.slgradle"
    ),
}
DEFAULT_SETUP["typescript"] = DEFAULT_SETUP["javascript"]

ENV_PREFIX = {
    "python": "if [ -f /work/.slvenv/bin/activate ]; then . /work/.slvenv/bin/activate; fi; export PYTHONDONTWRITEBYTECODE=1;",
    # -vet=off: `go test` runs a vet subset whose checks tighten every release, so
    # years-old code fails to "build" for reasons unrelated to the behaviour under test.
    "go": "export GOFLAGS='-mod=mod -vet=off' GOMODCACHE=/work/.slgo/mod GOCACHE=/work/.slgo/cache GOTOOLCHAIN=auto "
          "GOPATH=/work/.slgo GOPROXY=file:///work/.slgo/mod/cache/download GOSUMDB=off;",  # offline: serve from setup's cache
    "javascript": "export CI=1 NODE_OPTIONS=--max-old-space-size=1536;",
    "typescript": "export CI=1 NODE_OPTIONS=--max-old-space-size=1536;",
    # Offline: Maven resolves only from the setup cache; Gradle runs --offline.
    "java": "export MAVEN_OPTS='-Dmaven.repo.local=/work/.slm2' GRADLE_USER_HOME=/work/.slgradle "
            "MAVEN_ARGS='-o -B -q' GRADLE_OPTS='-Dorg.gradle.offline=true';",
}


# Directories/files produced by setup that make a checkout "prepared". For Go,
# go.mod/go.sum are included because setup may create or extend them.
ENV_DIRS = {"python": [".slvenv"], "go": [".slgo", "go.mod", "go.sum"], "javascript": ["node_modules"],
            "typescript": ["node_modules"], "java": [".slm2", ".slgradle"]}
MANIFESTS = {
    "python": ["pyproject.toml", "setup.py", "setup.cfg", "requirements.txt", "requirements-dev.txt",
               "requirements_dev.txt", "requirements-test.txt", "requirements/test.txt", "requirements/tests.txt",
               "test-requirements.txt"],
    "go": ["go.mod", "go.sum"],
    "javascript": ["package.json", "package-lock.json", "yarn.lock", "pnpm-lock.yaml"],
}
MANIFESTS["typescript"] = MANIFESTS["javascript"]
MANIFESTS["java"] = ["pom.xml", "build.gradle", "build.gradle.kts", "settings.gradle", "settings.gradle.kts",
                     "gradle/wrapper/gradle-wrapper.properties", "gradle/libs.versions.toml"]


ENV_CACHE_VERSION = 2


def env_key(repo_dir: str, language: str, image: str, script: str) -> str:
    # Bump ENV_CACHE_VERSION when readiness checks change: older entries may hold
    # environments that only *looked* prepared.
    h = hashlib.sha256(f"{ENV_CACHE_VERSION}|{language}|{image}|{script}".encode())
    for m in MANIFESTS.get(language, []):
        p = Path(repo_dir) / m
        if p.exists():
            h.update(m.encode() + b"\0" + p.read_bytes())
    return h.hexdigest()[:20]


@dataclass
class RunResult:
    exit_code: int
    output: str
    duration: float
    timed_out: bool = False
    error: str | None = None  # sandbox-level failure (not the test's)
    coverage: dict | None = None  # executed lines of the file under test (see coverage.py)

    def to_dict(self) -> dict:
        return {"exit_code": self.exit_code, "output": self.output[-6000:], "duration": round(self.duration, 2),
                "timed_out": self.timed_out, "error": self.error}


class SandboxUnavailable(Exception):
    pass


class Sandbox:
    def __init__(self, backend: str = "docker", *, timeout: int = 180, memory: str = "2g", cpus: str = "2"):
        self.backend, self.timeout, self.memory, self.cpus = backend, timeout, memory, cpus

    def available(self) -> bool:
        if self.backend == "docker":
            return shutil.which("docker") is not None and subprocess.run(
                ["docker", "info"], capture_output=True, timeout=20).returncode == 0
        if self.backend == "unshare":
            return subprocess.run(["unshare", "-rn", "true"], capture_output=True).returncode == 0
        return self.backend == "none"

    # ------------------------------------------------------------------
    def _docker(self, workdir: str, image: str, script: str, *, network: bool, timeout: int,
                run_network: str | None = None, env: dict | None = None) -> RunResult:
        name = f"sl-{hashlib.sha1(f'{workdir}{time.time()}'.encode()).hexdigest()[:12]}"
        extra: list[str] = []
        for k, v in (env or {}).items():
            extra += ["-e", f"{k}={v}"]
        if network:
            # Setup phase only. Behind a corporate/egress proxy, forward it and its CA.
            if os.environ.get("SANDBOX_FORWARD_PROXY") == "1":
                for k in ("HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY", "https_proxy", "http_proxy", "no_proxy"):
                    if os.environ.get(k):
                        extra += ["-e", f"{k}={os.environ[k]}"]
            ca = os.environ.get("SANDBOX_CA_BUNDLE")
            if ca and os.path.exists(ca):
                tgt = "/etc/ssl/sl-ca.crt"
                extra += ["-v", f"{ca}:{tgt}:ro"]
                for k in ("SSL_CERT_FILE", "PIP_CERT", "REQUESTS_CA_BUNDLE", "NODE_EXTRA_CA_CERTS", "npm_config_cafile",
                          "GIT_SSL_CAINFO", "CURL_CA_BUNDLE"):
                    extra += ["-e", f"{k}={tgt}"]
        cmd = [
            "docker", "run", "--rm", "--name", name,
            "--network", (os.environ.get("SANDBOX_SETUP_NETWORK", "bridge") if network else (run_network or "none")),
            *extra,
            "--memory", self.memory, "--cpus", self.cpus, "--pids-limit", "512",
            "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
            "--tmpfs", "/tmp:rw,exec,size=512m",
            "-e", "HOME=/tmp", "-e", "npm_config_cache=/tmp/.npm", "-e", "PIP_CACHE_DIR=/tmp/.pip",
            "-v", f"{workdir}:/work", "-w", "/work",
            "--user", f"{os.getuid()}:{os.getgid()}",
            image, "sh", "-c", script,
        ]
        t0 = time.monotonic()
        try:
            p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, errors="replace")
            out = p.stdout + p.stderr
            # Docker-level failures must never look like a failing test (that would
            # "confirm" bugs): exit 125 = docker run error, 126/127 = can't exec, and the
            # CLI exits 1 when the daemon is unreachable.
            daemon_down = "Cannot connect to the Docker daemon" in out or "error during connect" in out
            err = "docker failure" if p.returncode in (125, 126, 127) or daemon_down else None
            return RunResult(p.returncode, out, time.monotonic() - t0, error=err)
        except subprocess.TimeoutExpired as e:
            subprocess.run(["docker", "rm", "-f", name], capture_output=True)
            out = (e.stdout or b"").decode(errors="replace") if isinstance(e.stdout, bytes) else (e.stdout or "")
            return RunResult(124, out + "\n[timed out]", time.monotonic() - t0, timed_out=True)

    def _local(self, workdir: str, script: str, *, network: bool, timeout: int) -> RunResult:
        # Map /work -> workdir for scripts written against the container layout.
        script = script.replace("/work", workdir)
        argv = ["sh", "-c", script]
        if self.backend == "unshare" and not network:
            argv = ["unshare", "-rn", "--", *argv]
        env = {k: v for k, v in os.environ.items() if k in ("PATH", "LANG", "TERM")}
        env.update({"HOME": tempfile.mkdtemp(prefix="sl-home-"), "CI": "1"})
        t0 = time.monotonic()
        try:
            p = subprocess.run(argv, cwd=workdir, capture_output=True, text=True, timeout=timeout, env=env,
                               errors="replace", preexec_fn=_limits)
            return RunResult(p.returncode, p.stdout + p.stderr, time.monotonic() - t0)
        except subprocess.TimeoutExpired as e:
            out = e.stdout.decode(errors="replace") if isinstance(e.stdout, bytes) else (e.stdout or "")
            return RunResult(124, out + "\n[timed out]", time.monotonic() - t0, timed_out=True)

    def _exec(self, workdir: str, image: str, script: str, *, network: bool, timeout: int,
              run_network: str | None = None, env: dict | None = None) -> RunResult:
        if self.backend == "docker":
            return self._docker(workdir, image, script, network=network, timeout=timeout,
                                run_network=run_network, env=env)
        if self.backend in ("unshare", "none"):
            return self._local(workdir, script, network=network, timeout=timeout)
        raise SandboxUnavailable(self.backend)

    # ------------------------------------------------------------------
    def prepare(self, repo_dir: str, language: str, *, image: str | None = None, setup: str | None = None,
                env_cache: str | None = None, env: dict[str, str] | None = None) -> RunResult:
        """Install dependencies into the checkout. With `env_cache`, the
        installed environment directories are cached keyed by a hash of the
        dependency manifests, so the next checkout of the same repo with the
        same manifests is prepared by a (reflink) copy instead of an install.
        `env` is exported for the setup script (e.g. SL_GO_MODULE)."""
        marker = Path(repo_dir) / ".slprepared"
        if marker.exists():
            return RunResult(0, "cached", 0.0)
        script = setup or DEFAULT_SETUP.get(language)
        if not script:
            return RunResult(0, "no setup", 0.0)
        if env:
            script = "".join(f"export {k}={shlex.quote(v)}; " for k, v in sorted(env.items())) + script
        image = image or DEFAULT_IMAGES.get(language, "ubuntu:24.04")
        dirs = ENV_DIRS.get(language, [])
        key = env_key(repo_dir, language, image, script)
        cached = Path(env_cache) / key if env_cache else None
        if cached and (cached / ".complete").exists():
            t0 = time.monotonic()
            for d in dirs:
                if (cached / d).exists():
                    subprocess.run(["cp", "-a", "--reflink=auto", str(cached / d), str(Path(repo_dir) / d)], check=False)
            if language == "python":
                # Editable installs record the source path; it's /work in the container
                # (identical for every checkout), so the copied venv is valid.
                pass
            marker.write_text(f"from-cache {key}")
            return RunResult(0, f"env cache hit {key}", time.monotonic() - t0)
        res = self._exec(repo_dir, image, script, network=True,
                         timeout=int(os.environ.get("SANDBOX_SETUP_TIMEOUT", "0")) or max(self.timeout, 900))
        if res.exit_code == 0:
            marker.write_text(str(time.time()))
            if cached and os.environ.get("SECONDLOOK_ENV_CACHE_READONLY") != "1":
                # Unique per call: several worker *threads* share a pid.
                tmp = cached.with_name(f"{cached.name}.tmp{os.getpid()}-{threading.get_ident()}-{time.monotonic_ns()}")
                shutil.rmtree(tmp, ignore_errors=True)
                tmp.mkdir(parents=True, exist_ok=True)
                for d in dirs:
                    if (Path(repo_dir) / d).exists():
                        subprocess.run(["cp", "-a", "--reflink=auto", str(Path(repo_dir) / d), str(tmp / d)], check=False)
                try:
                    (tmp / ".complete").write_text(res.output[-2000:])
                    tmp.rename(cached)
                except OSError:
                    shutil.rmtree(tmp, ignore_errors=True)  # lost a race; someone else cached it
        return res

    def run(
        self,
        repo_dir: str,
        language: str,
        command: str,
        files: dict[str, str],
        *,
        image: str | None = None,
        timeout: int | None = None,
        services: list | None = None,
        env: dict | None = None,
    ) -> RunResult:
        """Copy the prepared checkout, drop in `files`, run `command` offline. With
        `services` (docker backend), the test shares a private *internal* network with
        those containers (reachable by name, no route to the internet)."""
        tmp = tempfile.mkdtemp(prefix="sl-run-")
        work = os.path.join(tmp, "w")
        try:
            subprocess.run(["cp", "-a", "--reflink=auto", repo_dir, work], check=True, capture_output=True)
            for rel, content in files.items():
                dest = Path(work) / rel
                if not dest.resolve().is_relative_to(Path(work).resolve()):
                    return RunResult(-1, "", 0, error=f"refusing path outside repo: {rel}")
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_text(content)
            script = f"{ENV_PREFIX.get(language, '')} {command}"
            img = image or DEFAULT_IMAGES.get(language, "ubuntu:24.04")
            if services and self.backend == "docker":
                return self._run_with_services(work, img, script, timeout or self.timeout, services, env or {})
            if env:
                script = "".join(f"export {k}={shlex.quote(str(v))}; " for k, v in env.items()) + script
            return self._exec(work, img, script, network=False, timeout=timeout or self.timeout)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def _run_with_services(self, work: str, image: str, script: str, timeout: int, services: list, env: dict) -> RunResult:
        tag = hashlib.sha1(f"{work}{time.time()}".encode()).hexdigest()[:10]
        net, started = f"sl-net-{tag}", []
        t0 = time.monotonic()
        try:
            p = subprocess.run(["docker", "network", "create", "--internal", net], capture_output=True, text=True)
            if p.returncode != 0:
                return RunResult(-1, p.stderr, 0, error="could not create service network")
            for svc in services:
                cname = f"sl-svc-{tag}-{svc.name}"
                cmd = ["docker", "run", "-d", "--rm", "--name", cname, "--network", net, "--network-alias", svc.name,
                       "--memory", "1g", "--pids-limit", "512", "--security-opt", "no-new-privileges"]
                for k, v in (svc.env or {}).items():
                    cmd += ["-e", f"{k}={v}"]
                cmd += [svc.image, *(shlex.split(svc.command) if svc.command else [])]
                p = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
                if p.returncode != 0:
                    return RunResult(-1, p.stderr[-1500:], time.monotonic() - t0, error=f"service {svc.name} failed to start")
                started.append(cname)
            for svc, cname in zip(services, started):
                deadline = time.monotonic() + svc.wait_timeout
                while svc.ready:
                    if subprocess.run(["docker", "exec", cname, "sh", "-c", svc.ready], capture_output=True).returncode == 0:
                        break
                    if time.monotonic() > deadline:
                        return RunResult(-1, f"{svc.name} not ready after {svc.wait_timeout}s", time.monotonic() - t0,
                                         error=f"service {svc.name} not ready")
                    time.sleep(1)
            res = self._docker(work, image, script, network=False, timeout=timeout, run_network=net, env=env)
            res.duration = time.monotonic() - t0
            return res
        finally:
            for cname in started:
                subprocess.run(["docker", "rm", "-f", cname], capture_output=True)
            subprocess.run(["docker", "network", "rm", net], capture_output=True)


def _limits() -> None:  # pragma: no cover - runs in child
    import resource

    resource.setrlimit(resource.RLIMIT_AS, (4 << 30, 4 << 30))
    resource.setrlimit(resource.RLIMIT_NPROC, (1024, 1024))
    os.setsid()


def quote(s: str) -> str:
    return shlex.quote(s)
