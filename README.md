# Legalbot: legal contract assistant on AWS

Ask questions about CUAD contracts. Retrieval from a Bedrock Knowledge Base,
answers from Qwen3, served by FastAPI on ECS Fargate behind an ALB.

| Folder | What it is |
|---|---|
| `app/` | The FastAPI service and chat page (`app/app/main.py`, `app/app/static/index.html`) and its Dockerfile |
| `infra/` | AWS CDK (Python): network, endpoints, registry, roles, cluster, service, auto-teardown |
| `_archive/` | The old Lambda + Function URL stack, kept for reference only. Not deployed |

## Build and push the image (ARM64, immutable tags)
```bash
cd app
ACCOUNT=$(aws sts get-caller-identity --query Account --output text)
REPO=$ACCOUNT.dkr.ecr.ap-southeast-2.amazonaws.com/legalbot-app
aws ecr get-login-password --region ap-southeast-2 | docker login --username AWS --password-stdin ${REPO%%/*}
docker build --platform linux/arm64 -t $REPO:v4 . && docker push $REPO:v4
```

## Deploy, test, tear down
```bash
cd infra && source .venv/bin/activate
cdk deploy LegalbotTeardown                      # once; free
cdk deploy LegalbotEndpoints LegalbotService \
  -c allowed_cidr=$(curl -s https://checkip.amazonaws.com)/32 -c image_tag=v4
scripts/smoke_test.sh                            # 7 checks, exit 1 on failure
cdk destroy LegalbotService LegalbotEndpoints    # or let the auto-teardown do it
```
Hourly-billed: LegalbotService (ALB + tasks) and LegalbotEndpoints. The auto-teardown deletes
both every night at 23:00 IST and after 2 idle hours (switches in `infra/cdk.json`).
