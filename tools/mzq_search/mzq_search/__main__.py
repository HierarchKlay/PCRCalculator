"""JSON recipe runner. Run from the package's parent directory."""
import argparse
import hashlib
import json
import sys
from pathlib import Path

from . import __version__
from .evaluate import evaluate
from .operators import Candidate, OPERATOR_VERSIONS, propose


def read(path):
    with Path(path).open(encoding="utf-8-sig") as f:
        return json.load(f)


def write(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
                    encoding="utf-8")


def checksum(data):
    encoded = json.dumps(data, ensure_ascii=False, sort_keys=True,
                         separators=(",", ":"), allow_nan=False).encode()
    return hashlib.sha256(encoded).hexdigest()


def edits(original, variant):
    result = []
    for lane, (old, new) in enumerate(zip(original["UBExecTimeList"], variant["UBExecTimeList"]), 1):
        for ordinal, (start, end) in enumerate(zip(old, new), 1):
            if start != end:
                result.append({"lane": lane, "ordinal": ordinal, "from": start, "to": end})
    return result


def load_problem(args):
    original = read(args.baseline)
    if isinstance(original, list) and len(original) == 1:
        original = original[0]
    if not isinstance(original, dict):
        raise ValueError("expected one battle request or a one-element request array")
    recipe = read(args.recipe)
    if not isinstance(recipe, dict) or recipe.get("schema") != 1:
        raise ValueError("expected a schema 1 JSON recipe")
    stages = recipe.get("stages")
    if not isinstance(stages, list) or not stages:
        raise ValueError("supply a nonempty list of stages")
    for key in ("search_seeds", "validation_seeds"):
        vals = recipe.get(key)
        if not isinstance(vals, list) or not vals or any(
            type(x) is not int or not -(2**31) <= x < 2**31 for x in vals
        ) or len(set(vals)) != len(vals):
            raise ValueError(f"{key} requires distinct signed 32-bit integer seeds")
    if set(recipe["search_seeds"]) & set(recipe["validation_seeds"]):
        raise ValueError("search and validation seeds overlap")
    if type(recipe.get("budget")) is not int or recipe["budget"] <= 0:
        raise ValueError("provide a positive simulation budget")
    return original, recipe


