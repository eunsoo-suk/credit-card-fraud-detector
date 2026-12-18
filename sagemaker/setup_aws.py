"""Create (or remove) the AWS pieces the SageMaker scripts need, with boto3 only.

    python sagemaker/setup_aws.py create   # bucket + training role + upload data + write sagemaker/.env
    python sagemaker/setup_aws.py status
    python sagemaker/setup_aws.py delete --yes [--logs]

create is safe to rerun. It makes:
  - S3 bucket fraud-sagemaker-<account-id> (Block Public Access on), or --bucket NAME
  - IAM role fraud-sagemaker-training-role, trusted by sagemaker.amazonaws.com, with the
    least-privilege inline policy from sagemaker/README.md (step 2c)
  - s3://<bucket>/training_data/train.parquet and val.parquet (from data/)
  - sagemaker/.env with FRAUD_BUCKET and FRAUD_SM_ROLE_ARN (kept out of git)
delete empties and removes the bucket (training artifacts too) and the role.
--logs also deletes the /aws/sagemaker/* CloudWatch log groups.
"""
import argparse
import json
import time

import boto3

from aws_config import ENV_FILE, REGION, ROLE_NAME, ROOT, account_id, default_bucket, load_env

POLICY_NAME = "fraud-sagemaker-training-policy"
TRUST = {
    "Version": "2012-10-17",
    "Statement": [{"Effect": "Allow", "Principal": {"Service": "sagemaker.amazonaws.com"},
                   "Action": "sts:AssumeRole"}],
}
TAGS = [{"Key": "project", "Value": "credit-card-fraud-detector"}]


def training_policy(bucket):
    return {
        "Version": "2012-10-17",
        "Statement": [
            {"Effect": "Allow", "Action": "s3:GetObject",
             "Resource": [f"arn:aws:s3:::{bucket}/training_data/*",
                          f"arn:aws:s3:::{bucket}/code/*",
                          f"arn:aws:s3:::{bucket}/model_artifacts/*"]},
            {"Effect": "Allow", "Action": "s3:ListBucket", "Resource": f"arn:aws:s3:::{bucket}"},
            {"Effect": "Allow", "Action": "s3:PutObject",
             "Resource": f"arn:aws:s3:::{bucket}/model_artifacts/*"},
            {"Effect": "Allow",
             "Action": ["logs:CreateLogGroup", "logs:CreateLogStream", "logs:PutLogEvents"],
             "Resource": "arn:aws:logs:*:*:log-group:/aws/sagemaker/*"},
            {"Effect": "Allow",
             "Action": ["ecr:GetAuthorizationToken", "ecr:BatchGetImage",
                        "ecr:GetDownloadUrlForLayer", "ecr:BatchCheckLayerAvailability"],
             "Resource": "*"},
        ],
    }


def resolve_bucket(args, account):
    if args.bucket:
        return args.bucket
    load_env()
    import os
    return os.environ.get("FRAUD_BUCKET") or default_bucket(account)


def ensure_bucket(s3, bucket):
    try:
        s3.head_bucket(Bucket=bucket)
        print(f"bucket exists: {bucket}")
    except s3.exceptions.ClientError as exc:
        if exc.response["Error"]["Code"] not in ("404", "NoSuchBucket"):
            raise  # 403 = the name is taken by another account; pass --bucket
        params = {"Bucket": bucket}
        if REGION != "us-east-1":
            params["CreateBucketConfiguration"] = {"LocationConstraint": REGION}
        s3.create_bucket(**params)
        s3.get_waiter("bucket_exists").wait(Bucket=bucket)
        print(f"created bucket: {bucket}")
    s3.put_public_access_block(Bucket=bucket, PublicAccessBlockConfiguration={
        "BlockPublicAcls": True, "IgnorePublicAcls": True,
        "BlockPublicPolicy": True, "RestrictPublicBuckets": True})


def ensure_role(iam, bucket):
    try:
        arn = iam.create_role(RoleName=ROLE_NAME, AssumeRolePolicyDocument=json.dumps(TRUST),
                              Description="SageMaker training/endpoint role for the fraud detector",
                              Tags=TAGS)["Role"]["Arn"]
        print(f"created role: {ROLE_NAME}")
        created = True
    except iam.exceptions.EntityAlreadyExistsException:
        arn = iam.get_role(RoleName=ROLE_NAME)["Role"]["Arn"]
        print(f"role exists: {ROLE_NAME}")
        created = False
    iam.put_role_policy(RoleName=ROLE_NAME, PolicyName=POLICY_NAME,
                        PolicyDocument=json.dumps(training_policy(bucket)))
    if created:
        print("waiting 15 s for the new role to propagate ...")
        time.sleep(15)
    return arn


