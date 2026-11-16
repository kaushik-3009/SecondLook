#!/bin/sh
# Entrypoint for both process types.
#   web    -> uvicorn (webhooks + dashboard); runs migrations on boot
#   worker -> optional inner dockerd for the sandbox, then the job workers
set -eu

cmd="${1:-web}"
shift || true

case "$cmd" in
  web)
    exec secondlook web "$@"
    ;;
  worker)
    if [ "${SANDBOX_BACKEND:-docker}" = "docker" ] && ! docker info >/dev/null 2>&1; then
      echo "starting inner dockerd for the sandbox"
      mkdir -p /var/lib/docker
      (dockerd --host=unix:///var/run/docker.sock --data-root=/var/lib/docker >/var/log/dockerd.log 2>&1 &)
      i=0
      until docker info >/dev/null 2>&1; do
        i=$((i + 1))
        if [ "$i" -gt 60 ]; then echo "dockerd failed to start"; tail -50 /var/log/dockerd.log; exit 1; fi
        sleep 1
      done
      # Pre-pull sandbox images so the first review isn't slow.
      for img in python:3.12-slim golang:1.24 node:22-slim; do docker pull -q "$img" >/dev/null 2>&1 & done
      wait
    fi
    exec secondlook worker "$@"
    ;;
  migrate)
    exec secondlook migrate
    ;;
  *)
    exec "$cmd" "$@"
    ;;
esac
