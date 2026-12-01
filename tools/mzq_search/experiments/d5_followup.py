"""Compare the joint two-operator neighbourhood and validate three frozen axes."""
import argparse
import json
import random
from pathlib import Path
from statistics import mean, stdev

from mzq_search.evaluate import evaluate
from mzq_search.operators import Candidate, propose


def read(path):
    return Path(path).read_text(encoding="utf-8-sig")


def write(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def joint_neighbours(baseline, stages):
    reorder, shift = stages
    candidates = []
    seen = set()
    for order in propose(baseline, reorder):
        for moved in propose(order.request, shift):
            key = tuple(tuple(lane) for lane in moved.request["UBExecTimeList"])
            if key in seen:
                continue
            seen.add(key)
            name = f"{order.id}|{moved.id}" if candidates else "baseline"
            candidates.append(Candidate(name, moved.request))
    return candidates


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baseline")
    parser.add_argument("greedy_winner")
    parser.add_argument("control_winner")
    parser.add_argument("--endpoint", default="http://127.0.0.1:8080")
    parser.add_argument("--out", required=True)
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    baseline, = json.loads(read(args.baseline))
    greedy, = json.loads(read(args.greedy_winner))
    control, = json.loads(read(args.control_winner))
    recipe = json.loads(read(root/"examples/d5.json"))
    control_recipe = json.loads(read(root/"experiments/d5-control.json"))
    fixed = {k: v for k, v in baseline.items() if k != "UBExecTimeList"}
    for axis in [greedy, control]:
        if {k: v for k, v in axis.items() if k != "UBExecTimeList"} != fixed:
            raise ValueError("frozen axes must have the same battle configuration as the original")
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=False)
    candidates = joint_neighbours(baseline, recipe["stages"])
    search_seeds = recipe["search_seeds"]
    search = evaluate(candidates, search_seeds, args.endpoint, len(candidates)*len(search_seeds),
                      batch_size=6)
    write(out/"joint_search.json", search)
    winner = next(c.request for c in candidates if c.id == search["winner_id"])
    write(out/"joint_frozen.json", [winner])
    quick_seeds = [20790173, 20790413, 20790523, 20790741, 20790871, 20791019, 20791613, 20792829]
    preliminary = evaluate([Candidate("baseline", baseline), Candidate("joint", winner)],
                           quick_seeds, args.endpoint, 2*len(quick_seeds))
    write(out/"preliminary.json", preliminary)
    # Freeze first. The preliminary validation does not select the joint winner.
    finalists = [Candidate("baseline", baseline), Candidate("greedy", greedy),
                 Candidate("single", control), Candidate("joint", winner)]
    used = set(search_seeds + quick_seeds + recipe["validation_seeds"]
               + control_recipe["validation_seeds"] + control_recipe["search_seeds"])
    rng = random.Random(20261201)
    fresh = []
    while len(fresh) < 256:
        seed = rng.randrange(1, 2**31)
        if seed not in used:
            fresh.append(seed)
            used.add(seed)
    final = evaluate(finalists, fresh, args.endpoint, len(finalists)*len(fresh))
    write(out/"confirmation.json", final)
    summary = {}
    for c in finalists:
        diffs = [trial["delta_vs_baseline"] for trial in final["trials"] if trial["candidate_id"] == c.id]
        delta = mean(diffs)
        margin = 1.96 * stdev(diffs) / len(diffs)**0.5
        summary[c.id] = {"mean_paired_delta": delta, "wins": sum(d>0 for d in diffs),
                         "ties": diffs.count(0), "losses": sum(d<0 for d in diffs),
                         "approx_95pct_interval": [delta-margin, delta+margin]}
    write(out/"summary.json", summary)
    print(json.dumps(summary, ensure_ascii=False))


if __name__ == "__main__":
    main()