def upload_data(s3, bucket):
    for name in ("train.parquet", "val.parquet"):
        path = ROOT / "data" / name
        if not path.exists():
            raise SystemExit(f"missing {path} - run sagemaker/prepare_data.py first")
        s3.upload_file(str(path), bucket, f"training_data/{name}")
        print(f"uploaded s3://{bucket}/training_data/{name}")


def write_env(bucket, role):
    lines = []
    if ENV_FILE.exists():
        lines = [l for l in ENV_FILE.read_text(encoding="utf-8").splitlines()
                 if not l.startswith(("FRAUD_BUCKET=", "FRAUD_SM_ROLE_ARN="))]
    lines = [f"FRAUD_BUCKET={bucket}", f"FRAUD_SM_ROLE_ARN={role}"] + lines
    ENV_FILE.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"wrote {ENV_FILE.relative_to(ROOT)} (not committed)")


def create(args, session, account):
    bucket = resolve_bucket(args, account)
    s3, iam = session.client("s3"), session.client("iam")
    ensure_bucket(s3, bucket)
    role = ensure_role(iam, bucket)
    upload_data(s3, bucket)
    write_env(bucket, role)
    print("\nnext: python sagemaker/launch_training.py")


def status(args, session, account):
    bucket = resolve_bucket(args, account)
    s3, iam = session.client("s3"), session.client("iam")
    try:
        s3.head_bucket(Bucket=bucket)
        keys = [o["Key"] for o in s3.list_objects_v2(Bucket=bucket).get("Contents", [])]
        print(f"bucket {bucket}: {len(keys)} objects")
    except s3.exceptions.ClientError:
        print(f"bucket {bucket}: not found")
    try:
        iam.get_role(RoleName=ROLE_NAME)
        print(f"role {ROLE_NAME}: exists")
    except iam.exceptions.NoSuchEntityException:
        print(f"role {ROLE_NAME}: not found")
    print(f".env: {'present' if ENV_FILE.exists() else 'missing'}")


def delete(args, session, account):
    if not args.yes:
        raise SystemExit("delete requires --yes (removes the bucket, trained models and role)")
    bucket = resolve_bucket(args, account)
    s3 = session.resource("s3")
    try:
        b = s3.Bucket(bucket)
        b.object_versions.delete()
        b.objects.all().delete()
        b.delete()
        print(f"deleted bucket {bucket}")
    except s3.meta.client.exceptions.ClientError as exc:
        print(f"bucket {bucket}: {exc.response['Error']['Code']}")
    iam = session.client("iam")
    try:
        for name in iam.list_role_policies(RoleName=ROLE_NAME)["PolicyNames"]:
            iam.delete_role_policy(RoleName=ROLE_NAME, PolicyName=name)
        for p in iam.list_attached_role_policies(RoleName=ROLE_NAME)["AttachedPolicies"]:
            iam.detach_role_policy(RoleName=ROLE_NAME, PolicyArn=p["PolicyArn"])
        iam.delete_role(RoleName=ROLE_NAME)
        print(f"deleted role {ROLE_NAME}")
    except iam.exceptions.NoSuchEntityException:
        print(f"role {ROLE_NAME}: not found")
    if args.logs:
        logs = session.client("logs")
        for page in logs.get_paginator("describe_log_groups").paginate(logGroupNamePrefix="/aws/sagemaker/"):
            for g in page["logGroups"]:
                logs.delete_log_group(logGroupName=g["logGroupName"])
                print(f"deleted log group {g['logGroupName']}")
    if ENV_FILE.exists():
        ENV_FILE.unlink()
        print(f"removed {ENV_FILE.relative_to(ROOT)}")


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("action", choices=["create", "status", "delete"])
    p.add_argument("--bucket", help="bucket name (default: fraud-sagemaker-<account-id>)")
    p.add_argument("--yes", action="store_true", help="confirm delete")
    p.add_argument("--logs", action="store_true", help="delete: also remove /aws/sagemaker/* log groups")
    args = p.parse_args()
    session = boto3.Session(region_name=REGION)
    account = account_id(session)
    {"create": create, "status": status, "delete": delete}[args.action](args, session, account)


if __name__ == "__main__":
    main()
