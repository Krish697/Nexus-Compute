"""
NexusCompute — Intelligent Data Sharding Engine
Handles CSV analysis, splitting, merging, and complexity scoring.
"""

import os
import math
import pandas as pd
import numpy as np


def _safe_read_csv(filepath):
    """
    Read a CSV trying multiple encodings so files from any locale/device work.
    Order: UTF-8  →  UTF-8-sig (Excel BOM)  →  latin-1  →  cp1252  →  replace errors.
    """
    for enc in ("utf-8", "utf-8-sig", "latin-1", "cp1252"):
        try:
            return pd.read_csv(filepath, encoding=enc)
        except (UnicodeDecodeError, ValueError):
            continue
    # Absolute fallback — replace unreadable bytes with '?'
    return pd.read_csv(filepath, encoding="utf-8", errors="replace")


def analyze_dataset(filepath):
    """
    Analyze a CSV dataset and return metadata.
    Returns dict with row_count, col_count, columns, memory_mb, dtypes.
    """
    try:
        df = _safe_read_csv(filepath)
        memory_mb = round(df.memory_usage(deep=True).sum() / (1024 * 1024), 2)
        return {
            "row_count": len(df),
            "col_count": len(df.columns),
            "columns": list(df.columns),
            "memory_mb": memory_mb,
            "dtypes": {col: str(dtype) for col, dtype in df.dtypes.items()},
            "sample": df.head(3).to_dict(orient="records"),
        }
    except Exception as e:
        return {"error": str(e)}


def create_shards(filepath, n_workers, output_dir="temp/shards"):
    """
    Split a CSV into N roughly equal chunks for distribution to workers.
    Returns list of shard file paths.
    """
    os.makedirs(output_dir, exist_ok=True)
    df = _safe_read_csv(filepath)
    total_rows = len(df)

    if n_workers <= 0:
        n_workers = 1
    if n_workers > total_rows:
        n_workers = total_rows

    chunks = np.array_split(df, n_workers)
    shard_paths = []

    base_name = os.path.splitext(os.path.basename(filepath))[0]
    for i, chunk in enumerate(chunks):
        shard_file = os.path.join(output_dir, f"{base_name}_shard_{i}.csv")
        chunk.to_csv(shard_file, index=False)
        shard_paths.append(shard_file)

    return {
        "total_rows": total_rows,
        "num_shards": len(shard_paths),
        "rows_per_shard": math.ceil(total_rows / n_workers),
        "shard_paths": shard_paths,
    }


def merge_results(result_files, output_path="temp/merged_result.csv"):
    """
    Concatenate worker result CSVs into a single output file.
    """
    os.makedirs(os.path.dirname(output_path), exist_ok=True)
    frames = []
    for f in result_files:
        if os.path.exists(f):
            frames.append(pd.read_csv(f))

    if not frames:
        return {"error": "No result files found"}

    merged = pd.concat(frames, ignore_index=True)
    merged.to_csv(output_path, index=False)

    return {
        "output_path": output_path,
        "total_rows": len(merged),
        "file_size_mb": round(os.path.getsize(output_path) / (1024 * 1024), 2),
    }


def calculate_complexity_score(filepath, script_path=None):
    """
    Heuristic complexity scoring for a dataset + script.
    Placeholder for Sarvam AI integration.

    Score ranges:
      1-3:  Low  (small dataset, simple ops)
      4-7:  Med  (medium dataset or complex ops)
      8-10: High (large dataset with heavy computation)
    """
    try:
        info = analyze_dataset(filepath)
        if "error" in info:
            return {"score": 5, "reason": "Could not analyze dataset, using default"}

        rows = info["row_count"]
        cols = info["col_count"]
        mem = info["memory_mb"]

        # Base score from data volume
        if rows < 10_000:
            data_score = 2
        elif rows < 100_000:
            data_score = 4
        elif rows < 1_000_000:
            data_score = 6
        else:
            data_score = 8

        # Column complexity bonus
        col_bonus = min(cols / 20, 2)

        # Memory pressure bonus
        mem_bonus = min(mem / 500, 1)

        score = min(round(data_score + col_bonus + mem_bonus), 10)

        # Script analysis (placeholder for Sarvam AI)
        script_hint = "No script analysis (Sarvam AI not configured)"
        if script_path and os.path.exists(script_path):
            with open(script_path, "r") as f:
                code = f.read()
            heavy_ops = ["sklearn", "tensorflow", "torch", "keras", "xgboost", "lightgbm"]
            if any(op in code for op in heavy_ops):
                score = min(score + 2, 10)
                script_hint = "ML framework detected — score boosted"

        return {
            "score": score,
            "rows": rows,
            "cols": cols,
            "memory_mb": mem,
            "script_hint": script_hint,
            "recommended_shards": max(1, score),
        }
    except Exception as e:
        return {"score": 5, "reason": f"Error during analysis: {e}"}
