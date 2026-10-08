#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Combine & clean very large loan-performance files using a CRT file layout/glossary (Excel).
- Streams large inputs with chunksize (no full-file load)
- Assigns column names by position from the data dictionary
- Coerces data types (date/int/float/string)
- Validates type/length/enumerations (aggregates a summary report)
- Writes a single combined CSV and (optionally) a Parquet

Usage (PowerShell example):
  python tools/build_dataset.py ^
    --data-dict "C:\path\crt-file-layout-and-glossary.xlsx" ^
    --inputs "D:\big\perf_2022.psv" "D:\big\perf_2023.psv" ^
    --out-dir "D:\out\perf_clean" ^
    --delimiter "|" --no-header ^
    --chunksize 250000 --parquet

Notes:
- If --parquet is passed, requires pyarrow. Falls back to CSV-only if not present.
- Default delimiter is "|" and default is "no header".
"""

import argparse, csv, json, math, os, re, sys
from pathlib import Path
import pandas as pd
import numpy as np

# --------- Helpers ---------
def norm(s):
    if s is None:
        return ""
    s = str(s).strip()
    return re.sub(r"\s+", " ", s)

def slug(s):
    s = norm(s).lower()
    return re.sub(r"[^a-z0-9]+", "_", s).strip("_")

def choose_layout_sheet(xls: pd.ExcelFile):
    wanted = ["field","name","data","type","length","position","pos","order","valid","values","description"]
    best = None
    for name in xls.sheet_names:
        df = pd.read_excel(xls, name)
        cols = [slug(c) for c in df.columns]
        score = sum(any(w in c for c in cols) for w in wanted) + len(cols)
        if (best is None) or (score > best[0]):
            best = (score, name, df)
    return best[1], best[2]

def extract_field_schema(layout_df: pd.DataFrame) -> pd.DataFrame:
    cols = {slug(c): c for c in layout_df.columns}
    def pick(*cands):
        for c in cands:
            if c in cols: return cols[c]
        return None

    name_col   = pick("field_name","variable_name","name","field","fieldname","column_name","field_id")
    type_col   = pick("data_type","type","datatype")
    length_col = pick("length","size","field_length","len")
    pos_col    = pick("position","order","column_number","column","pos")
    valid_col  = pick("valid_values","valids","allowed_values","domain","codes")
    desc_col   = pick("description","definition","glossary","label")

    rows = []
    for _, r in layout_df.iterrows():
        fname = norm(r.get(name_col, "")) if name_col else ""
        if not fname: 
            continue
        entry = {
            "field_name_raw": fname,
            "field_name": slug(fname).upper(),     # canonical UPPER_SNAKE
            "display_name": fname,
            "data_type_raw": norm(r.get(type_col, "")) if type_col else "",
            "length": r.get(length_col, np.nan) if length_col else np.nan,
            "position": r.get(pos_col, np.nan) if pos_col else np.nan,
            "valid_values_raw": norm(r.get(valid_col, "")) if valid_col else "",
            "description": norm(r.get(desc_col, "")) if desc_col else "",
        }
        # parse allowed/code map
        vv = entry["valid_values_raw"]
        allowed, code_map = set(), {}
        if vv:
            parts = re.split(r"[;,/|]+", vv)
            for p in parts:
                p = p.strip()
                m = re.match(r"^([^=:\-]+)\s*[:=\-]\s*(.+)$", p)
                if m:
                    k = norm(m.group(1)); v = norm(m.group(2))
                    code_map[k] = v; allowed.add(k)
                else:
                    if p: allowed.add(p)
        entry["allowed_values"] = sorted(allowed)
        entry["code_map"] = code_map

        t = entry["data_type_raw"].lower()
        if any(k in t for k in ["date","yyyymmdd","yyyymm","mmddyyyy"]):
            entry["inferred_type"] = "date"
        elif any(k in t for k in ["int","integer","bigint","smallint"]):
            entry["inferred_type"] = "int"
        elif any(k in t for k in ["decimal","numeric","number","float","double","real"]):
            entry["inferred_type"] = "float"
        else:
            entry["inferred_type"] = "string"

        rows.append(entry)

    schema = pd.DataFrame(rows)
    if schema["position"].notna().any():
        schema = schema.sort_values("position", kind="stable")
    schema.reset_index(drop=True, inplace=True)
    return schema

def coerce_dates(series: pd.Series):
    s = series.astype(str).str.strip()
    s = s.replace({"": np.nan, "NaT": np.nan, "None": np.nan})
    out = pd.to_datetime(s, errors="coerce", infer_datetime_format=True)
    if out.isna().mean() > 0.5:
        s2 = series.astype(str).str.replace(r"[^0-9]", "", regex=True)
        # try YYYYMMDD then YYYYMM
        out = pd.to_datetime(s2, format="%Y%m%d", errors="coerce")
        if out.isna().mean() > 0.5:
            out = pd.to_datetime(s2, format="%Y%m", errors="coerce")
    # standardize to ISO date (YYYY-MM-DD) as string to keep file sizes lower & consistent
    return out.dt.strftime("%Y-%m-%d")

def validate_and_coerce(col: pd.Series, expected_type: str, allowed_values, max_len):
    s = col.copy()
    stats = {"invalid_type": 0, "length_viol": 0, "invalid_enum": 0, "examples": []}

    if expected_type == "date":
        converted = coerce_dates(s)
        invalid_mask = s.notna() & converted.isna()
        stats["invalid_type"] = int(invalid_mask.sum())
        stats["examples"] = converted[invalid_mask].head(3).tolist()
        return converted, stats

    if expected_type == "int":
        converted = pd.to_numeric(s, errors="coerce").round(0).astype("Int64")
        invalid_mask = s.notna() & converted.isna()
        stats["invalid_type"] = int(invalid_mask.sum())
        return converted, stats

    if expected_type == "float":
        converted = pd.to_numeric(s, errors="coerce").astype("Float64")
        invalid_mask = s.notna() & converted.isna()
        stats["invalid_type"] = int(invalid_mask.sum())
        return converted, stats

    # string
    converted = s.astype("string").str.strip()

    # length
    if pd.notna(max_len):
        try:
            ml = int(max_len)
            lens = converted.fillna("").astype(str).str.len()
            stats["length_viol"] = int((lens > ml).sum())
        except Exception:
            pass

    # enum
    if allowed_values:
        av = set([str(v) for v in allowed_values if str(v) != ""])
        if av:
            msk = converted.notna() & (~converted.astype(str).isin(av))
            stats["invalid_enum"] = int(msk.sum())
            if stats["invalid_enum"] > 0:
                stats["examples"] = converted[msk].head(3).tolist()

    return converted, stats

# --------- Main processing ---------
def process_files(data_dict_path: Path, inputs: list[Path], out_dir: Path,
                  delimiter: str, has_header: bool, chunksize: int,
                  write_parquet: bool):

    out_dir.mkdir(parents=True, exist_ok=True)
    meta = {"inputs": [str(p) for p in inputs], "delimiter": delimiter, "has_header": has_header}

    # Load dictionary & schema
    xls = pd.ExcelFile(data_dict_path)
    layout_sheet_name, layout_df = choose_layout_sheet(xls)
    schema = extract_field_schema(layout_df)
    expected_cols = schema["field_name"].tolist()
    meta["layout_sheet_used"] = layout_sheet_name
    meta["expected_columns"] = expected_cols

    # Outputs
    out_csv = out_dir / "cleaned_combined.csv"
    out_parquet = out_dir / "cleaned_combined.parquet"
    schema.to_csv(out_dir / "extracted_schema.csv", index=False)

    # For Parquet streaming
    pq_writer = None
    if write_parquet:
        try:
            import pyarrow as pa
            import pyarrow.parquet as pq
        except Exception:
            print("[WARN] pyarrow not available; Parquet disabled. Use: pip install pyarrow", file=sys.stderr)
            write_parquet = False
            pq_writer = None

    # Validation accumulators
    val_acc = {
        name: {"expected_type": row["inferred_type"],
               "allowed_values_sample": ", ".join(map(str, row["allowed_values"][:8])) if row["allowed_values"] else "",
               "length_limit": int(row["length"]) if pd.notna(row["length"]) else "",
               "null_count": 0,
               "invalid_type_count": 0,
               "length_violations": 0,
               "invalid_enum_count": 0,
               "example_invalid": []}
        for _, row in schema.iterrows()
        for name in [row["field_name"]]
    }

    # Prepare CSV writer (header once)
    wrote_header = False

    read_kwargs = dict(sep=delimiter, engine="python", dtype=str, na_values=["","NA","N/A","null","Null","NULL"], quoting=csv.QUOTE_MINIMAL)

    for path in inputs:
        print(f"[INFO] Processing: {path}")
        reader = pd.read_csv(path, chunksize=chunksize, **({**read_kwargs, **({} if has_header else {"header": None})}))
        for chunk_idx, chunk in enumerate(reader, start=1):
            # Assign/align columns by position
            if not has_header:
                # number of columns may differ — align by position
                # If more cols than expected, drop extras; if fewer, pad
                if chunk.shape[1] >= len(expected_cols):
                    chunk = chunk.iloc[:, :len(expected_cols)].copy()
                else:
                    # pad missing columns
                    for i in range(chunk.shape[1], len(expected_cols)):
                        chunk[i] = pd.NA
                chunk.columns = expected_cols
            else:
                # try to normalize headers to expected
                schema_map = {slug(n): n for n in expected_cols}
                ren = {}
                for c in chunk.columns:
                    sc_up = slug(c).upper()
                    if sc_up in expected_cols:
                        ren[c] = sc_up
                    else:
                        sc = slug(c)
                        if sc in schema_map:
                            ren[c] = schema_map[sc]
                chunk = chunk.rename(columns=ren)
                # if counts line up, enforce expected order
                if len(chunk.columns) == len(expected_cols):
                    chunk = chunk[expected_cols].copy()
                else:
                    # fallback to position
                    # add missing, drop extras
                    for col in expected_cols:
                        if col not in chunk.columns:
                            chunk[col] = pd.NA
                    chunk = chunk[expected_cols].copy()

            # Coerce/validate by schema
            for _, row in schema.iterrows():
                col = row["field_name"]
                etype = row["inferred_type"]
                allowed = row["allowed_values"]
                max_len = row["length"]

                converted, stats = validate_and_coerce(chunk[col], etype, allowed, max_len)
                chunk[col] = converted

                # accumulate validation
                acc = val_acc[col]
                acc["null_count"] += int(converted.isna().sum())
                acc["invalid_type_count"] += int(stats.get("invalid_type", 0))
                acc["length_violations"] += int(stats.get("length_viol", 0))
                acc["invalid_enum_count"] += int(stats.get("invalid_enum", 0))
                ex = [str(x) for x in stats.get("examples", []) if str(x) != ""]
                if ex:
                    acc["example_invalid"].extend(ex[:3 - len(acc["example_invalid"])])  # keep up to 3 across all chunks

            # Write CSV (append)
            if not wrote_header:
                chunk.to_csv(out_csv, index=False, mode="w")
                wrote_header = True
            else:
                chunk.to_csv(out_csv, index=False, mode="a", header=False)

            # Write Parquet (append) if enabled
            if write_parquet:
                import pyarrow as pa
                import pyarrow.parquet as pq
                table = pa.Table.from_pandas(chunk, preserve_index=False)
                if pq_writer is None:
                    pq_writer = pq.ParquetWriter(out_parquet, table.schema)
                pq_writer.write_table(table)

            if (chunk_idx % 10) == 0:
                print(f"  - {path.name}: processed {chunk_idx * chunksize:,} rows...")

    # Close parquet writer
    if pq_writer is not None:
        pq_writer.close()

    # Emit validation report
    val_rows = []
    for name, d in val_acc.items():
        val_rows.append({
            "field_name": name,
            "expected_type": d["expected_type"],
            "allowed_values_sample": d["allowed_values_sample"],
            "length_limit": d["length_limit"],
            "null_count": d["null_count"],
            "invalid_type_count": d["invalid_type_count"],
            "length_violations": d["length_violations"],
            "invalid_enum_count": d["invalid_enum_count"],
            "example_invalid": "; ".join(d["example_invalid"])
        })
    val_df = pd.DataFrame(val_rows)
    val_df.to_csv(out_dir / "validation_report.csv", index=False)

    # Metadata
    meta.update({
        "n_expected_cols": len(expected_cols),
        "output_csv": str(out_csv),
        "output_parquet": str(out_parquet) if write_parquet else "",
        "chunksize": chunksize
    })
    (out_dir / "import_metadata.json").write_text(json.dumps(meta, indent=2))
    print(f"[DONE] Combined CSV: {out_csv}")
    if write_parquet:
        print(f"[DONE] Combined Parquet: {out_parquet}")
    print(f"[DONE] Validation report: {out_dir / 'validation_report.csv'}")
    print(f"[DONE] Schema export: {out_dir / 'extracted_schema.csv'}")
    print(f"[DONE] Metadata: {out_dir / 'import_metadata.json'}")

# --------- CLI ---------
def main():
    p = argparse.ArgumentParser(description="Combine and clean large loan-performance files using a CRT data dictionary.")
    p.add_argument("--data-dict", required=True, help="Path to CRT file layout/glossary Excel.")
    p.add_argument("--inputs", nargs="+", required=True, help="One or more large input files to combine.")
    p.add_argument("--out-dir", required=True, help="Output directory.")
    p.add_argument("--delimiter", default="|", help="Field delimiter (default: '|').")
    p.add_argument("--header", dest="has_header", action="store_true", help="Specify if input files have a header row.")
    p.add_argument("--no-header", dest="has_header", action="store_false", help="Specify if input files do NOT have a header. (default)")
    p.set_defaults(has_header=False)
    p.add_argument("--chunksize", type=int, default=200_000, help="Rows per chunk to stream (default 200k).")
    p.add_argument("--parquet", action="store_true", help="Also write combined Parquet (requires pyarrow).")

    args = p.parse_args()

    data_dict_path = Path(args.data_dict)
    inputs = [Path(s) for s in args.inputs]
    out_dir = Path(args.out_dir)

    process_files(
        data_dict_path=data_dict_path,
        inputs=inputs,
        out_dir=out_dir,
        delimiter=args.delimiter,
        has_header=args.has_header,
        chunksize=args.chunksize,
        write_parquet=args.parquet
    )

if __name__ == "__main__":
    main()
