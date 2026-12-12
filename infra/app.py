#!/usr/bin/env python3
import os

import aws_cdk as cdk

from legalbot_cdk.network_stack import NetworkStack
from legalbot_cdk.registry_stack import RegistryStack
from legalbot_cdk.roles_stack import RolesStack
from legalbot_cdk.endpoints_stack import EndpointsStack
from legalbot_cdk.cluster_stack import ClusterStack
from legalbot_cdk.service_stack import ServiceStack
from legalbot_cdk.teardown_stack import TeardownStack


app = cdk.App()

# Lambda stack (LegalbotCdkStack) archived in ../_archive/legalbot-lambda-stack/

# Container foundation: one small stack per concern
env = cdk.Environment(
    account=os.getenv("CDK_DEFAULT_ACCOUNT"),
    region="ap-southeast-2",
)

network = NetworkStack(app, "LegalbotNetwork", env=env)
registry = RegistryStack(app, "LegalbotRegistry", env=env)
roles = RolesStack(app, "LegalbotRoles", env=env)
endpoints = EndpointsStack(app, "LegalbotEndpoints", vpc=network.vpc, env=env)
cluster = ClusterStack(app, "LegalbotCluster", vpc=network.vpc, env=env)
service = ServiceStack(
    app, "LegalbotService",
    vpc=network.vpc,
    cluster=cluster.cluster,
    repo=registry.repo,
    task_role_arn=roles.task_role.role_arn,
    exec_role_arn=roles.exec_role.role_arn,
    env=env,
)
service.add_stack_dependency(endpoints)

# Auto-teardown for the two hourly-billed stacks. Free to keep deployed.
# Deliberately has no dependency on/from the stacks it deletes.
TeardownStack(app, "LegalbotTeardown", env=env)

app.synth()
