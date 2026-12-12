import jsii
from aws_cdk import (
    Stack, Duration, CfnOutput, RemovalPolicy,
    aws_cloudwatch as cloudwatch,
    aws_ec2 as ec2, aws_ecr as ecr, aws_ecs as ecs,
    aws_elasticloadbalancingv2 as elbv2, aws_iam as iam, aws_logs as logs,
)
from constructs import Construct

from legalbot_cdk.teardown_stack import IDLE_ALARM_NAME, TEARDOWN_FUNCTION_NAME, context_flag


@jsii.implements(cloudwatch.IAlarmAction)
class _LambdaArnAction:
    """Alarm action pointing at a Lambda by ARN string, so this stack never
    imports anything from TeardownStack (that would block deleting this stack)."""

    def __init__(self, function_arn: str) -> None:
        self._arn = function_arn

    def bind(self, scope, alarm):
        return cloudwatch.AlarmActionConfig(alarm_action_arn=self._arn)


class ServiceStack(Stack):
    def __init__(self, scope: Construct, construct_id: str, *,
                 vpc: ec2.IVpc, cluster: ecs.ICluster, repo: ecr.IRepository,
                 task_role_arn: str, exec_role_arn: str, **kwargs) -> None:
        super().__init__(scope, construct_id, **kwargs)

        ctx = self.node.try_get_context
        kb_id = ctx("kb_id")
        model_id = ctx("model_id")
        allowed_cidr = ctx("allowed_cidr")
        image_tag = ctx("image_tag") or "v2"
        if not (kb_id and model_id and allowed_cidr):
            print(f"kb_id={kb_id}, model_id={model_id}, allowed_cidr={allowed_cidr}")
            raise ValueError("Set kb_id, model_id and allowed_cidr in cdk.json context")
        if allowed_cidr.endswith("/0"):
            raise ValueError("allowed_cidr must not be open to the whole internet")

        # Imported as read-only so CDK never edits roles that live in another stack
        task_role = iam.Role.from_role_arn(self, "TaskRole", task_role_arn, mutable=False)
        exec_role = iam.Role.from_role_arn(self, "ExecRole", exec_role_arn, mutable=False)

        log_group = logs.LogGroup(
            self, "AppLogs",
            retention=logs.RetentionDays.ONE_MONTH,
            removal_policy=RemovalPolicy.DESTROY,
        )

        task_def = ecs.FargateTaskDefinition(
            self, "TaskDef",
            cpu=512, memory_limit_mib=1024,
            runtime_platform=ecs.RuntimePlatform(
                cpu_architecture=ecs.CpuArchitecture.ARM64,
                operating_system_family=ecs.OperatingSystemFamily.LINUX,
            ),
            task_role=task_role,
            execution_role=exec_role,
        )
        task_def.add_container(
            "app",
            image=ecs.ContainerImage.from_registry(repo.repository_uri_for_tag(image_tag)),
            port_mappings=[ecs.PortMapping(container_port=8000)],
            environment={
                "KB_ID": kb_id,
                "MODEL_ID": model_id,
                "TOP_K": "10",
                "AWS_REGION": self.region,
            },
            logging=ecs.LogDrivers.aws_logs(stream_prefix="app", log_group=log_group),
            health_check=ecs.HealthCheck(
                command=["CMD-SHELL",
                         "python -c \"import urllib.request; urllib.request.urlopen('http://localhost:8000/health')\" || exit 1"],
                interval=Duration.seconds(30), timeout=Duration.seconds(5),
                retries=3, start_period=Duration.seconds(20),
            ),
        )

        alb_sg = ec2.SecurityGroup(self, "AlbSg", vpc=vpc,
                                   description="ALB: HTTP from one trusted IP only")
        alb_sg.add_ingress_rule(ec2.Peer.ipv4(allowed_cidr), ec2.Port.tcp(80), "Trusted IP")

        service = ecs.FargateService(
            self, "Service",
            cluster=cluster,
            task_definition=task_def,
            desired_count=2,
            vpc_subnets=ec2.SubnetSelection(subnet_type=ec2.SubnetType.PRIVATE_ISOLATED),
            assign_public_ip=False,
            circuit_breaker=ecs.DeploymentCircuitBreaker(rollback=True),
            min_healthy_percent=100, max_healthy_percent=200,
            health_check_grace_period=Duration.seconds(60),
        )

        alb = elbv2.ApplicationLoadBalancer(
            self, "Alb", vpc=vpc, internet_facing=True,
            vpc_subnets=ec2.SubnetSelection(subnet_type=ec2.SubnetType.PUBLIC),
            security_group=alb_sg,
            idle_timeout=Duration.seconds(120),
        )
        listener = alb.add_listener("Http", port=80, open=False)
        target_group = listener.add_targets(
            "Tasks", port=8000, protocol=elbv2.ApplicationProtocol.HTTP,
            targets=[service],
            health_check=elbv2.HealthCheck(
                path="/health", healthy_http_codes="200",
                interval=Duration.seconds(15),
                healthy_threshold_count=2, unhealthy_threshold_count=3,
            ),
            deregistration_delay=Duration.seconds(30),
        )

        # ---------- Idle auto-teardown, trigger (c) ----------
        # When nobody calls the ALB it publishes NO datapoints (not zeros), so missing
        # data must count as "idle" (BREACHING) or this alarm would never fire.
        # ALB health checks are not counted in RequestCount, so they don't keep it "busy".
        idle_minutes = int(ctx("idle_minutes") or 120)
        if idle_minutes < 10 or idle_minutes % 5:
            raise ValueError("idle_minutes must be a multiple of 5 and at least 10")
        idle_alarm = cloudwatch.Alarm(
            self, "IdleAlarm",
            alarm_name=IDLE_ALARM_NAME,
            alarm_description=f"No ALB requests for {idle_minutes} min: tear down service + endpoints",
            metric=alb.metrics.request_count(period=Duration.minutes(5), statistic="Sum"),
            evaluation_periods=idle_minutes // 5,
            threshold=1,
            comparison_operator=cloudwatch.ComparisonOperator.LESS_THAN_THRESHOLD,
            treat_missing_data=cloudwatch.TreatMissingData.BREACHING,
            actions_enabled=context_flag(ctx("teardown_on_idle"), default=True),
        )
        idle_alarm.add_alarm_action(_LambdaArnAction(
            f"arn:aws:lambda:{self.region}:{self.account}:function:{TEARDOWN_FUNCTION_NAME}"))

        CfnOutput(self, "AlbDnsName", value=alb.load_balancer_dns_name)
        CfnOutput(self, "TargetGroupArn", value=target_group.target_group_arn)