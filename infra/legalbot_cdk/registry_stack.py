from aws_cdk import Stack, CfnOutput, RemovalPolicy, aws_ecr as ecr
from constructs import Construct


class RegistryStack(Stack):
    def __init__(self, scope: Construct, construct_id: str, **kwargs) -> None:
        super().__init__(scope, construct_id, **kwargs)

        self.repo = ecr.Repository(
            self, "AppRepo",
            repository_name="legalbot-app",
            image_scan_on_push=True,
            image_tag_mutability=ecr.TagMutability.IMMUTABLE,
            removal_policy=RemovalPolicy.DESTROY,
            empty_on_delete=True,
            lifecycle_rules=[ecr.LifecycleRule(max_image_count=10, description="Keep last 10 images")],
        )
        CfnOutput(self, "RepoUri", value=self.repo.repository_uri)