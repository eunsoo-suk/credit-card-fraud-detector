import json, pandas as pd, sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
DATA = HERE.parent / "data"
sys.path.insert(0, str(HERE / "src"))
import inference

art = inference.model_fn(str(HERE / "model_test"))
val = pd.read_parquet(DATA / "val.parquet").tail(5)
rows = val.drop(columns=["is_fraud"]).astype(object).to_dict(orient="records")
body = json.dumps({"instances": rows}, default=str)

df = inference.input_fn(body, "application/json")
scores = inference.predict_fn(df, art)
print(scores, val["is_fraud"].tolist())

val = pd.read_parquet(DATA / "val.parquet")
val = pd.concat([val[val.is_fraud == 1].head(3), val[val.is_fraud == 0].head(2)])