# Archived: LegalbotCdkStack (Lambda + Function URL + contracts bucket)

Moved out of `legalbot-cdk/` on 2026-12-06 so that `cdk deploy/destroy --all`
can never touch it. Nothing here is imported by the CDK app any more.

Contents
- `legalbot_cdk/legalbot_cdk_stack.py` - the stack: S3 bucket `legalbot-cuad-contracts-dev-chandu`
  (DESTROY + auto-delete), Lambda `legalbot-chat-cdk` (Python 3.12, arm64), public Function URL (auth NONE)
- `lambda/lambda_function.py` - the Lambda handler
- `tests/unit/test_legalbot_cdk_stack.py` - the original CDK sample test

Moving the code does NOT delete anything already deployed in AWS.
Check: aws cloudformation describe-stacks --stack-name LegalbotCdkStack

To restore
1. Copy `legalbot_cdk/legalbot_cdk_stack.py` back to `legalbot-cdk/legalbot_cdk/`
   and `lambda/` back to `legalbot-cdk/lambda/`.
2. In `legalbot-cdk/app.py` add:
       from legalbot_cdk.legalbot_cdk_stack import LegalbotCdkStack
       LegalbotCdkStack(app, "LegalbotCdkStack")
3. Before redeploying, consider: RemovalPolicy.RETAIN on the bucket,
   auth on the Function URL, and narrowing the Bedrock IAM policy from "*".
