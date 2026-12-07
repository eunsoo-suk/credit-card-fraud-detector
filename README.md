# Real-Time Credit Card Fraud Detection on AWS

MSML650 Cloud Computing term project (Fall 2026).

Every card transaction is streamed through AWS, scored by a LightGBM model on a SageMaker
serverless endpoint, stored in DynamoDB, and shown on a live dashboard. A transaction is
scored about 0.8 seconds (median) after it is sent.

```
EC2 producer -> Kinesis -> fraud-writer Lambda -> SageMaker endpoint
   (replays CSV)               |                    (fraud score 0..1)
                               v
                         DynamoDB FraudTransactions -> fraud-reader Lambda -> HTTP API -> Dashboard
```

The data is the Kaggle "Credit Card Transactions Fraud Detection" dataset. It is
**simulated** data (Sparkov generator), not real bank data.

---

## Repository layout

| Folder | What it holds |
|---|---|
| `src/producer.py` | Reads the CSV and sends each row to Kinesis as a JSON event |
| `infra/template.json` | CloudFormation stack: Kinesis stream, EC2 producer, S3 bucket, IAM |
| `lambdas/writer/` | `handler.py` (reads Kinesis, stores, scores, saves) and `scorer.py` (builds the 8 model inputs, calls SageMaker) |
| `lambdas/reader/` | Read API behind API Gateway |
| `db/` | DynamoDB table and indexes (`schema.py`), read/write code (`repository.py`), IAM policies |
| `sagemaker/` | Model training, endpoint deployment (`deploy_boto3.py`), model results |
| `dashboard/` | Local dashboard (`serve.py`) |
| `scripts/` | Deploy and manage scripts (see below) |
| `docs/` | Event schema and team handoff notes |
| `tests/` | Offline unit tests |

More detail: `lambdas/README.md`, `db/README.md`, `sagemaker/README.md`, `dashboard/README.md`,
`docs/HANDOFF.md`.

---

## Before you start

- Python 3 (tested with 3.13)
- AWS CLI v2, signed in (`aws login` or `aws configure`), region `us-east-1`
- Install packages: `pip install -r requirements.txt`
- Put `fraudTest.csv` (from Kaggle) in `data/`. The `data/` folder is not in Git.
- A finished SageMaker training job in your account (see `sagemaker/README.md`).
  `deploy_boto3.py` deploys the latest one.

---

## Run the whole pipeline

Commands below are for Windows PowerShell, run from the repository root.
On Mac/Linux use `/` instead of `\` and `python3` instead of `python`.

### 0. Make the demo data (first time only)

```powershell
python scripts\make_demo_csv.py
```

This writes `data\demo_mixed.csv`: 3,000 rows from `fraudTest.csv` with 20% fraud.
The real fraud rate is about 0.4%, so a demo with real data would flag almost nothing.
**Use this file only for the live demo. Never report model performance from it.**

### 1. Deploy, in this order

Run each command and wait until it finishes. Do not press Ctrl+C.

```powershell
# (1) SageMaker serverless endpoint, about 3 minutes
python sagemaker\deploy_boto3.py

# (2) Kinesis stream + EC2 producer, 3-5 minutes. Writes .local\outputs.json
python scripts\manage.py deploy --region us-east-1 --data data\demo_mixed.csv --dataset-name demo_mixed --rate 5

# (3) Check that the new stream exists (should not be [])
aws kinesis list-streams --query "StreamNames"

# (4) Lambdas, IAM roles, Kinesis trigger, HTTP API. Writes .local\backend.json
python scripts\deploy_backend.py deploy --region us-east-1 --sagemaker-endpoint fraud-detector-serverless --model-version v2

