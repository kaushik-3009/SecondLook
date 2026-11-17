# Second Look: one image, two process types (web, worker).
# The worker runs verification tests in Docker containers (--network none), so the
# image ships dockerd; on Fly.io each Machine is a Firecracker VM, so running an
# inner Docker daemon is supported. Set SANDBOX_BACKEND=unshare to skip dockerd.
FROM python:3.12-slim-bookworm

ARG GIT_SHA=""
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_DISABLE_PIP_VERSION_CHECK=1 GIT_SHA=${GIT_SHA}
LABEL org.opencontainers.image.source="https://github.com/kaushik-3009/SecondLook" \
      org.opencontainers.image.title="Second Look" \
      org.opencontainers.image.description="PR reviewer that confirms bugs by running tests before commenting"

RUN apt-get update \
 && apt-get install -y --no-install-recommends git ca-certificates curl tini util-linux iptables \
      docker.io \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY pyproject.toml README.md ./
COPY secondlook ./secondlook
COPY bench/__init__.py bench/common.py bench/score.py ./bench/
COPY bench/results ./bench/results
RUN pip install --no-cache-dir .

COPY deploy/entrypoint.sh /usr/local/bin/entrypoint.sh
RUN chmod +x /usr/local/bin/entrypoint.sh

EXPOSE 8080
ENTRYPOINT ["/usr/bin/tini", "--", "/usr/local/bin/entrypoint.sh"]
CMD ["web"]
