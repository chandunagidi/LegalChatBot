from aws_cdk import Stack, CfnOutput, aws_iam as iam
from constructs import Construct


class RolesStack(Stack):
    def __init__(self, scope: Construct, construct_id: str, **kwargs) -> None:
        super().__init__(scope, construct_id, **kwargs)

        kb_id = self.node.try_get_context("kb_id")
        model_arns = [a for a in (self.node.try_get_context("model_arns") or "").split(",") if a]
        if not kb_id or not model_arns:
            raise ValueError("Set kb_id and model_arns in cdk.json context")

        self.exec_role = iam.Role(
            self, "TaskExecutionRole",
            assumed_by=iam.ServicePrincipal("ecs-tasks.amazonaws.com"),
            managed_policies=[iam.ManagedPolicy.from_aws_managed_policy_name(
                "service-role/AmazonECSTaskExecutionRolePolicy")],
        )

        self.task_role = iam.Role(
            self, "TaskRole",
            assumed_by=iam.ServicePrincipal("ecs-tasks.amazonaws.com"),
            description="Used by the legalbot container to call Bedrock",
        )
        self.task_role.add_to_policy(iam.PolicyStatement(
            actions=["bedrock:Retrieve"],
            resources=[f"arn:aws:bedrock:{self.region}:{self.account}:knowledge-base/{kb_id}"],
        ))
        self.task_role.add_to_policy(iam.PolicyStatement(
            actions=["bedrock:InvokeModel"],
            resources=model_arns,
        ))

        CfnOutput(self, "TaskRoleArn", value=self.task_role.role_arn)
        CfnOutput(self, "ExecutionRoleArn", value=self.exec_role.role_arn)