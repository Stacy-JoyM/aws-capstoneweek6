# Resilient E-Commerce Platform (AWS Capstone)

Mission-critical demo storefront migrated to a **containerized, Multi-AZ architecture** on **Amazon ECS (Fargate)** with **SQS-decoupled workers**, **ElastiCache**, **RDS Multi-AZ**, **AWS Backup**, **Route 53 failover**, and a **serverless CI/CD** pipeline (CodePipeline + CodeBuild + ECR).

This repository is the submission artifact for the *Resilient Container Platform & CI/CD* capstone (AWS DevOps Engineer Professional alignment: Domain 1 SDLC Automation + Domain 3 Resilient Cloud Solutions).

---

## Architecture Diagram

```mermaid
flowchart TB
  subgraph Users
    U[Shoppers / Operators]
  end

  subgraph Edge["Edge & DNS"]
    R53[Route 53 Failover]
    S3err[S3 Static Error Page]
    ALB[ALB Multi-AZ]
  end

  subgraph Compute["ECS Fargate Cluster - 2 AZs"]
    WEB[Web Service<br/>FastAPI + Redis cache]
    WRK[Worker Service<br/>SQS consumer]
  end

  subgraph Async["Decoupling"]
    SQS[SQS Orders Queue]
    DLQ[Dead Letter Queue]
  end

  subgraph Data["Data & Cache - Multi-AZ"]
    RDS[(RDS PostgreSQL Multi-AZ)]
    REDIS[(ElastiCache Redis)]
  end

  subgraph DR["Disaster Recovery"]
    BKP[AWS Backup Vault<br/>Daily RDS snapshots]
  end

  subgraph CICD["Serverless CI/CD"]
    GH[GitHub]
    CP[CodePipeline]
    CB[CodeBuild]
    ECR[Amazon ECR]
  end

  U --> R53
  R53 -->|PRIMARY healthy| ALB
  R53 -->|SECONDARY failover| S3err
  ALB --> WEB
  WEB --> REDIS
  WEB --> RDS
  WEB -->|enqueue order| SQS
  SQS --> WRK
  SQS --> DLQ
  WRK --> RDS
  RDS --> BKP

  GH --> CP --> CB --> ECR
  ECR -->|rolling update| WEB
  ECR -->|rolling update| WRK
```

**High availability:** ALB + ECS tasks + RDS + Redis span **two Availability Zones**.  
**Scale-out:** Web scales on CPU; workers scale on **SQS `ApproximateNumberOfMessagesVisible`**.  
**DR:** Automated RDS backups + Route 53 health-checked failover to an S3 error page.

---

## Repository Layout

| Path | Purpose |
|------|---------|
| `app/web/` | FastAPI storefront (catalog cache, order API) + Dockerfile |
| `app/worker/` | SQS order processor + Dockerfile |
| `infrastructure/` | CloudFormation YAML (network, data, compute, backup, cicd) |
| `pipeline/` | `buildspec.yml` (ECR build/push) + `appspec.yml` (optional CodeDeploy) |
| `docker-compose.yml` | Local Postgres, Redis, LocalStack SQS, web, worker |
| `README.md` | Report + evidence (this file) |

---

## Application Behavior (enough to prove the platform)

- `GET /health` — ALB / Route 53 health target  
- `GET /products` — reads RDS; caches in **ElastiCache Redis** (`source: cache` vs `database`)  
- `POST /orders` — writes `PENDING` order to RDS and **enqueues SQS**  
- Worker polls SQS and marks orders **`PROCESSED`**

---

## Local Development

```bash
cp .env.example .env
docker compose up --build
```

- Storefront: http://localhost:8000  
- Docs: http://localhost:8000/docs  

Create an order via Swagger, then `GET /orders/{id}` until status is `PROCESSED`.

---

## CloudFormation Deploy Order

Use the same `ProjectName` (default `resilient-shop`) and region for every stack. Export names depend on it.

### 1) Network (Multi-AZ VPC)

