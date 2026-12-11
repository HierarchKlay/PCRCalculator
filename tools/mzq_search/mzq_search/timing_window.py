"""Measure contiguous integer-frame tolerances for one fixed UB or ordered UB block.

Keep the mother input, build, score, horizon and actor/slot mapping fixed. Vary
only the integer request frame. The normalized input is an array of
{"frame": 20, "runs": [{"battle": 1, "settlement": 2, "draws": 1000,
"blue": 400, "warnings": [], "actual": [20, 20.001]}]}. In each actual vector,
positions identify the same actors/commands across the sweep. Values are
executed frames (fractional parts encode execution order). A legacy sweep
containing frame/blue[]/warn[][]/actual[] omits seed IDs and has only one
representative execution per frame. Use it only when the slot pairing is known.
"""
import argparse
import json
import math
import zipfile
from pathlib import Path


def _integer(value):
    return type(value) is int


def _order(actual, frame):
    if not isinstance(actual, list) or not actual:
        return None
    if any(type(x) not in (int, float) or not math.isfinite(x) for x in actual):
        return None
    if any(math.floor(x) != frame for x in actual) or len(set(actual)) != len(actual):
        return None
    return tuple(sorted(range(len(actual)), key=actual.__getitem__))


def _runs(row, positional):
    frame = row["frame"]
    if positional:
        blue, warn = row.get("blue"), row.get("warn")
        if not isinstance(blue, list) or not isinstance(warn, list) or len(blue) != len(warn):
            raise ValueError(f"frame {frame}: expected one warning list per blue value")
        records = [(i, score, warning, row.get("actual")) for i, (score, warning)
                   in enumerate(zip(blue, warn))]
    else:
        records = []
        if not isinstance(row.get("runs"), list):
            raise ValueError(f"frame {frame}: expected runs with explicit seed pairs")
        for record in row["runs"]:
            if not isinstance(record, dict):
                raise ValueError(f"frame {frame}: expected a run object")
            key = tuple(record.get(k) for k in ("battle", "settlement", "draws"))
            if not all(_integer(x) for x in key) or key[2] < 1:
                raise ValueError(f"frame {frame}: require integer seeds and a positive draw count")
            records.append((key, record.get("blue"), record.get("warnings"), record.get("actual")))
    result = {}
    for key, score, warnings, actual in records:
        if key in result or not _integer(score) or score < 0:
            raise ValueError(f"frame {frame}: duplicate run or invalid first-blue damage")
        if warnings is not None and not isinstance(warnings, list):
            raise ValueError(f"frame {frame}: warnings must be an array")
        result[key] = (score, warnings, _order(actual, frame))
    if not result:
        raise ValueError(f"frame {frame}: empty sample")
    return result


def analyze(rows, anchor, max_loss, *, assume_paired_order=False):
    """Accept a frame only if every comparable clean run loses at most max_loss."""
    if not _integer(anchor) or anchor < 0 or not _integer(max_loss) or max_loss < 0:
        raise ValueError("anchor and max_loss must be nonnegative integers")
    if not isinstance(rows, list) or not rows or not all(isinstance(r, dict) for r in rows):
        raise ValueError("expected a nonempty array of frame observations")
    positional = "runs" not in rows[0]
    if any(("runs" not in row) != positional for row in rows):
        raise ValueError("cannot mix named and positional samples")
    if positional and not assume_paired_order:
        raise ValueError("unnamed sample slots require --assume-paired-order")
    data = {}
    for row in rows:
        frame = row.get("frame")
        if not _integer(frame) or frame < 0 or frame in data:
            raise ValueError("duplicate or invalid frame")
        data[frame] = _runs(row, positional)

    if anchor not in data:
        raise ValueError("anchor frame has no observations")
    ref = data[anchor]
    orders = {r[2] for r in ref.values()}
    if any(r[1] != [] for r in ref.values()) or len(orders) != 1 or None in orders:
        raise ValueError("anchor needs clean warnings and unambiguous same-frame execution order")
    expected_order = next(iter(orders))
    checked = {}
    for frame, sample in sorted(data.items()):
        row = {"frame": frame}
        if sample.keys() != ref.keys():
            status = "unpaired"
        elif any(r[1] is None for r in sample.values()):
            status = "warnings_unknown"
        elif any(r[1] for r in sample.values()):
            status = "warning"
        elif any(r[2] != expected_order for r in sample.values()):
            status = "execution_mismatch_or_missing"
        else:
            deltas = [sample[key][0] - ref[key][0] for key in ref]
            n_fail = sum(d < -max_loss for d in deltas)
            row.update(min_delta=min(deltas), max_delta=max(deltas), outside_tolerance=n_fail)
            status = ("within_tolerance" if n_fail == 0 else
                      "all_drop" if n_fail == len(ref) else "mixed_drop")
        row["status"] = status
        checked[frame] = row

    intervals = []
    for f, sample in checked.items():
        if sample["status"] == "within_tolerance":
            if intervals and intervals[-1][1] == f - 1:
                intervals[-1][1] = f
            else:
                intervals.append([f, f])
    lo, hi = next(r for r in intervals if r[0] <= anchor <= r[1])
    points = sorted(checked)
    def edge(f):
        if f < 0:
            return {"frame": f, "status": "outside_frame_domain"}
        return checked.get(f, {"frame": f, "status": "untested"})

    return {
        "anchor": anchor, "sample_count": len(ref), "max_loss_per_sample": max_loss,
        "score": "first_blue", "pairing": "assumed_slot_order" if positional else "battle_settlement_draws",
        "order_evidence": "one_representative_per_frame" if positional else "per_run",
        "single_sample": len(ref) == 1,
        "battle_seed_count": None if positional else len({k[0] for k in ref}),
        "settlement_seed_count": None if positional else len({k[1] for k in ref}),
        "anchor_interval": [lo, hi],
        "tested_passing_intervals": intervals, "left_neighbor": edge(lo - 1),
        "right_neighbor": edge(hi + 1),
        "untested_ranges_within_scan": [[a + 1, b - 1] for a, b in zip(points, points[1:]) if a + 1 < b],
        "scope": "sampled engine frames only; independent seeds and manual execution not verified",
        "frames": list(checked.values()),
    }


