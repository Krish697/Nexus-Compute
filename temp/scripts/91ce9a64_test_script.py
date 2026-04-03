import pandas as pd
df = pd.read_csv("input.csv")
df["z"] = df["x"] + df["y"]
df.to_csv("output.csv", index=False)