```bash
aws cloudformation deploy \
  --stack-name resilient-shop-network \
  --template-file infrastructure/network.yml \
  --parameter-overrides ProjectName=resilient-shop
```

### 2) Data (RDS Multi-AZ, Redis, SQS, failover bucket)

```bash
aws cloudformation deploy \
  --stack-name resilient-shop-data \
  --template-file infrastructure/data.yml \
  --parameter-overrides \
    ProjectName=resilient-shop \
    DbUsername=shopadmin \
    DbPassword='REPLACE_WITH_STRONG_PASSWORD'
```

Upload the failover page:

```bash
BUCKET=$(aws cloudformation describe-stacks --stack-name resilient-shop-data \
  --query "Stacks[0].Outputs[?OutputKey=='FailoverBucketName'].OutputValue" --output text)
aws s3 cp infrastructure/failover/index.html s3://$BUCKET/index.html --content-type text/html
```

### 3) CI/CD foundations (ECR + pipeline) — after compute exists for deploy stage

Create ECR repos first by deploying `cicd.yml` **or** create repositories manually, then push bootstrap images:

```bash
ACCOUNT=$(aws sts get-caller-identity --query Account --output text)
REGION=$(aws configure get region)
aws ecr create-repository --repository-name resilient-shop-web || true
aws ecr create-repository --repository-name resilient-shop-worker || true
aws ecr get-login-password | docker login --username AWS --password-stdin $ACCOUNT.dkr.ecr.$REGION.amazonaws.com

docker build -t resilient-shop-web ./app/web
docker tag resilient-shop-web:latest $ACCOUNT.dkr.ecr.$REGION.amazonaws.com/resilient-shop-web:latest
docker push $ACCOUNT.dkr.ecr.$REGION.amazonaws.com/resilient-shop-web:latest

docker build -t resilient-shop-worker ./app/worker
docker tag resilient-shop-worker:latest $ACCOUNT.dkr.ecr.$REGION.amazonaws.com/resilient-shop-worker:latest
docker push $ACCOUNT.dkr.ecr.$REGION.amazonaws.com/resilient-shop-worker:latest
```

### 4) Compute (ECS Fargate, ALB, scaling, optional Route 53)

```bash
aws cloudformation deploy \
  --stack-name resilient-shop-compute \
  --template-file infrastructure/compute.yml \
  --capabilities CAPABILITY_NAMED_IAM \
  --parameter-overrides \
    ProjectName=resilient-shop \
    DbUsername=shopadmin \
    DbPassword='REPLACE_WITH_STRONG_PASSWORD' \
    WebImageUri=$ACCOUNT.dkr.ecr.$REGION.amazonaws.com/resilient-shop-web:latest \
    WorkerImageUri=$ACCOUNT.dkr.ecr.$REGION.amazonaws.com/resilient-shop-worker:latest
    # HostedZoneId=ZXXXXXXXX DomainName=shop.example.com
```

### 5) Backup

```bash
aws cloudformation deploy \
  --stack-name resilient-shop-backup \
  --template-file infrastructure/backup.yml \
  --capabilities CAPABILITY_NAMED_IAM \
  --parameter-overrides ProjectName=resilient-shop
```

### 6) Full CI/CD (GitHub → CodePipeline → CodeBuild → ECS)

1. In AWS Console create a **CodeStar Connection** to GitHub and note the ARN.  
2. Push this repo to a **public GitHub** repository.  
3. Deploy:

```bash
aws cloudformation deploy \
  --stack-name resilient-shop-cicd \
  --template-file infrastructure/cicd.yml \
  --capabilities CAPABILITY_NAMED_IAM \
  --parameter-overrides \
    ProjectName=resilient-shop \
    GitHubOwner=YOUR_GITHUB_USER \
    GitHubRepo=e-commerce \
    GitHubBranch=main \
    CodeStarConnectionArn=arn:aws:codestar-connections:REGION:ACCOUNT:connection/ID
```

4. Complete the pending GitHub connection in the Console if prompted.  
5. Merge a commit → pipeline builds both images → ECS rolling update.

