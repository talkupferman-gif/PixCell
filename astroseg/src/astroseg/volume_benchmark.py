"""Expert-locked criteria and deterministic validation candidate comparison."""

from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path

import numpy as np

from .volume_io import atomic_json, file_digest


def read_criteria(path):
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if (
        data.get("schema_version") != 1
        or not data.get("reviewer")
        or not data.get("acceptance")
    ):
        raise ValueError(
            "Expert criteria require schema_version=1, reviewer, and nonempty acceptance thresholds"
        )
    try:
        locked = datetime.fromisoformat(data["locked_at"].replace("Z", "+00:00"))
    except (KeyError, ValueError) as exc:
        raise ValueError(
            "Criteria need an ISO-8601 locked_at timestamp with timezone"
        ) from exc
    if locked.tzinfo is None:
        raise ValueError("Criteria locked_at must include a timezone")
    for name, bounds in data["acceptance"].items():
        if (
            not bounds
            or set(bounds) - {"min", "max"}
            or any(not np.isfinite(v) for v in bounds.values())
        ):
            raise ValueError(f"Invalid acceptance bounds for {name}")
        if bounds.get("min", -float("inf")) > bounds.get("max", float("inf")):
            raise ValueError(f"Inverted acceptance bounds for {name}")
    if "target_link_precision" in data and not 0 < data["target_link_precision"] <= 1:
        raise ValueError("target_link_precision must be in (0,1]")
    for name in ("max_link_distance_um", "margin"):
        if name in data and (not np.isfinite(data[name]) or data[name] < 0):
            raise ValueError(f"Invalid {name}")
    if "margin" in data and data["margin"] > 1:
        raise ValueError("margin must be <=1")
    if "max_z_gap_um" in data and (
        not np.isfinite(data["max_z_gap_um"]) or data["max_z_gap_um"] <= 0
    ):
        raise ValueError("max_z_gap_um must be positive finite")
    if "min_positive_links" in data and (
        not isinstance(data["min_positive_links"], int)
        or data["min_positive_links"] < 1
    ):
        raise ValueError("min_positive_links must be a positive integer")
    return data, file_digest(path), locked


def compare_candidates(reports, output):
    """Only passing, same-pilot validation reports are eligible. Never tune on test."""
    candidates = [
        json.loads(Path(path).read_text(encoding="utf-8")) for path in reports
    ]
    if not candidates or any(c.get("split") != "val" for c in candidates):
        raise ValueError("Candidate comparison accepts validation reports only")
    if (
        len(
            {
                (
                    c["stack_id"],
                    c.get("annotation_fingerprint"),
                    c.get("criteria_sha256"),
                )
                for c in candidates
            }
        )
        != 1
    ):
        raise ValueError(
            "Compare candidates on the same annotated validation pilot and locked criteria"
        )
    eligible = [
        c
        for c in candidates
        if c.get("expert_acceptance") == "passed"
        and c.get("criteria_locked_before_training")
    ]
    names = [
        "ownership_precision",
        "ownership_recall",
        "thin_centerline_recall",
        "process_length_mae_um",
        "branch_point_mae",
    ]
    eligible = [
        c for c in eligible if all(c["metrics"].get(name) is not None for name in names)
    ]

    def rank(c):
        m = c["metrics"]
        return (
            m[names[0]],
            m[names[1]],
            m[names[2]],
            -m[names[3]],
            -m[names[4]],
            -(
                c.get("peak_cuda_bytes")
                if c.get("peak_cuda_bytes") is not None
                else float("inf")
            ),
            -(
                c.get("prediction_seconds")
                if c.get("prediction_seconds") is not None
                else float("inf")
            ),
        )

    best = max(eligible, key=rank) if eligible else None
    result = {
        "schema_version": 1,
        "selection": best.get("checkpoint_sha256") if best else None,
        "status": "selected_on_validation"
        if best
        else "no_candidate_meets_locked_criteria",
        "ranking": names + ["peak_cuda_bytes", "prediction_seconds"],
        "test_data_used": False,
        "human_accuracy_gate": "held-out donor evaluation still required",
    }
    atomic_json(Path(output), result)
    return Path(output)
