#!/bin/bash
# Fetch the current game code bundle (CDK asset; its S3 URL is in SSM /z911/deploy/game-code-url)
# and install it. Runs as root: once from EC2 user data at first boot, and again on every
# `make deploy-game` via SSM Run Command. Idempotent; never touches the DB.
# NOTE: this file IS the instance's user data, so editing it stops/starts the instance on the
# next `cdk deploy` (root volume, DB and Elastic IP survive).
set -euo pipefail
export AWS_REGION=us-east-1 AWS_DEFAULT_REGION=us-east-1
dnf install -y -q python3.12 unzip >/dev/null
if ! /usr/local/bin/uv --version >/dev/null 2>&1; then
  curl -LsSf https://astral.sh/uv/0.11.29/install.sh \
    | env UV_INSTALL_DIR=/usr/local/bin UV_NO_MODIFY_PATH=1 sh
fi
url=$(aws ssm get-parameter --name /z911/deploy/game-code-url --query Parameter.Value --output text)
rel=/opt/z911/releases/$(date -u +%Y%m%dT%H%M%SZ)
mkdir -p "$rel"
aws s3 cp --only-show-errors "$url" /tmp/game-code.zip
unzip -q -o /tmp/game-code.zip -d "$rel"
rm -f /tmp/game-code.zip
bash "$rel/deploy/install.sh" "$rel"
