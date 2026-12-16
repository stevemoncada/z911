"""CDK entry point for z911empire.com.

Stacks:
  Z911SiteStack  - permanent: S3 landing page + the CloudFront distribution.
  Z911GameStack  - (added by the game-infra ticket) destroyable EC2 game server.

See CLAUDE.md "Game origin wiring" for how the game stack hooks into the distribution
without the site stack depending on it.
"""

import aws_cdk as cdk

from z911_infra.site_stack import SiteStack

ACCOUNT = "493931070652"
REGION = "us-east-1"

app = cdk.App()
env = cdk.Environment(account=ACCOUNT, region=REGION)

# Optional: hostname of the game server origin (e.g. the EC2 instance's public DNS).
# Passed as `-c game_origin=<host>`; `make deploy-site` fills it in automatically from the
# Z911GameStack `GameOriginDomain` output when that stack exists.
game_origin = app.node.try_get_context("game_origin") or None

SiteStack(app, "Z911SiteStack", env=env, game_origin_domain=game_origin)

app.synth()
