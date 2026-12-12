from aws_cdk import Stack, CfnOutput, aws_ec2 as ec2, aws_ecs as ecs
from constructs import Construct


class ClusterStack(Stack):
    def __init__(self, scope: Construct, construct_id: str, *, vpc: ec2.IVpc, **kwargs) -> None:
        super().__init__(scope, construct_id, **kwargs)

        self.cluster = ecs.Cluster(self, "Cluster", cluster_name="legalbot", vpc=vpc)
        CfnOutput(self, "ClusterName", value=self.cluster.cluster_name)