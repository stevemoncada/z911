"""Z911SiteStack: S3 landing page behind CloudFront, with an optional game origin."""

from pathlib import Path

import aws_cdk as cdk
from aws_cdk import aws_certificatemanager as acm
from aws_cdk import aws_cloudfront as cloudfront
from aws_cdk import aws_cloudfront_origins as origins
from aws_cdk import aws_s3 as s3
from aws_cdk import aws_s3_deployment as s3deploy
from constructs import Construct

CERT_ARN = "arn:aws:acm:us-east-1:493931070652:certificate/a62a0312-183f-4b8a-8722-47fc1f1dc9ec"
DOMAIN_NAMES = ["z911empire.com", "www.z911empire.com"]

# Paths served by the game server (Z911GameStack) when a game origin is configured.
GAME_PATH_PATTERNS = ["/mad-xix*", "/ws*", "/mcp*", "/.well-known/oauth-*"]

SITE_DIR = Path(__file__).resolve().parents[2] / "site" / "public"


class SiteStack(cdk.Stack):
    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        *,
        game_origin_domain: str | None = None,
        **kwargs: object,
    ) -> None:
        super().__init__(scope, construct_id, **kwargs)  # type: ignore[arg-type]

        bucket = s3.Bucket(
            self,
            "SiteBucket",
            block_public_access=s3.BlockPublicAccess.BLOCK_ALL,
            encryption=s3.BucketEncryption.S3_MANAGED,
            enforce_ssl=True,
            removal_policy=cdk.RemovalPolicy.RETAIN,
        )

        certificate = acm.Certificate.from_certificate_arn(self, "Certificate", CERT_ARN)

        distribution = cloudfront.Distribution(
            self,
            "Distribution",
            comment="z911empire.com",
            domain_names=DOMAIN_NAMES,
            certificate=certificate,
            default_root_object="index.html",
            price_class=cloudfront.PriceClass.PRICE_CLASS_100,
            http_version=cloudfront.HttpVersion.HTTP2_AND_3,
            default_behavior=cloudfront.BehaviorOptions(
                origin=origins.S3BucketOrigin.with_origin_access_control(bucket),
                viewer_protocol_policy=cloudfront.ViewerProtocolPolicy.REDIRECT_TO_HTTPS,
                cache_policy=cloudfront.CachePolicy.CACHING_OPTIMIZED,
                compress=True,
            ),
        )

        if game_origin_domain:
            self._add_game_behaviors(distribution, game_origin_domain)

        s3deploy.BucketDeployment(
            self,
            "DeploySite",
            sources=[s3deploy.Source.asset(str(SITE_DIR))],
            destination_bucket=bucket,
            distribution=distribution,
            distribution_paths=["/*"],
            prune=True,
        )

        cdk.CfnOutput(self, "BucketName", value=bucket.bucket_name)
        cdk.CfnOutput(self, "DistributionId", value=distribution.distribution_id)
        cdk.CfnOutput(self, "DistributionDomain", value=distribution.distribution_domain_name)
        cdk.CfnOutput(self, "GameOrigin", value=game_origin_domain or "none")

    @staticmethod
    def _add_game_behaviors(distribution: cloudfront.Distribution, domain: str) -> None:
        """Route the game paths to the EC2 game server over HTTP :80, uncached.

        WebSocket upgrades pass through CloudFront with these settings (all methods,
        all viewer headers forwarded, caching disabled).
        """
        game_origin = origins.HttpOrigin(
            domain,
            protocol_policy=cloudfront.OriginProtocolPolicy.HTTP_ONLY,
            http_port=80,
            read_timeout=cdk.Duration.seconds(60),
            keepalive_timeout=cdk.Duration.seconds(60),
        )
        for pattern in GAME_PATH_PATTERNS:
            distribution.add_behavior(
                pattern,
                game_origin,
                viewer_protocol_policy=cloudfront.ViewerProtocolPolicy.REDIRECT_TO_HTTPS,
                allowed_methods=cloudfront.AllowedMethods.ALLOW_ALL,
                cache_policy=cloudfront.CachePolicy.CACHING_DISABLED,
                origin_request_policy=cloudfront.OriginRequestPolicy.ALL_VIEWER,
                compress=True,
            )
