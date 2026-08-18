# Resilient E-Commerce Platform — Final Project Report


This is a containerized Multi-AZ storefront on **Amazon ECS (Fargate)** with an **ALB**, **RDS PostgreSQL Multi-AZ**, **ElastiCache Redis**, **SQS-decoupled workers**, **AWS Backup**, **Route 53 failover** to an S3 error page, and a **serverless CI/CD** pipeline (CodePipeline → CodeBuild → ECR → ECS rolling update).



## Live endpoints (verify here)

| What | URL |
|------|-----|
| Storefront | http://resilient-shop-alb-794849422.us-east-1.elb.amazonaws.com |
| Health (ALB + Route 53 target) | http://resilient-shop-alb-794849422.us-east-1.elb.amazonaws.com/health |
| Catalog (RDS, then ElastiCache) | http://resilient-shop-alb-794849422.us-east-1.elb.amazonaws.com/products |
| OpenAPI / place an order | http://resilient-shop-alb-794849422.us-east-1.elb.amazonaws.com/docs |
| S3 failover error page | http://resilient-shop-failover-654129064706.s3-website-us-east-1.amazonaws.com |

**How to confirm the platform without AWS console access**

1. Open `/health` — expect `{"status":"ok","service":"web","environment":"production"}`.
2. Open `/products` twice: first response `"source":"database"`, second `"source":"cache"` (ElastiCache).
3. In `/docs`, `POST /orders` with `{"product_id":1,"quantity":1}` — status starts `PENDING`.
4. `GET /orders/{id}` until status is `PROCESSED` (SQS worker).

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
    NAT[NAT Gateways in both AZs]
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

- **HA:** ALB, ECS tasks, RDS, Redis, and NAT span **two Availability Zones** (`us-east-1a`, `us-east-1b`).
- **Scale:** Web target-tracking on CPU (60%) and ALB request count; workers on SQS `ApproximateNumberOfMessagesVisible` (target 10, max 8 tasks).
- **DR:** Daily RDS snapshots via AWS Backup; Route 53 health check on `/health`; SECONDARY failover to S3.
- **Observability:** CloudWatch dashboard `resilient-shop-ops` (queue depth, worker Desired/Running, web CPU, ALB requests). Container Insights enabled on the ECS cluster.

---

## What was deployed (process)

All resources were created with CloudFormation in this order. Templates are in `infrastructure/`.

| Stack | Template | What it created |
|-------|----------|-----------------|
| `resilient-shop-network` | `infrastructure/network.yml` | VPC, 2 public + 2 private subnets, NAT in **both** AZs, security groups |
| `resilient-shop-data` | `infrastructure/data.yml` | RDS Multi-AZ PostgreSQL, ElastiCache Redis (2 nodes, failover), SQS + DLQ, S3 failover bucket |
| `resilient-shop-compute` | `infrastructure/compute.yml` | ECS Fargate cluster, ALB (2 AZs), web + worker services, auto scaling, Route 53 failover + health check, CloudWatch dashboard |
| `resilient-shop-backup` | `infrastructure/backup.yml` | Backup vault, daily plan `resilient-shop-daily`, RDS selection |
| `resilient-shop-cicd` | `infrastructure/cicd.yml` | CodeBuild + CodePipeline (GitHub → ECR → ECS) |

Bootstrap: ECR repositories `resilient-shop-web` and `resilient-shop-worker`; first images built and pushed, then ECS launched from those URIs. The failover HTML (`infrastructure/failover/index.html`) was uploaded to the S3 website bucket.

---

## Step 1 — High availability and performance

**ALB across two AZs.** Internet-facing ALB `resilient-shop-alb` is in `us-east-1a` and `us-east-1b`. It forwards HTTP/80 to Fargate tasks on port 8000. Health check path: `/health`.

**RDS Multi-AZ.** Instance `resilient-shop-postgres` (PostgreSQL 15, `db.t3.micro`, encrypted, `MultiAZ: true`) sits in private subnets. Web and worker tasks connect over the data security group (port 5432).

**ElastiCache Redis.** Replication group `resilient-shop-redis`: 2 cache nodes, Multi-AZ and automatic failover enabled. `GET /products` in `app/web/app.py` reads Redis first (`source: cache`) and falls back to RDS (`source: database`), then `SETEX` with TTL.

---

## Step 2 — Scalability and asynchronous decoupling

**SQS.** Queue `resilient-shop-orders` buffers order work; DLQ `resilient-shop-orders-dlq` after 5 receives. `POST /orders` writes `PENDING` to RDS and `SendMessage` to SQS.

**Two Fargate services (same cluster `resilient-shop-cluster`):**

| Service | Role | Scaling |
|---------|------|---------|
| `resilient-shop-web` | FastAPI storefront behind the ALB | Target tracking: average CPU 60% **and** ALB request count per target |
| `resilient-shop-worker` | Long-poll SQS consumer (`app/worker/worker.py`) | Target tracking: SQS `ApproximateNumberOfMessagesVisible` = 10 |

**Validation:** 120 live `POST /orders` calls raised visible messages to **~106**. Worker desired/running count scaled **1 → 8** (policy maximum). Queue then drained to 0. See screenshots below.

