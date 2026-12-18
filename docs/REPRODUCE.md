# Reproduce from scratch

This guide rebuilds the whole system in an empty AWS account, starting from a fresh clone.
Commands are for Windows PowerShell and run from the repo root. Region: `us-east-1`.

No account ID, bucket name or role ARN is stored in the repo. The scripts read them from
the signed-in AWS identity or from `sagemaker/.env`, which `sagemaker/setup_aws.py` writes
and git ignores.

## What is in the repo and what is not

| Item | In the repo? | How to get it |
|---|---|---|
| All code, CloudFormation template, IAM policy templates, dashboard | Yes | – |
| `data/train.parquet`, `data/val.parquet` (model training data) | Yes | Or rebuild with `sagemaker/prepare_data.py` |
| `data/demo_mixed.csv` (20% fraud stream for the live demo) | Yes | Or rebuild with `scripts/make_demo_csv.py` |
| `data/latency_scan.json`, `data/latency_rows.csv` (measured latency) | Yes | Results from the Dec 2026 runs |
| `data/fraudTrain.csv`, `data/fraudTest.csv` (raw Kaggle data, 478 MB) | No (too large) | Step 1 |
| `data/test.parquet` (holdout features for evaluation) | No | Step 1 (`prepare_data.py`) |
| Trained model (`model.tar.gz`) | No | Step 4 (retrain on SageMaker) |
| `sagemaker/.env`, `.local/` | No (account-specific) | Written by the scripts |

## 0. Tools

- Python 3.11 or newer, Git
- AWS CLI v2, recent enough to have `aws login` (or use `aws configure` with access keys)
- Node.js 18+ (only to run the dashboard tests)

```powershell
git clone https://github.com/eunsoo-suk/credit-card-fraud-detector.git
cd credit-card-fraud-detector
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt -r sagemaker\requirements-local.txt
```

`requirements.txt` is what the EC2 producer installs (boto3 only).
`sagemaker\requirements-local.txt` adds the SageMaker SDK, pandas, LightGBM and friends for your machine.

Check that the tests pass (no AWS calls):

```powershell
python -m unittest discover -s tests -v
python -m unittest discover -s dashboard\tests
cd dashboard; npm test; cd ..
```

## 1. Data

Download the Kaggle dataset **Credit Card Transactions Fraud Detection**
(https://www.kaggle.com/datasets/kartik2112/fraud-detection) and put both files in `data\`:

```
data\fraudTrain.csv
data\fraudTest.csv
```

Then build the holdout file used by the evaluation script. This also rewrites
`train.parquet` and `val.parquet` from the same CSV, so they should match the committed files.

```powershell
python sagemaker\prepare_data.py --csv data\fraudTrain.csv --test-csv data\fraudTest.csv --out data
```

## 2. Sign in to AWS

```powershell
aws login --region us-east-1
aws sts get-caller-identity
```

Use an IAM user with admin rights, not the root user. Set a budget alert first
(AWS Budgets, for example $10 per month); see `sagemaker/README.md` step 2a.

New accounts may need a SageMaker quota increase for `ml.m5.large for training job usage`
(Service Quotas → Amazon SageMaker). See `sagemaker/README.md` step 2d.

## 3. Create the SageMaker bucket and role

```powershell
python sagemaker\setup_aws.py create
```

This creates `fraud-sagemaker-<account-id>` (public access blocked), the role
`fraud-sagemaker-training-role` with the least-privilege policy from `sagemaker/README.md`,
uploads `train.parquet` / `val.parquet` to `training_data/`, and writes `sagemaker\.env`.
If the bucket name is taken, add `--bucket <another-name>`.

## 4. Train the model

```powershell
python sagemaker\launch_training.py
```

Runs a `fraud-lgbm-*` training job on one `ml.m5.large` (a few minutes; hard stop at 30)
and stores `model.tar.gz` under `s3://<bucket>/model_artifacts/`.

Optional local check with the trained model:

```powershell
$model = (aws sagemaker list-training-jobs --region us-east-1 --name-contains fraud-lgbm- --status-equals Completed `
  --sort-by CreationTime --sort-order Descending --max-items 1 `
  --query "TrainingJobSummaries[0].TrainingJobName" --output text)
$uri = (aws sagemaker describe-training-job --region us-east-1 --training-job-name $model --query "ModelArtifacts.S3ModelArtifacts" --output text)
aws s3 cp $uri sagemaker\model.tar.gz
mkdir sagemaker\model_test; tar -xzf sagemaker\model.tar.gz -C sagemaker\model_test
python sagemaker\eval_val.py        # PR-AUC, ROC-AUC, precision/recall on val and test
```

## 5. Run the pipeline

Same as the README "Run it" section:

```powershell
python sagemaker\deploy_boto3.py           # 1) serverless endpoint from the newest training job (~3-6 min)
python scripts\manage.py deploy --region us-east-1 --data data\demo_mixed.csv --dataset-name demo_mixed --rate 5   # 2) Kinesis + EC2 producer
python scripts\deploy_backend.py deploy --region us-east-1 --sagemaker-endpoint fraud-detector-serverless --model-version v2   # 3) Lambdas + DynamoDB + HTTP API
python dashboard\serve.py                  # 4) http://127.0.0.1:8050
```

Run step 2 before step 3. If step 3 fails with a permission error, wait 30 s and rerun it.
To replay the full holdout instead of the demo mix, use `--data data\fraudTest.csv --dataset-name fraudTest`.

## 6. Shut down (stop hourly billing)

```powershell
python scripts\manage.py destroy --region us-east-1 --yes
python scripts\deploy_backend.py destroy --region us-east-1 --yes
python sagemaker\deploy_boto3.py --delete
```

This removes Kinesis, EC2, the Lambdas, the API and the endpoint. It keeps the DynamoDB table,
the trained model and the SageMaker bucket, which cost little or nothing while idle.

## 7. Remove everything

```powershell
python scripts\deploy_backend.py destroy --region us-east-1 --yes --delete-table
aws sagemaker list-models --region us-east-1 --query "Models[?contains(ModelName,'fraud-lgbm')].ModelName" --output text |
  % { $_ -split "\s+" } | ? { $_ } | % { aws sagemaker delete-model --region us-east-1 --model-name $_ }
python sagemaker\setup_aws.py delete --yes --logs      # bucket (incl. models), role, /aws/sagemaker/* logs
aws logs delete-log-group --region us-east-1 --log-group-name /aws/lambda/fraud-writer
aws logs delete-log-group --region us-east-1 --log-group-name /aws/lambda/fraud-reader
```

Training job records cannot be deleted, but they cost nothing.

## Notes

- The model is LightGBM with fixed hyperparameters (`launch_training.py`); a retrain gives
  very close, but not bit-identical, scores.
- `sagemaker/README.md` explains each AWS step in detail (bucket policy, role, quotas, endpoint).
- `docs/VALIDATION.md` lists the checks we ran on the deployed system.
