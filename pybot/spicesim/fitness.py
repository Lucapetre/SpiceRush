"""Qualification-aware selection and paired strategy statistics."""
import random
import statistics


def selection_key(row):
    # One fewer DNQ always beats a larger monetary return.
    return row["dnq"], -row.get("fitness", row["net_worth"]), row["avg_rank"]


def paired_samples(candidate, baseline, candidate_name, baseline_name, samples=4000):
    if len(candidate) != len(baseline) or not candidate:
        raise ValueError("Paired samples must be nonempty and have identical lengths")
    differences = [a["score"] - b["score"] for a, b in zip(candidate, baseline)]
    delta = statistics.mean(differences)
    baseline_mean = statistics.mean(row["score"] for row in baseline)
    rng = random.Random(0)
    boot = sorted(statistics.mean(rng.choices(differences, k=len(differences))) for _ in range(samples))
    low, high = ((boot[int((samples - 1) * 0.025)], boot[int((samples - 1) * 0.975)])
                 if len(differences) > 1 else (None, None))
    candidate_dnq = sum(row["dnq"] for row in candidate)
    baseline_dnq = sum(row["dnq"] for row in baseline)
    return {"candidate": candidate_name, "baseline": baseline_name, "games": len(candidate),
            "mean_difference": delta, "improvement_pct": 100 * delta / baseline_mean if baseline_mean else None,
            "ci95": [low, high], "ahead": sum(value > 0 for value in differences),
            "behind": sum(value < 0 for value in differences), "ties": differences.count(0),
            "evidence": ("positive" if low is not None and low > 0 else
                         "negative" if high is not None and high < 0 else "inconclusive"),
            "candidate_dnq": candidate_dnq, "baseline_dnq": baseline_dnq,
            "dnq_difference": candidate_dnq - baseline_dnq}


def paired_comparison(results, candidate, baseline, samples=4000):
    teams = [{team["team"]: team for team in result["teams"]}
             for result in sorted(results, key=lambda row: row["index"])]
    # Older analysis fixtures only supplied score; missing DNQ means qualified.
    a = [{**row[candidate], "dnq": row[candidate].get("dnq", False)} for row in teams]
    b = [{**row[baseline], "dnq": row[baseline].get("dnq", False)} for row in teams]
    return paired_samples(a, b, candidate, baseline, samples)
