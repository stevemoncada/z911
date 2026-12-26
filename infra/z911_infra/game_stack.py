"""Z911GameStack: the MAD XIX game server on one EC2 instance, behind the site's CloudFront.

Destroyable on its own (see CLAUDE.md "Z911GameStack"): the site stack only learns this stack's
`GameOriginDomain` output as a plain string at deploy time.

- EC2 t4g.micro, Amazon Linux 2023 arm64 (AMI pinned in cdk.context.json, so a new AMI release
  never replaces the instance and its DB), Elastic IP, in a stack-owned VPC with one public
  subnet (the account has no default VPC).
- Security group: inbound :80 only from CloudFront's origin-facing managed prefix list.
- No SSH: SSM Session Manager / Run Command via AmazonSSMManagedInstanceCore.
- Code: a CDK asset zip (mad_xix + uv.lock + infra/game/*). Its S3 URL is published in the SSM
  parameter /z911/deploy/game-code-url; `infra/game/bootstrap.sh` (the user data, and what
  `make deploy-game` re-runs via SSM) downloads and installs it, so code changes never touch the
  instance itself.
- Secrets: SSM SecureStrings under /z911/game/ (written by `make game-secrets`, not by CDK), read
  by the instance role when the systemd unit starts.
"""

from __future__ import annotations

import shutil
import subprocess
from datetime import UTC, datetime
from pathlib import Path

import aws_cdk as cdk
from aws_cdk import aws_ec2 as ec2
from aws_cdk import aws_iam as iam
from aws_cdk import aws_s3_assets as s3_assets
from aws_cdk import aws_ssm as ssm
from constructs import Construct

ROOT = Path(__file__).resolve().parents[2]
GAME_DEPLOY_DIR = ROOT / "infra" / "game"
BUNDLE_DIR = ROOT / "infra" / "build" / "game-bundle"

# com.amazonaws.global.cloudfront.origin-facing in us-east-1.
CLOUDFRONT_PREFIX_LIST_ID = "pl-3b927c52"
CODE_URL_PARAM = "/z911/deploy/game-code-url"
SECRETS_PATH = "/z911/game/"


def build_label() -> str:
    """`<git short sha>[-dirty] <UTC now>`: shown (faintly) in the app and in /mad-xix/healthz."""

    def git(*args: str) -> str:
        return subprocess.run(
            ["git", *args], cwd=ROOT, capture_output=True, text=True, check=True
        ).stdout.strip()

    try:
        dirty = "-dirty" if git("status", "--porcelain") else ""
        sha = git("rev-parse", "--short", "HEAD") + dirty
    except (OSError, subprocess.CalledProcessError):
        sha = "unknown"
    return f"{sha} {datetime.now(UTC):%Y-%m-%d %H:%MZ}"


def stage_bundle() -> Path:
    """Copy exactly what the instance needs into BUNDLE_DIR (the CDK asset source)."""
    css = ROOT / "mad_xix" / "web" / "static" / "game.css"
    if not css.is_file():
        raise SystemExit("mad_xix/web/static/game.css is missing: run `make game-css` first")
    if BUNDLE_DIR.exists():
        shutil.rmtree(BUNDLE_DIR)
    BUNDLE_DIR.mkdir(parents=True)
    ignore = shutil.ignore_patterns("__pycache__", "*.pyc")
    shutil.copytree(ROOT / "mad_xix", BUNDLE_DIR / "mad_xix", ignore=ignore)
    shutil.copytree(GAME_DEPLOY_DIR, BUNDLE_DIR / "deploy", ignore=ignore)
    (BUNDLE_DIR / "mad_xix" / "BUILD").write_text(build_label() + "\n", encoding="utf-8")
    for name in ("pyproject.toml", "uv.lock", ".python-version"):
        shutil.copy2(ROOT / name, BUNDLE_DIR / name)
    return BUNDLE_DIR