def main():
    parser = argparse.ArgumentParser(
        description=__doc__,
        epilog="Offline research tools: python -m mzq_search.<tool> --help. "
               "Tools: roster_screen, cycle_tradeoff, tp_budget, event_bracket, snapshot_check, timing_window.",
    )
    sub = parser.add_subparsers(dest="mode", required=True)
    for name in ("plan", "run"):
        p = sub.add_parser(name)
        p.add_argument("baseline")
        p.add_argument("recipe")
        if name == "run":
            p.add_argument("--endpoint", default="http://127.0.0.1:8080")
            p.add_argument("--out", required=True)
            p.add_argument("--engine-label", default="unspecified",
                           help="Actual MZQ build and battle-data version used for the run")
    from . import search_cli
    search_cli.add_parser(sub)
    diagnose = sub.add_parser("diagnose", help="inspect archived /simulate responses offline")
    diagnose.add_argument("baseline", help="single battle response JSON")
    diagnose.add_argument("--candidate", help="second response for a paired comparison")
    diagnose.add_argument("--compact", action="store_true", help="summarize timing and effect differences per unit and skill")
    diagnose.add_argument("--checks", help="JSON file containing event checks")
    diagnose.add_argument("--out", help="write the report to a new file (default: stdout)")
    args = parser.parse_args()
    if args.mode == "optimize":
        return search_cli.run(args)
    if args.mode == "diagnose":
        return diagnose_replays(args)
    original, recipe = load_problem(args)
    # Validate every stage against the initial request. Later stages are regenerated on the winner.
    previews = [propose(original, stage) for stage in recipe["stages"]]
    specs = [{"operator": s["operator"], "version": OPERATOR_VERSIONS[s["operator"]],
              "count_on_original": len(c)} for s, c in zip(recipe["stages"], previews)]
    if args.mode == "plan":
        print(json.dumps({"engine_calls": 0, "stages": specs, "budget": recipe["budget"],
                          "first_stage": [{"id": c.id, "edits": edits(original, c.request)}
                                          for c in previews[0]]}, ensure_ascii=False, indent=2))
        return

    output = Path(args.out)
    output.mkdir(parents=True, exist_ok=False)
    report = {"status": "running", "version": __version__, "engine_label": args.engine_label,
              "input_sha256": checksum(original), "recipe_sha256": checksum(recipe),
              "operators": specs, "recipe": recipe, "completed_simulations": 0, "stages": []}
    write(output/"baseline.json", [original])
    write(output/"report.json", report)
    current = original
    seeds, holdout = recipe["search_seeds"], recipe["validation_seeds"]
    try:
        for i, stage in enumerate(recipe["stages"], 1):
            candidates = previews[0] if i == 1 else propose(current, stage)
            remaining = recipe["budget"] - report["completed_simulations"]
            # Reserve enough to validate both the frozen winner and the original.
            result = evaluate(candidates, seeds, args.endpoint, remaining - 2*len(holdout))
            best = next(c for c in candidates if c.id == result["winner_id"])
            current = best.request
            result["edits_vs_original"] = edits(original, current)
            result["candidate_edits_vs_stage_input"] = {
                c.id: edits(candidates[0].request, c.request) for c in candidates}
            report["stages"].append(result)
            report["completed_simulations"] += result["simulation_count"]
            write(output/f"stage_{i}_winner.json", [current])
            write(output/"report.json", report)
        changed = current != original
        finalists = [Candidate("baseline", original)]
        if changed:
            finalists.append(Candidate("frozen", current))
        result = evaluate(finalists, holdout, args.endpoint,
                          recipe["budget"] - report["completed_simulations"])
        report["validation"] = result
        report["completed_simulations"] += result["simulation_count"]
        report["frozen_edits"] = edits(original, current)
        report["status"] = "complete"
        write(output/"frozen.json", [current])
        write(output/"report.json", report)
        print(json.dumps({"completed_simulations": report["completed_simulations"],
                          "holdout": result["standings"], "output": str(output)}, ensure_ascii=False))
    except (RuntimeError, ValueError, OSError) as exc:
        report["status"] = "incomplete"
        report["error"] = str(exc)
        write(output/"report.json", report)
        raise


def diagnose_replays(args):
    from .replay_checks import evaluate_replay_checks
    from .replay_diff import compare_replays

    if args.compact and args.candidate is None:
        raise ValueError("--compact requires --candidate")
    if args.checks is None and args.candidate is None:
        raise ValueError("diagnose requires --candidate, --checks, or both")

    responses = {}
    for side in ("baseline", "candidate"):
        path = getattr(args, side)
        if path is None:
            continue
        response = read(path)
        if isinstance(response, list) and len(response) == 1:
            response = response[0]
        if not isinstance(response, dict) or "Success" not in response:
            raise ValueError(f"{side}: expected a single /simulate response, including Success")
        responses[side] = response

    report = {"schema": 1, "response_sha256": {k: checksum(v) for k, v in responses.items()}}
    if args.checks is not None:
        spec = read(args.checks)
        report["checks_sha256"] = checksum(spec)
        report["checks"] = {k: evaluate_replay_checks(v, spec) for k, v in responses.items()}
    if "candidate" in responses:
        if args.compact:
            from .replay_compact import compact_compare
            report["compact_comparison"] = compact_compare(responses["baseline"], responses["candidate"])
        else:
            report["comparison"] = compare_replays(responses["baseline"], responses["candidate"])
    rendered = json.dumps(report, ensure_ascii=False, allow_nan=False,
                          **({"separators": (",", ":")} if args.compact else {"indent": 2}))
    if args.out:
        with Path(args.out).open("x", encoding="utf-8") as out:
            out.write(rendered + "\n")
    else:
        print(rendered)


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, RuntimeError) as exc:
        sys.exit(f"mzq_search: {exc}")
