#!/bin/bash
# Install an unpacked release directory ($1) as /opt/z911/current and (re)start the service.
set -euo pipefail
rel=$1
id madxix >/dev/null 2>&1 || useradd --system --home-dir /var/lib/madxix --no-create-home \
  --shell /sbin/nologin madxix
install -d -o madxix -g madxix -m 750 /var/lib/madxix
install -d -m 755 /opt/z911/bin /var/cache/uv

cd "$rel"
UV_CACHE_DIR=/var/cache/uv UV_PYTHON_DOWNLOADS=never /usr/local/bin/uv sync --frozen \
  --no-default-groups --python /usr/bin/python3.12 --quiet
chmod -R a+rX "$rel"

healthy() {
  for _ in $(seq 1 30); do
    curl -fs -o /dev/null http://127.0.0.1/mad-xix/healthz && return 0
    sleep 1
  done
  return 1
}

prev=$(readlink /opt/z911/current 2>/dev/null || true)
install -m 755 deploy/start-madxix /opt/z911/bin/start-madxix
install -m 644 deploy/madxix.service /etc/systemd/system/madxix.service
ln -sfn "$rel" /opt/z911/current.tmp && mv -Tf /opt/z911/current.tmp /opt/z911/current
systemctl daemon-reload
systemctl enable madxix >/dev/null 2>&1
systemctl restart madxix

if ! healthy; then
  echo "madxix did not become healthy on release $(basename "$rel")" >&2
  journalctl -u madxix -n 40 --no-pager >&2
  if [ -n "$prev" ] && [ -d "$prev" ] && [ "$prev" != "$rel" ]; then
    echo "rolling back to $(basename "$prev")" >&2
    install -m 755 "$prev/deploy/start-madxix" /opt/z911/bin/start-madxix
    install -m 644 "$prev/deploy/madxix.service" /etc/systemd/system/madxix.service
    ln -sfn "$prev" /opt/z911/current.tmp && mv -Tf /opt/z911/current.tmp /opt/z911/current
    systemctl daemon-reload
    systemctl restart madxix
    if healthy; then echo "rolled back; $(basename "$prev") is healthy" >&2
    else echo "rollback release is not healthy either" >&2; fi
  fi
  rm -rf "$rel"
  exit 1
fi
echo "madxix healthy: release $(basename "$rel")"

# Only after a healthy deploy: keep the 3 newest releases (never the live one).
live=$(readlink /opt/z911/current)
ls -1d /opt/z911/releases/*/ | sed 's:/$::' | sort | head -n -3 | { grep -vxF "$live" || true; } | xargs -r rm -rf