class GameStack(cdk.Stack):
    def __init__(self, scope: Construct, construct_id: str, **kwargs: object) -> None:
        super().__init__(scope, construct_id, **kwargs)  # type: ignore[arg-type]

        # The account has no default VPC, so the stack owns a minimal one: one public subnet,
        # internet gateway, no NAT (free; destroyed with the stack).
        vpc = ec2.Vpc(
            self,
            "GameVpc",
            ip_addresses=ec2.IpAddresses.cidr("10.91.0.0/24"),
            availability_zones=["us-east-1a"],
            nat_gateways=0,
            subnet_configuration=[
                ec2.SubnetConfiguration(
                    name="public", subnet_type=ec2.SubnetType.PUBLIC, cidr_mask=26
                )
            ],
            restrict_default_security_group=False,
        )

        sg = ec2.SecurityGroup(
            self,
            "GameSg",
            vpc=vpc,
            description="MAD XIX game server: HTTP from CloudFront only",
            allow_all_outbound=True,
        )
        sg.add_ingress_rule(
            ec2.Peer.prefix_list(CLOUDFRONT_PREFIX_LIST_ID),
            ec2.Port.tcp(80),
            "CloudFront origin-facing",
        )

        code = s3_assets.Asset(self, "GameCode", path=str(stage_bundle()))
        code_param = ssm.StringParameter(
            self,
            "GameCodeUrl",
            parameter_name=CODE_URL_PARAM,
            string_value=code.s3_object_url,
            description="S3 URL of the current MAD XIX code bundle (set by Z911GameStack)",
        )

        role = iam.Role(
            self,
            "GameRole",
            assumed_by=iam.ServicePrincipal("ec2.amazonaws.com"),
            managed_policies=[
                iam.ManagedPolicy.from_aws_managed_policy_name("AmazonSSMManagedInstanceCore")
            ],
        )
        # Whole asset bucket (not just this object) so a new bundle needs no IAM change/propagation.
        code.bucket.grant_read(role)
        code_param.grant_read(role)
        role.add_to_policy(
            iam.PolicyStatement(
                actions=["ssm:GetParametersByPath", "ssm:GetParameters", "ssm:GetParameter"],
                resources=[
                    self.format_arn(
                        service="ssm",
                        resource="parameter",
                        resource_name=SECRETS_PATH.strip("/"),
                    ),
                    self.format_arn(
                        service="ssm",
                        resource="parameter",
                        resource_name=SECRETS_PATH.strip("/") + "/*",
                    ),
                ],
            )
        )

        user_data = ec2.UserData.for_linux()
        user_data.add_commands((GAME_DEPLOY_DIR / "bootstrap.sh").read_text())

        instance = ec2.Instance(
            self,
            "GameServer",
            vpc=vpc,
            vpc_subnets=ec2.SubnetSelection(subnet_type=ec2.SubnetType.PUBLIC),
            instance_type=ec2.InstanceType("t4g.micro"),
            machine_image=ec2.MachineImage.latest_amazon_linux2023(
                cpu_type=ec2.AmazonLinuxCpuType.ARM_64, cached_in_context=True
            ),
            security_group=sg,
            role=role,
            user_data=user_data,
            require_imdsv2=True,
            block_devices=[
                ec2.BlockDevice(
                    device_name="/dev/xvda",
                    volume=ec2.BlockDeviceVolume.ebs(
                        8,
                        volume_type=ec2.EbsDeviceVolumeType.GP3,
                        encrypted=True,
                        delete_on_termination=True,
                    ),
                )
            ],
        )
        instance.node.add_dependency(code_param)
        # First-boot user data needs the internet route in place.
        instance.node.add_dependency(
            vpc.select_subnets(subnet_type=ec2.SubnetType.PUBLIC).internet_connectivity_established
        )
        cdk.Tags.of(instance).add("Name", "z911-mad-xix")

        eip = ec2.CfnEIP(self, "GameEip", domain="vpc", instance_id=instance.instance_id)
        cdk.Tags.of(eip).add("Name", "z911-mad-xix")

        # EC2 public DNS for the EIP: ec2-1-2-3-4.compute-1.amazonaws.com (us-east-1 naming).
        dashed = cdk.Fn.join("-", cdk.Fn.split(".", eip.ref))
        origin_domain = cdk.Fn.join("", ["ec2-", dashed, ".compute-1.amazonaws.com"])

        # Contract with SiteStack / `make deploy-site` (CLAUDE.md "Game origin wiring").
        cdk.CfnOutput(self, "GameOriginDomain", value=origin_domain)
        cdk.CfnOutput(self, "InstanceId", value=instance.instance_id)
        cdk.CfnOutput(self, "ElasticIp", value=eip.ref)
