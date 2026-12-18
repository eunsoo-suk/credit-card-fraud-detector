# Real-Time Credit Card Fraud Detection on AWS

MSML650 Cloud Computing term project (Fall 2026)

Every card transaction is streamed through AWS, scored by a LightGBM model on a SageMaker
serverless endpoint, stored in DynamoDB, and shown on a live dashboard. Median time from
event to stored score: **~0.8 s**.

**Team:** Eunsoo Suk, Mario Villatoro Amaya, Ilhami Ulugturkkan, Fatima Wasim,
Nikhila Kuchimanchi, Amogh Rajendra

## Problem

Card fraud is rare (about 0.4% of transactions) but costly. A nightly batch review finds it
only after the money is gone: one day after a card's first fraudulent swipe, 58% of the
fraud amount is already spent.

<img src="docs/images/problem.png" width="480">

## Architecture

![Architecture](docs/images/architecture.png)

| Stage | Service | Configuration |
|---|---|---|
| Producer | EC2 | t3.micro, replays a CSV as JSON events |
| Stream | Kinesis | 1 shard, 24 h retention |
| Scoring | Lambda `fraud-writer` | Python 3.12, batch up to 100 records / 1 s |
| Model | SageMaker | LightGBM, serverless, 2 GB |
| Storage | DynamoDB | on-demand, 2 GSIs, 30-day TTL |
| Read API | API Gateway + Lambda `fraud-reader` | HTTP API, GET only |
| Deploy | CloudFormation + boto3 scripts | one command to create or delete |

## How one event is processed

1. The EC2 producer sends a transaction to Kinesis.
2. `fraud-writer` stores it in DynamoDB as `PENDING` (conditional write, so a resent event is never stored twice).
3. It builds 8 model features and scores the **whole batch in one SageMaker call**.
4. Score >= 0.5 is saved as `FLAGGED`, otherwise `SCORED`. A failed call is saved as `ERROR`, never as "not fraud", and Kinesis retries it.
5. The dashboard reads results through the API.

![Latency](docs/images/event_latency.png)

Most of the latency is Kinesis and Lambda batching, not the model (~12 ms per call).

## Storage design

| Key | Partition / sort key | Used for |
|---|---|---|
| Table | `event_id` | one transaction |
| GSI `by-day` | `emitted_date` / `emitted_at` | newest transactions of a day |
| GSI `flagged` (sparse) | `flag_status` / `emitted_at` | newest flagged transactions |

The sparse `flagged` index holds only flagged items, so finding recent fraud costs
**180x less** than scanning the table.

<img src="docs/images/dynamodb_read_cost.png" width="640">

## Results

**Model** (held-out test set, real 0.4% fraud rate)

| Metric | Logistic regression | LightGBM |
|---|---|---|
| PR-AUC | 0.307 | **0.878** |
| Precision @ 0.5 | - | 0.895 |
| Recall @ 0.5 | - | 0.748 |

**Live pipeline** (demo stream, 500 transactions): 72 flagged, median 734 ms to score,
0 of 435 batches failed, every stage healthy.

![Dashboard](docs/images/dashboard_overview.png)

![Fraud activity](docs/images/dashboard_fraud_activity.png)

> The demo stream uses `demo_mixed.csv` (20% fraud) so flags show up during a short demo.
> Precision on this stream is higher than at the real rate. Use the model table above for
> model performance.

## Run it

Windows PowerShell, from the repo root. Needs AWS CLI v2 signed in (`us-east-1`),
`pip install -r requirements.txt -r sagemaker/requirements-local.txt`, `data/fraudTest.csv`
from Kaggle, and a finished SageMaker training job.
**Starting from an empty AWS account?** Follow [`docs/REPRODUCE.md`](docs/REPRODUCE.md)
(data, bucket and role setup, training, run, full cleanup).

```powershell
python scripts\make_demo_csv.py            # first time only: writes data\demo_mixed.csv

python sagemaker\deploy_boto3.py           # 1) model endpoint (~3 min)
python scripts\manage.py deploy --region us-east-1 --data data\demo_mixed.csv --dataset-name demo_mixed --rate 5   # 2) Kinesis + EC2 (wait until done)
python scripts\deploy_backend.py deploy --region us-east-1 --sagemaker-endpoint fraud-detector-serverless --model-version v2   # 3) Lambdas + API
python dashboard\serve.py                  # 4) http://127.0.0.1:8050
```

Run step 2 before step 3: step 3 connects to the stream that step 2 created.
If step 3 fails with a permission error, wait 30 s and run it again.

**Shut down** (Kinesis and EC2 bill by the hour):

```powershell
python scripts\manage.py destroy --region us-east-1 --yes
python scripts\deploy_backend.py destroy --region us-east-1 --yes   # keeps the DynamoDB table
python sagemaker\deploy_boto3.py --delete                            # keeps the trained model
```

## Repository

| Path | Contents |
|---|---|
| `src/producer.py` | CSV → Kinesis producer |
| `infra/template.json` | CloudFormation: Kinesis, EC2, S3, IAM |
| `lambdas/writer/` | `handler.py` (store, score, save), `scorer.py` (features + SageMaker call) |
| `lambdas/reader/` | read API |
| `db/` | table and GSI design (`schema.py`), DynamoDB access (`repository.py`), IAM policies |
| `sagemaker/` | training data prep, AWS setup (`setup_aws.py`), training and endpoint deployment |
| `data/` | training/validation parquet, demo stream CSV, measured latency (raw Kaggle CSVs not included) |
| `docs/` | `REPRODUCE.md` (rebuild from scratch), validation notes, figures |
| `dashboard/` | live dashboard |
| `scripts/` | deploy and management scripts |

Details: `lambdas/README.md`, `db/README.md`, `sagemaker/README.md`, `dashboard/README.md`.

---

Data: Kaggle Credit Card Transactions Fraud Detection dataset, **simulated** (Sparkov
generator), so results are likely better than on real bank data.
AI assistance: Claude (Anthropic) helped debug code and write documentation; the team ran
and checked every result.
