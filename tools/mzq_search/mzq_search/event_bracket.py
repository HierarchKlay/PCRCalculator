"""Build a paired input probe around an observed enemy event using one frozen manual axis.

The logged buff application may lag behind the cast. Predict the two request
frames from that measured lag, then replay both to check the actual effect.
"""
import argparse
import json
import math
from pathlib import Path

from .axis_factorial import _load, _manual, _slots
from .operators import shift_block


def bracket(request, unit_id, ordinal, cast_frame, effect_frame, event_frame, gap=1):
    """Return plain shift_block candidates and expected frames; ordinal is one-based."""
    players, limit = _manual(request)
    slots = _slots(request, players, limit)
    if any(type(v) is not int for v in (unit_id, ordinal, cast_frame, effect_frame, event_frame, gap)):
        raise ValueError("unit, ordinal, frames and gap must be integers")
    if not (0 <= cast_frame <= effect_frame < limit and
            gap >= 1 and 0 <= event_frame - gap < event_frame + gap < limit):
        raise ValueError("invalid logged frames or either side is outside the battle")
    ids = [p["unitId"] for p in request["PlayerList"]]
    if unit_id not in ids or (ids.index(unit_id), ordinal - 1) not in slots:
        raise ValueError("unit or one-based UB ordinal not found")
    lane = ids.index(unit_id)
    if math.floor(slots[lane, ordinal - 1]) != cast_frame:
        raise ValueError("the operation did not execute at its request frame; freeze and re-check an actual manual axis first")
    targets = [event_frame - gap, event_frame + gap]
    offsets = [t - effect_frame for t in targets]
    stage = {"operator": "shift_block", "operations": [[lane + 1, ordinal]],
             "offsets": [d for d in offsets if d != 0]}
    candidates = shift_block(request, stage)
    by_id = {c.id: c for c in candidates}
    arms = {}
    for name, target, offset in zip(("before", "after"), targets, offsets):
        candidate_id = f"shift{offset:+d}" if offset else "baseline"
        if candidate_id not in by_id:
            raise ValueError(f"{name} arm would collide, reorder the lane, or fall outside battle time")
        arms[name] = {"candidate": candidate_id, "expected_effect_frame": target,
                      "request_time": by_id[candidate_id].request["UBExecTimeList"][lane][ordinal - 1]}
    return stage, arms, by_id


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baseline", type=Path)
    for key in ("unit", "ordinal", "cast-frame", "effect-frame", "event-frame"):
        parser.add_argument("--" + key, type=int, required=True)
    parser.add_argument("--gap", type=int, default=1)
    parser.add_argument("--out", type=Path, required=True, help="new directory for independent native requests and manifest")
    args = parser.parse_args(argv)
    try:
        request = _load(args.baseline)
        stage, arms, by_id = bracket(request, args.unit, args.ordinal, args.cast_frame,
                                    args.effect_frame, args.event_frame, args.gap)
        from .__main__ import checksum, write
        manifest = {"baseline_request_sha256": checksum(request), "unit_id": args.unit,
                    "ordinal": args.ordinal, "observed_cast_frame": args.cast_frame,
                    "observed_effect_frame": args.effect_frame, "observed_event_frame": args.event_frame,
                    "arms": arms, "recipe_stage": stage,
                    "verification": "Replay both requests with shared seeds. Check the boss event, effect recipient, "
                                    "amount and actual order. These are proposed timings, not verified observations."}
        args.out.mkdir(parents=True, exist_ok=False)
        for name, arm in arms.items():
            write(args.out / (name + ".json"), by_id[arm["candidate"]].request)
        write(args.out / "manifest.json", manifest)
        print(json.dumps(manifest, ensure_ascii=False, indent=2))
    except (OSError, ValueError) as exc:
        parser.exit(1, f"event_bracket: {exc}\n")


if __name__ == "__main__":
    main()
