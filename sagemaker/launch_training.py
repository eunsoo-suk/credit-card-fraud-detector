"""Start the SageMaker training job (LightGBM in the SKLearn 1.2-1 container).

Needs sagemaker/.env (written by sagemaker/setup_aws.py) and training data in
s3://<bucket>/training_data/ (also uploaded by setup_aws.py).

    python sagemaker/launch_training.py
"""
import sagemaker
from sagemaker.sklearn.estimator import SKLearn

from aws_config import HERE, bucket_and_role

BUCKET, ROLE = bucket_and_role()

session = sagemaker.Session(default_bucket=BUCKET)

est = SKLearn(
    entry_point="train.py",
    source_dir=str(HERE / "src"),
    role=ROLE,
    instance_type="ml.m5.large",
    instance_count=1,
    framework_version="1.2-1",
    py_version="py3",
    hyperparameters={"n-estimators": 500, "learning-rate": 0.05, "num-leaves": 63},
    code_location=f"s3://{BUCKET}/code",
    output_path=f"s3://{BUCKET}/model_artifacts",
    max_run=1800,  # hard stop after 30 min, so a bug can't run up the bill
    sagemaker_session=session,
    base_job_name="fraud-lgbm",
)

est.fit({"train": f"s3://{BUCKET}/training_data/"})
print("model artifact:", est.model_data)