def last_ub_sweep(records, labels, actor_rows):
    """Adapt named native seed rows, checking the last execution of selected actors.

    labels maps each scan label to its *requested* frame from the experiment
    manifest. Never infer a request from the observed last UB itself.
    """
    if not labels or not actor_rows or len(set(actor_rows)) != len(actor_rows) or any(
            not _integer(i) or i < 0 for i in actor_rows):
        raise ValueError("supply distinct zero-based --last-ub-row and requested --label-frame values")
    if len(set(labels.values())) != len(labels):
        raise ValueError("each label must represent a distinct frame")
    if not isinstance(records, list) or not all(isinstance(row, dict) for row in records):
        raise ValueError("expected native rows")
    if {r.get("label") for r in records} != set(labels):
        raise ValueError("provide the requested frame of every input label")
    groups = {f: [] for f in labels.values()}
    for record in records:
        frame = labels[record["label"]]
        tracks = record.get("ubs")
        actual = None
        if isinstance(tracks, list) and all(i < len(tracks) and isinstance(tracks[i], list)
                                            and tracks[i] for i in actor_rows):
            actual = [tracks[i][-1] for i in actor_rows]
        warnings = record.get("warnings")
        if record.get("exact") is False and isinstance(warnings, list):
            warnings = [*warnings, "native replay mismatch"]
        groups[frame].append({**{k: record.get(k) for k in ("battle", "settlement", "draws", "blue")},
                              "warnings": warnings, "actual": actual})
    return [{"frame": f, "runs": runs} for f, runs in groups.items()]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("input", type=Path, help="JSON scan or ZIP containing the JSON")
    parser.add_argument("--member", help="exact JSON member path in a ZIP")
    parser.add_argument("--anchor", type=int, required=True)
    parser.add_argument("--max-loss", type=int, required=True, help="allowed first-blue loss per paired run")
    parser.add_argument("--assume-paired-order", action="store_true", help="explicitly pair unnamed vector slots")
    parser.add_argument("--label-frame", action="append", default=[], metavar="LABEL=FRAME",
                        help="requested frame for each label in a native last-UB comparison")
    parser.add_argument("--last-ub-row", type=int, action="append", default=[], metavar="INDEX",
                        help="zero-based native UB actor track; repeat in a fixed actor order")
    args = parser.parse_args(argv)
    try:
        if args.member:
            with zipfile.ZipFile(args.input) as z:
                raw = z.read(args.member)
        else:
            raw = args.input.read_bytes()
        rows = json.loads(raw.decode("utf-8-sig"))
        if args.label_frame or args.last_ub_row:
            labels = {}
            for arg in args.label_frame:
                name, value = arg.rsplit("=", 1)
                if not name or name in labels:
                    raise ValueError("empty or repeated label")
                labels[name] = int(value)
            rows = last_ub_sweep(rows, labels, args.last_ub_row)
        report = analyze(rows, args.anchor, args.max_loss,
                         assume_paired_order=args.assume_paired_order)
    except (OSError, ValueError, KeyError, zipfile.BadZipFile) as exc:
        parser.exit(2, f"invalid timing sweep: {exc}\n")
    print(json.dumps(report, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
