"""
Auto-teardown for the two hourly-billed stacks (LegalbotService, LegalbotEndpoints).

Two independent triggers call the SAME Lambda, each with its own on/off switch:
  (b) schedule:  EventBridge Scheduler, e.g. every night at 23:00 IST
                 switch: cdk.json "teardown_schedule_enabled"
  (c) idle:      CloudWatch alarm on ALB RequestCount (lives in ServiceStack,
                 because the ALB is recreated on every deploy)
                 switch: cdk.json "teardown_on_idle"

Design rules:
  - No cross-stack references between this stack and ServiceStack. The alarm
    points at this Lambda by its fixed name, so deleting ServiceStack is never
    blocked by an export this stack imports (and vice versa).
  - This stack is free to keep deployed: Lambda, Scheduler and IAM cost nothing idle.
"""

import json
from pathlib import Path

from aws_cdk import (
    Duration, RemovalPolicy, Stack, CfnOutput,
    aws_iam as iam, aws_lambda as _lambda, aws_logs as logs, aws_scheduler as scheduler,
)
from constructs import Construct

# Shared names: ServiceStack builds its alarm action from these, no construct references
TEARDOWN_FUNCTION_NAME = "legalbot-teardown"
IDLE_ALARM_NAME = "legalbot-idle-teardown"
TEARDOWN_STACKS = ("LegalbotService", "LegalbotEndpoints")


def context_flag(value, default: bool) -> bool:
    """cdk.json gives real booleans; `-c key=false` on the command line gives strings."""
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in ("1", "true", "yes", "on")


class TeardownStack(Stack):
    def __init__(self, scope: Construct, construct_id: str, **kwargs) -> None:
        super().__init__(scope, construct_id, **kwargs)

        ctx = self.node.try_get_context
        schedule_enabled = context_flag(ctx("teardown_schedule_enabled"), default=True)
        cron = ctx("teardown_cron") or "cron(0 23 * * ? *)"
        timezone = ctx("teardown_timezone") or "Asia/Kolkata"
        idle_minutes = int(ctx("idle_minutes") or 120)   # same value ServiceStack uses for the alarm

        # ---------- The Lambda that deletes the stacks ----------
        log_group = logs.LogGroup(
            self, "TeardownLogs",
            log_group_name=f"/aws/lambda/{TEARDOWN_FUNCTION_NAME}",
            retention=logs.RetentionDays.ONE_MONTH,
            removal_policy=RemovalPolicy.DESTROY,
        )
        fn = _lambda.Function(
            self, "TeardownFn",
            function_name=TEARDOWN_FUNCTION_NAME,
            runtime=_lambda.Runtime.PYTHON_3_12,
            architecture=_lambda.Architecture.ARM_64,
            handler="handler.handler",
            code=_lambda.Code.from_asset(str(Path(__file__).resolve().parent.parent / "teardown_lambda")),
            timeout=Duration.seconds(60),
            memory_size=128,
            environment={
                "STACKS": ",".join(TEARDOWN_STACKS),
                "GUARD_STACK": "LegalbotService",
                "IDLE_MINUTES": str(idle_minutes),
            },
            log_group=log_group,
            description="Deletes LegalbotService + LegalbotEndpoints (nightly schedule or idle alarm)",
        )

        # ---------- Permissions ----------
        # 1. May call DeleteStack/DescribeStacks on exactly these two stacks, nothing else
        fn.add_to_role_policy(iam.PolicyStatement(
            sid="DeleteOnlyTheseStacks",
            actions=["cloudformation:DeleteStack", "cloudformation:DescribeStacks"],
            resources=[
                f"arn:aws:cloudformation:{self.region}:{self.account}:stack/{name}/*"
                for name in TEARDOWN_STACKS
            ],
        ))
        # 2. CloudFormation deletes the resources using THIS role's credentials, so the role
        #    needs the delete permissions too. aws:CalledVia limits them to calls made
        #    by CloudFormation on our behalf: the Lambda code itself cannot use them.
        fn.add_to_role_policy(iam.PolicyStatement(
            sid="LetCloudFormationDeleteTheirResources",
            actions=[
                # Fargate service + task definition
                "ecs:DescribeServices", "ecs:UpdateService", "ecs:DeleteService",
                "ecs:DescribeTaskDefinition", "ecs:DeregisterTaskDefinition", "ecs:DeleteTaskDefinitions",
                # ALB, listener, target group
                "elasticloadbalancing:Describe*", "elasticloadbalancing:DeleteLoadBalancer",
                "elasticloadbalancing:DeleteListener", "elasticloadbalancing:DeleteTargetGroup",
                "elasticloadbalancing:ModifyLoadBalancerAttributes",
                # VPC endpoints + security groups
                "ec2:Describe*", "ec2:DeleteVpcEndpoints", "ec2:DeleteSecurityGroup",
                "ec2:RevokeSecurityGroupIngress", "ec2:RevokeSecurityGroupEgress",
                # Log group + the idle alarm itself
                "logs:DescribeLogGroups", "logs:DeleteLogGroup",
                "cloudwatch:DescribeAlarms", "cloudwatch:DeleteAlarms",
            ],
            resources=["*"],
            conditions={"ForAnyValue:StringEquals": {"aws:CalledVia": ["cloudformation.amazonaws.com"]}},
        ))

        # 3. Reset the idle alarm to OK during the grace period, so it can fire again later
        fn.add_to_role_policy(iam.PolicyStatement(
            sid="RearmIdleAlarm",
            actions=["cloudwatch:SetAlarmState"],
            resources=[f"arn:aws:cloudwatch:{self.region}:{self.account}:alarm:{IDLE_ALARM_NAME}"],
        ))

        # ---------- Trigger (b): nightly schedule ----------
        scheduler_role = iam.Role(
            self, "SchedulerRole",
            assumed_by=iam.ServicePrincipal(
                "scheduler.amazonaws.com",
                conditions={"StringEquals": {"aws:SourceAccount": self.account}},
            ),
        )
        fn.grant_invoke(scheduler_role)

        scheduler.CfnSchedule(
            self, "NightlyTeardown",
            name="legalbot-nightly-teardown",
            description="Nightly safety net: delete the hourly-billed legalbot stacks",
            schedule_expression=cron,
            schedule_expression_timezone=timezone,
            flexible_time_window=scheduler.CfnSchedule.FlexibleTimeWindowProperty(mode="OFF"),
            state="ENABLED" if schedule_enabled else "DISABLED",
            target=scheduler.CfnSchedule.TargetProperty(
                arn=fn.function_arn,
                role_arn=scheduler_role.role_arn,
                input=json.dumps({"trigger": "schedule"}),
                retry_policy=scheduler.CfnSchedule.RetryPolicyProperty(maximum_retry_attempts=2),
            ),
        )

        # ---------- Trigger (c): let the idle alarm (in ServiceStack) invoke this Lambda ----------
        fn.add_permission(
            "AllowIdleAlarm",
            principal=iam.ServicePrincipal("lambda.alarms.cloudwatch.amazonaws.com"),
            action="lambda:InvokeFunction",
            source_account=self.account,
            source_arn=f"arn:aws:cloudwatch:{self.region}:{self.account}:alarm:{IDLE_ALARM_NAME}",
        )

        CfnOutput(self, "TeardownFunction", value=fn.function_name)
        CfnOutput(self, "ScheduleState", value="ENABLED" if schedule_enabled else "DISABLED")
