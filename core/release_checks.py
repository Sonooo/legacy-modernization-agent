"""Release checks for independently supplied snapshots and measured scenario latency."""

from __future__ import annotations

import csv
from decimal import Decimal, InvalidOperation
import hashlib
import io
import json
import math
from pathlib import Path
from statistics import median


def number(value):
    if isinstance(value, bool):
        raise ValueError
    result = Decimal(str(value))
    if not result.is_finite():
        raise ValueError
    return result


def load_rows(path, keys):
    raw = Path(path).read_bytes()
    text = raw.decode("utf-8-sig")
    if Path(path).suffix.lower() == ".csv":
        reader = csv.DictReader(io.StringIO(text))
        if not reader.fieldnames or len(set(reader.fieldnames)) != len(reader.fieldnames):
            raise ValueError
        rows = list(reader)
        if any(None in row or None in row.values() for row in rows):
            raise ValueError
    else:
        rows = json.loads(text, parse_float=Decimal)
    if not isinstance(rows, list) or not rows:
        raise ValueError
    index = {}
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError
        identity = tuple(row[k] for k in keys)
        if any(type(v) not in (str, int) or not str(v).strip() for v in identity):
            raise ValueError
        if identity in index:
            raise ValueError
        index[identity] = row
    return index, hashlib.sha256(raw).hexdigest()


def reconcile(config):
    if config is None:
        return {"status": "skipped"}
    try:
        keys = config["key"]
        keys = [keys] if isinstance(keys, str) else keys
        if not isinstance(keys, list) or not keys or not all(isinstance(k, str) and k for k in keys):
            raise ValueError
        tolerances = {k: number(v) for k, v in config.get("tolerances", {}).items()}
        if any(v < 0 or k in keys for k, v in tolerances.items()):
            raise ValueError
        if Path(config["legacy"]).samefile(config["modern"]):
            return {"status": "failed", "error": "Use independent legacy and modern snapshots"}
        old, before = load_rows(config["legacy"], keys)
        new, after = load_rows(config["modern"], keys)
        changed = 0
        counts = {}
        for identity in old.keys() & new.keys():
            left, right = old[identity], new[identity]
            differences = set(left) ^ set(right)
            for column in left.keys() & right.keys():
                a, b = left[column], right[column]
                if column in tolerances:
                    equal = abs(number(a) - number(b)) <= tolerances[column]
                else:
                    equal = a == b and isinstance(a, bool) == isinstance(b, bool)
                if not equal:
                    differences.add(column)
            if differences:
                changed += 1
                for column in sorted(differences):
                    counts[column] = counts.get(column, 0) + 1
        missing = len(old.keys() - new.keys())
        extra = len(new.keys() - old.keys())
        return {
            "status": "failed" if changed or missing or extra else "passed",
            "legacy_sha256": before, "modern_sha256": after,
            "key": keys, "tolerances": {k: str(v) for k, v in tolerances.items()},
            "legacy_rows": len(old), "modern_rows": len(new), "missing": missing,
            "extra": extra, "changed": changed, "field_mismatches": counts,
        }
    except (OSError, KeyError, TypeError, AttributeError, ValueError, InvalidOperation, csv.Error):
        return {"status": "failed", "error": "Check snapshot files, unique keys and numeric tolerances"}


def sample_count(config):
    count = config.get("samples", 1) if isinstance(config, dict) else 1
    return count if type(count) is int and 1 <= count <= 20 else 1


def performance(config, parity):
    if config is None:
        return {"status": "skipped"}
    try:
        timings = parity["timings"]
        baseline = config["baseline_ms"]
        limit = float(number(config["max_regression_percent"]))
        samples = sample_count(config)
        if (not timings or len(timings) != parity["scenarios_compared"]
                or not math.isfinite(limit) or limit < 0
                or type(config.get("samples", 1)) is not int or config.get("samples", 1) != samples):
            raise ValueError
        results = {}
        for item in timings:
            name, times = item["scenario"], item["samples_ms"]
            reference = float(number(baseline[name] if isinstance(baseline, dict) else baseline))
            if (not name or name in results or reference <= 0 or not math.isfinite(reference)
                    or len(times) != samples or any(not math.isfinite(t) or t < 0 for t in times)):
                raise ValueError
            elapsed = median(times)
            results[name] = {
                "baseline_ms": reference, "median_ms": elapsed,
                "regression_percent": round(100 * (elapsed - reference) / reference, 4),
                "passed": elapsed <= reference * (1 + limit / 100),
            }
        if isinstance(baseline, dict) and results.keys() != baseline.keys():
            raise ValueError
        return {"status": "passed" if all(r["passed"] for r in results.values()) else "failed",
                "max_regression_percent": limit, "samples": samples, "scenarios": results}
    except (TypeError, KeyError, ValueError, InvalidOperation, OverflowError):
        return {"status": "failed", "error": "Missing or invalid performance baseline, limit or timing evidence"}
