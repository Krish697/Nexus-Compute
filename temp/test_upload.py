"""Quick test — upload a CSV + script to the master."""
import requests, os

# Create test CSV
with open("temp/test.csv", "w") as f:
    f.write("x,y\n1,2\n3,4\n5,6\n7,8\n9,10\n")

# Create test script
with open("temp/test_script.py", "w") as f:
    f.write("import pandas as pd\n")
    f.write('df = pd.read_csv("input.csv")\n')
    f.write('df["z"] = df["x"] + df["y"]\n')
    f.write('df.to_csv("output.csv", index=False)\n')

files = {
    "dataset": ("test.csv", open("temp/test.csv", "rb"), "text/csv"),
    "script": ("test_script.py", open("temp/test_script.py", "rb"), "text/x-python"),
}
data = {"task_type": "csv_merge", "max_rounds": "10"}

r = requests.post("http://localhost:5000/api/upload", files=files, data=data, timeout=10)
print("Status:", r.status_code)
print("Response:", r.text[:500])