> Note: Deploy `cicd.yml` **after** the compute stack so ECS cluster/service exports exist.

---

## Scaling Proof (how to generate evidence)

1. Flood the queue (from a bastion, CloudShell with VPC access, or temporarily public test):

```bash
QUEUE_URL=$(aws cloudformation describe-stacks --stack-name resilient-shop-data \
  --query "Stacks[0].Outputs[?OutputKey=='OrderQueueUrl'].OutputValue" --output text)

for i in $(seq 1 200); do
  aws sqs send-message --queue-url "$QUEUE_URL" \
    --message-body "{\"order_id\":1,\"product_id\":1,\"quantity\":1}"
done
```

2. CloudWatch → ECS → service `resilient-shop-worker` → **DesiredTaskCount** / RunningTaskCount  
3. Also graph **SQS ApproximateNumberOfMessagesVisible**  
4. Screenshot both for the README evidence section below.

Web scaling: generate ALB traffic (hey/ab/curl loop) and capture CPU + desired count.

---

## DR Runbook & Failover

### AWS Backup
- Vault: `resilient-shop-vault`  
- Plan: daily `cron(0 3 * * ? *)` snapshots of the Multi-AZ RDS instance  
- Retention: 7 days (parameterized)

**Validate:** AWS Backup console → Backup plans → recovery points present (or start an on-demand backup).

### Route 53 failover (simulated outage)
1. Confirm primary record aliases to the ALB; secondary aliases to the S3 website endpoint.  
2. Health check targets `http://<alb-dns>/health`.  
3. **Simulate failure:** change the ALB listener to return fixed 503, security-group block port 80 from the health checker, or stop the web service (`desiredCount=0`).  
4. Wait for health check failure threshold.  
5. Resolve the domain — traffic should serve the **S3 failover page**.  
6. Restore the service; health check recovers; primary takes traffic again.

### RDS Multi-AZ failover (optional evidence)
- RDS → Modify/Actions → **Reboot with failover**  
- Confirm brief interruption then automatic recovery to the standby AZ.

---

## Evidence Checklist (paste screenshots here before submission)

### CI/CD Proof
> ![CodePipeline Succeeded](docs/evidence/codepipeline-success.png)  
> *Replace with your screenshot of a green CodePipeline execution.*

### Scaling Proof
> ![Worker scale-out](docs/evidence/worker-sqs-scaling.png)  
> *CloudWatch: SQS depth + ECS worker desired/running count.*

### DR / Failover Proof
> ![Backup plan](docs/evidence/aws-backup-plan.png)  
> ![Route 53 failover](docs/evidence/route53-failover.png)  
> *Backup plan + failover test notes/screenshots.*

Create the folder `docs/evidence/` and drop PNG files named as above.

---

## Rubric Mapping

| Criteria | How this project addresses it |
|----------|-------------------------------|
| HA & resilient infra (40) | Multi-AZ VPC, ALB, ECS Fargate web/worker, RDS Multi-AZ, ElastiCache Redis Multi-AZ, SQS + DLQ |
| Scalability & CI/CD (35) | Target tracking on CPU (web) and SQS depth (worker); CodePipeline + CodeBuild → ECR → ECS update |
| Observability, DR, docs (25) | Container Insights / CloudWatch metrics; AWS Backup; Route 53 failover + S3 error page; this README |

---

## Cost & Cleanup Notes

Resources (NAT Gateway, ALB, RDS Multi-AZ, Redis Multi-AZ, Fargate) incur cost quickly. When finished:

```bash
aws cloudformation delete-stack --stack-name resilient-shop-cicd
aws cloudformation delete-stack --stack-name resilient-shop-backup
aws cloudformation delete-stack --stack-name resilient-shop-compute
aws cloudformation delete-stack --stack-name resilient-shop-data
aws cloudformation delete-stack --stack-name resilient-shop-network
# Also delete ECR images and empty S3 buckets if retain policies apply
```

---

## License / Course Use

Built as an educational AWS DevOps capstone demonstration. Not a production payment-ready commerce platform.
