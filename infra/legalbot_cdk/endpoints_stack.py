from aws_cdk import Stack, aws_ec2 as ec2
from constructs import Construct


class EndpointsStack(Stack):
    def __init__(self, scope: Construct, construct_id: str, *, vpc: ec2.IVpc, **kwargs) -> None:
        super().__init__(scope, construct_id, **kwargs)

        private = ec2.SubnetSelection(subnet_type=ec2.SubnetType.PRIVATE_ISOLATED)

        ec2.GatewayVpcEndpoint(
            self, "S3", vpc=vpc,
            service=ec2.GatewayVpcEndpointAwsService.S3,
            subnets=[private],
        )

        interface_services = {
            "EcrApi": ec2.InterfaceVpcEndpointAwsService.ECR,
            "EcrDocker": ec2.InterfaceVpcEndpointAwsService.ECR_DOCKER,
            "Logs": ec2.InterfaceVpcEndpointAwsService.CLOUDWATCH_LOGS,
            "BedrockRuntime": ec2.InterfaceVpcEndpointAwsService("bedrock-runtime"),
            "BedrockAgentRuntime": ec2.InterfaceVpcEndpointAwsService("bedrock-agent-runtime"),
        }
        for name, service in interface_services.items():
            ec2.InterfaceVpcEndpoint(self, name, vpc=vpc, service=service, subnets=private)