import csv, random

random.seed(42)
SRC, DST = "data/fraudTest.csv", "data/demo_mixed.csv"
N, FRAUD_RATIO = 3000, 0.2

with open(SRC, newline="", encoding="utf-8") as f:
    r = csv.DictReader(f)
    fields, rows = r.fieldnames, list(r)

fraud = [x for x in rows if x["is_fraud"] == "1"]
safe  = [x for x in rows if x["is_fraud"] == "0"]
nf = min(int(N * FRAUD_RATIO), len(fraud))
out = random.sample(fraud, nf) + random.sample(safe, N - nf)
random.shuffle(out)

with open(DST, "w", newline="", encoding="utf-8") as f:
    w = csv.DictWriter(f, fieldnames=fields)
    w.writeheader()
    w.writerows(out)

print(f"{DST}: {len(out)} rows, fraud {nf} ({nf/len(out):.0%})")
