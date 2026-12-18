"""Shared names for the SageMaker scripts, without hard-coded account IDs.

Bucket and role come from sagemaker/.env (FRAUD_BUCKET, FRAUD_SM_ROLE_ARN).
If they are not set, they are derived from the signed-in AWS account:
    bucket = fraud-sagemaker-<account-id>
    role   = arn:aws:iam::<account-id>:role/fraud-sagemaker-training-role
These are the same names that sagemaker/setup_aws.py creates.
"""
import os
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
REGION = "us-east-1"
ROLE_NAME = "fraud-sagemaker-training-role"
ENDPOINT = "fraud-detector-serverless"
ENV_FILE = HERE / ".env"


def load_env(path=ENV_FILE):
    """Read KEY=VALUE lines from sagemaker/.env into os.environ (never overrides)."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def account_id(session=None):
    import boto3
    client = (session or boto3).client("sts", region_name=REGION)
    return client.get_caller_identity()["Account"]


def default_bucket(account):
    return f"fraud-sagemaker-{account}"


def role_arn(account):
    return f"arn:aws:iam::{account}:role/{ROLE_NAME}"


def bucket_and_role():
    """(bucket, role ARN) from .env / environment, else derived from the account."""
    load_env()
    bucket = os.environ.get("FRAUD_BUCKET")
    role = os.environ.get("FRAUD_SM_ROLE_ARN")
    if not (bucket and role):
        account = account_id()
        bucket = bucket or default_bucket(account)
        role = role or role_arn(account)
    return bucket, role
