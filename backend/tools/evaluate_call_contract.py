"""Compare privacy-safe call labels with analysis output in a small JSONL sample."""

import argparse
from collections import Counter
import json
from pathlib import Path


FIELDS = (
    "result", "contact_outcome", "appointment_status", "loss_reason_category",
    "objection_category", "promise", "action_owner_role", "action_due_at",
    "next_action", "reason", "eligible",
)
LINK_STATUSES = {"matched_case", "matched_patient", "unmatched", "no_phone", "not_checked"}


def value(payload: dict, field: str):
    if field == "result":
        return payload.get("result")
    return (payload.get("loss_map_signals") or {}).get(field)


def evaluate(rows: list[dict]) -> dict:
    counts = {field: Counter() for field in FIELDS}
    errors = []
    unavailable = []
    links = Counter()
    score_errors = []
    for row in rows:
        call_id = row["call_id"]
        status = row.get("recording_status", "available")
        if status != "available":
            unavailable.append({"call_id": call_id, "recording_status": status})
        link = row.get("link_status", "not_checked")
        if link not in LINK_STATUSES:
            raise ValueError(f"Invalid link_status for {call_id}: {link}")
        links[link] += 1
        gold, predicted = row.get("gold") or {}, row.get("predicted") or {}
        for field in FIELDS:
            expected = value(gold, field)
            if expected is None:
                continue  # No gold label: exclude from denominator.
            actual = value(predicted, field)
            counts[field]["labeled"] += 1
            if actual == expected:
                counts[field]["correct"] += 1
            else:
                errors.append({"call_id": call_id, "field": field,
                               "expected": expected, "actual": actual})
        if gold.get("score") is not None and predicted.get("score") is not None:
            score_errors.append(abs(gold["score"] - predicted["score"]))
    fields = {
        field: {"correct": c["correct"], "labeled": c["labeled"],
                "accuracy": round(c["correct"] / c["labeled"], 3) if c["labeled"] else None}
        for field, c in counts.items()
    }
    return {
        "calls": len(rows), "fields": fields, "errors": errors,
        "recordings_unavailable": unavailable,
        "links": dict(links),
        "patient_match_rate": round((links["matched_patient"] + links["matched_case"]) / len(rows), 3) if rows else None,
        "case_match_rate": round(links["matched_case"] / len(rows), 3) if rows else None,
        "score_mae": round(sum(score_errors) / len(score_errors), 2) if score_errors else None,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sample", type=Path, help="JSONL with one labeled call per line")
    args = parser.parse_args()
    rows = [json.loads(line) for line in args.sample.read_text(encoding="utf-8").splitlines() if line.strip()]
    print(json.dumps(evaluate(rows), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