# (5) Dashboard at http://127.0.0.1:8050 (keep this window open)
python dashboard\serve.py
```

Step (2) must finish before step (4). Step (4) connects the writer Lambda to the stream
named in `.local\outputs.json`. In step (4), check that the `Kinesis stream:` line shows the
same name as step (3). Step (4) creates the DynamoDB table if it does not exist yet.

Give the data 5-10 minutes to build up before reading the dashboard.

### 2. Check that data is flowing

```powershell
python scripts\manage.py status --region us-east-1   # producer service should be "active (running)"
python scripts\manage.py logs --region us-east-1     # producer send log
python scripts\deploy_backend.py status --region us-east-1
```

You can also call the API directly (the URL is printed by step (4) and saved in
`.local\backend.json`):

```
GET {ApiUrl}/transactions/flagged?limit=5
GET {ApiUrl}/transactions/recent?limit=50
GET {ApiUrl}/transactions/{event_id}
GET {ApiUrl}/health
```

### 3. Shut everything down

Kinesis and EC2 charge by the hour while they exist. Delete them as soon as you are done.

```powershell
python scripts\manage.py destroy --region us-east-1 --yes          # Kinesis, EC2, S3 data
python scripts\deploy_backend.py destroy --region us-east-1 --yes  # Lambdas, API, IAM roles (keeps the table)
python sagemaker\deploy_boto3.py --delete                           # endpoint + config (keeps the model)
```

Check that nothing is left. Each line should print `[]`:

```powershell
aws kinesis list-streams --query "StreamNames"
aws ec2 describe-instances --filters Name=instance-state-name,Values=running,pending --query "Reservations[].Instances[].InstanceId"
aws lambda list-functions --query "Functions[].FunctionName"
aws apigatewayv2 get-apis --query "Items[].Name"
aws sagemaker list-endpoints --query "Endpoints[].EndpointName"
```

The DynamoDB table `FraudTransactions` and the trained model in S3 are kept on purpose.
They cost almost nothing when idle.

---

## How a transaction is processed

1. **Emit**: the EC2 producer reads one CSV row and sends a JSON event to Kinesis.
2. **Stream**: Kinesis holds the event; Lambda reads it in batches (up to 100).
3. **Store**: `fraud-writer` saves the event to DynamoDB as `PENDING`. The write only
   happens if the `event_id` is new, so a resent event is not stored twice.
4. **Score**: `scorer.py` turns each event into 8 model inputs and sends the whole batch
   to SageMaker in **one** call.
5. **Decide**: the score is saved. Score >= 0.5 becomes `FLAGGED`, otherwise `SCORED`.
   If scoring fails, the item is marked `ERROR` (never "not fraud") and Kinesis retries it.
6. **Serve**: `fraud-reader` reads DynamoDB through the indexes below and the dashboard
   shows the results.

### DynamoDB design

| Key / index | Partition key | Sort key | Used for |
|---|---|---|---|
| Table | `event_id` | - | Get one transaction |
| GSI `by-day` | `emitted_date` | `emitted_at` | Newest transactions of a day |
| GSI `flagged` (sparse) | `flag_status` | `emitted_at` | Newest flagged transactions |

The `flagged` index only holds flagged items, so it stays small. Reading the newest
flagged items through it costs far less than scanning the whole table.

---

## Results

### Model (offline, real fraud rate)

Measured on the held-out test set, where fraud is about 0.4% of rows.
See `sagemaker/README.md` for details.

| Metric | Logistic regression | LightGBM (deployed) |
|---|---|---|
| PR-AUC | 0.307 | **0.878** |
| Precision at threshold 0.5 | - | 0.895 |
| Recall at threshold 0.5 | - | 0.748 |

Accuracy is not reported: a model that calls everything "not fraud" already gets 99.6%.

### Live pipeline (demo stream, 20% fraud)

- Median time from event sent to score saved: about 0.8 s. Most of it is Kinesis and
  Lambda batch waiting; the model itself takes about 12 ms.
- Precision and recall on the dashboard come from the 20% fraud demo stream. Precision is
  higher than it would be at the real 0.4% rate. Use the offline numbers above for model
  performance.

---

## Troubleshooting

| Problem | Cause | Fix |
|---|---|---|
| `Stream not found` in `deploy_backend.py` | The backend was deployed before the stream, or `.local\outputs.json` still names a deleted stream | Run step (2) first. If it still fails, delete `.local\outputs.json`, run `python scripts\manage.py outputs --region us-east-1`, then step (4) again |
| `AccessDenied` / permission error when creating the Kinesis trigger | New IAM role permissions take 10-30 s to take effect | Wait 30 s and run step (4) again. It is safe to rerun |
| Dashboard shows about 1% flagged instead of about 20% | The producer is still sending the old CSV (it keeps a checkpoint on the EC2 disk; `restart` does not reset it) | `manage.py destroy`, then run step (2) again with `demo_mixed.csv` |
| `manage.py deploy` was stopped with Ctrl+C | The stack keeps building in AWS, but the CSV and producer code were not uploaded | Check `aws cloudformation describe-stacks --stack-name fraud-ingestion --query "Stacks[0].StackStatus"`, then run step (2) again and let it finish |
| Dashboard "Stream lag" warning right after using the Kinesis data viewer | The viewer read old records, which raises the lag metric | Not a fault. It clears in about 15 minutes |

---

## Cost (us-east-1, approximate)

Kinesis (1 shard) and EC2 (t3.micro) are about $0.03 per hour together. Lambda, SageMaker
serverless, API Gateway and DynamoDB on-demand charge only per use. A 1-2 hour demo costs
well under $1. Always run the shutdown commands afterwards.

---

## Notes

- The data is simulated, so model results are likely better than on real bank data.
- `ground_truth.is_fraud` travels with each event for evaluation only. It is never sent to
  the model and never used to flag a transaction.
- AI assistance: Claude (Anthropic) helped write and debug code, guide the AWS deployment,
  and write documentation. The team ran and checked every result.