---

## Step 3 — Automated disaster recovery

**AWS Backup (IaC).** Plan `resilient-shop-daily`, rule `DailyRdsSnapshots`, schedule `cron(0 3 * * ? *)` (03:00 UTC daily), vault `resilient-shop-vault`, 7-day retention. Resource assignment `resilient-shop-rds` targets the Multi-AZ instance via `resilient-shop-backup-role`.

**Route 53 failover.** Hosted zone `shop.resilient-capstone.net`:

| Record | Policy | Target |
|--------|--------|--------|
| PRIMARY | Failover + health check `resilient-shop-alb-health` | ALB `resilient-shop-alb-794849422.us-east-1.elb.amazonaws.com` |
| SECONDARY | Failover | S3 website `resilient-shop-failover-654129064706.s3-website-us-east-1.amazonaws.com` |

Health check: HTTP port 80, path `/health`, 30s interval, failure threshold 3.

**Simulated failure runbook**

1. Confirm PRIMARY aliases the ALB and SECONDARY aliases S3 (screenshot: `hostedzones.png`).
2. Set ECS web `desiredCount` to `0` (or block ALB:80 from the health checker).
3. Wait until the health check is Unhealthy (~90 seconds).
4. Failover traffic is the S3 page (open the failover URL above).
5. Restore `desiredCount` to `2`; PRIMARY takes traffic when the check is Healthy again.

Optional: RDS → **Reboot with failover** to fail the writer to the standby AZ.

---

## Step 4 — Serverless CI/CD

Pipeline **`resilient-shop-pipeline`** (CodeStar connection to this GitHub repo, branch `main`):

1. **Source** — `GitHubSource` pulls `Stacy-JoyM/aws-capstoneweek6`.
2. **Build** — CodeBuild (`pipeline/buildspec.yml`, privileged) builds **both** Docker images (`app/web`, `app/worker`) and pushes them to ECR.
3. **Deploy** — ECS rolling updates in parallel: `DeployWeb` and `DeployWorker`.

A merge (or pipeline release) on `main` repeats this automatically. First execution **Succeeded** (screenshot below).

---

## Evidence of completion

### CI/CD proof

`resilient-shop-pipeline`: Source → BuildAndPush → DeployWeb + DeployWorker, all succeeded.

![CodePipeline Succeeded](docs/evidence/codepipeline-success.png)

### Scaling proof

120 orders via the live ALB. SQS depth spiked to **106**; worker tasks scaled **1 → 8**. The same burst appears as an ALB `RequestCount` spike (~124).

![SQS queue depth and ECS worker scale-out 1 to 8](docs/evidence/sqsqueue-ecsworkerimg.png)

![Web CPU and ALB request count during the same burst](docs/evidence/wecpu-albrequestimg.png)

### DR / failover proof

Daily Backup plan, rule, vault, and RDS assignment:

![Backup plan schedule](docs/evidence/backup1.png)

![Backup rule DailyRdsSnapshots and vault](docs/evidence/backup3.png)

![RDS resource assignment](docs/evidence/backup4.png)

Route 53 PRIMARY (ALB) and SECONDARY (S3 error page):

![Route 53 PRIMARY ALB and SECONDARY S3 failover records](docs/evidence/hostedzones.png)

---

## Application and repository map

| Path | Role |
|------|------|
| `app/web/` | FastAPI catalog + orders, Redis cache, SQS publish, `Dockerfile` |
| `app/worker/` | SQS poller that marks orders `PROCESSED`, `Dockerfile` |
| `infrastructure/` | CloudFormation: network, data, compute, backup, CI/CD, failover HTML |
| `pipeline/buildspec.yml` | CodeBuild: docker build/push + `imagedefinitions-*.json` for ECS |
| `docs/evidence/` | Screenshots embedded above |

**API**

- `GET /health` — ALB / Route 53 health  
- `GET /products` — RDS + Redis (`source` field)  
- `POST /orders` — persist `PENDING`, enqueue SQS  
- `GET /orders/{id}` — worker sets `PROCESSED`

---

## Rubric mapping

| Criteria | How this deployment addresses it |
|----------|----------------------------------|
| HA & resilient infra (40) | Multi-AZ VPC + dual NAT, ALB 2 AZs, ECS Fargate web/worker, RDS Multi-AZ, Redis Multi-AZ, SQS + DLQ |
| Scalability & CI/CD (35) | CPU + ALB target tracking (web); SQS depth target tracking (worker, proven 1→8); CodePipeline + CodeBuild → ECR → ECS update |
| Observability, DR, docs (25) | CloudWatch `resilient-shop-ops` + Container Insights; AWS Backup daily RDS snapshots; Route 53 failover + S3 error page; this report |

---

## Stack names (for console review)

`resilient-shop-network` · `resilient-shop-data` · `resilient-shop-compute` · `resilient-shop-backup` · `resilient-shop-cicd`

ECS cluster: `resilient-shop-cluster`  
Pipeline: `resilient-shop-pipeline`  
Dashboard: `resilient-shop-ops`
