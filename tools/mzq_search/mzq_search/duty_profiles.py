"""Turn build-specific MZQ actions into provider checks for roster search."""
import argparse
import json
from pathlib import Path

from .character_roles import alternatives
from .duty_feedback import validate_duties


def _ready_ids(skills):
    ids = set()
    for skill in skills:
        refunds = {a["detail"][0] for a in skill["actions"] if a["action_type"] == 133}
        for e in skill["effects"]:
            if (e.get("kind") == "TP" and e.get("direction") == "up"
                    and e.get("target_side") in ("ally", "both") and e.get("delivery") != "regeneration"
                    and e.get("base_magnitude", 0) > 0
                    and refunds.isdisjoint([e["action_id"], *e.get("depends_on_action_ids", [])])):
                ids.add(skill["skill_id"])
    return sorted(ids)


def make_duty(profiles, kind, target, by_frame, *, from_frame=0, min_count=1,
              part=None, providers=(), enemies=(), cards=None, instead_of=None, limit=3):
    """Use the active skill variants from the account profile; keep only attributable events."""
    if profiles.get("schema") != 1 or not isinstance(profiles.get("units"), dict):
        raise ValueError("expected an account profile produced by mzq_search.mechanisms")
    if kind not in ("tp-ready", "field-hit") or type(target) is not int or target <= 0:
        raise ValueError("choose a duty and a positive target unit ID")
    if kind == "tp-ready" and (part is not None or str(target) not in profiles["units"]):
        raise ValueError("tp-ready needs a player recipient in the account profile and no part")
    if kind == "field-hit" and (type(part) is not int or part < -1):
        raise ValueError("field-hit needs a target part (-1 for an unsegmented target)")
    if (cards is None) != (instead_of is None) or (providers and cards is not None):
        raise ValueError("use --cards and --instead-of together, or use explicit providers")
    if type(limit) is not int or limit < 1:
        raise ValueError("limit must be positive")
    if len(set(providers)) != len(providers):
        raise ValueError("provider IDs must be distinct")
    if not providers:
        providers = sorted(int(uid) for uid in profiles["units"])
        strict = False
    else:
        strict = True
    rules = []
    for uid in providers:
        unit = profiles["units"].get(str(uid))
        if not isinstance(unit, dict) or not isinstance(unit.get("skills"), list):
            raise ValueError(f"missing skill profile for {uid}")
        skills = unit["skills"]
        if kind == "tp-ready":
            ids = _ready_ids(skills) if uid != target else []
            event = dict(kind="tp", skill_ids=ids, tp_type="BY_CHANGE_ENERGY",
                         crossed_ready=True, min_applied=1)
        else:
            ids = sorted({a["action_id"] for s in skills for a in s["actions"] if a["action_type"] == 36})
            event = dict(kind="hit", action_ids=ids, part=part)
        if not ids:
            if strict:
                raise ValueError(f"{uid} has no qualifying active skill in this profile for {kind}")
            continue
        event.update(source_unit_id=uid, target_unit_id=target)
        rules.append(dict(unit=uid, check=dict(event=event, from_frame=from_frame, by_frame=by_frame,
                                                min_count=min_count)))
    if not rules:
        raise ValueError("no eligible providers in the supplied account skill profile")
    if cards is not None:
        if not isinstance(cards, dict) or cards.get("schema") != 1 or not isinstance(cards.get("units"), dict):
            raise ValueError("expected a character_roles catalog")
        eligible = {row["unit"]: row for row in rules}
        units = cards["units"]
        role = "ally_tp" if kind == "tp-ready" else "attack_field"
        if instead_of not in eligible or role not in units.get(str(instead_of), {}).get("roles", {}):
            raise ValueError("the proposed incumbent needs this role in both the catalog and the account profile")
        pool = [units[str(u)] for u in eligible if str(u) in units]
        ranked = alternatives(cards, instead_of, role, limit, candidates=pool)
        rules = [eligible[instead_of], *(eligible[c["unit_id"]] for c in ranked)]
    duty = dict(name=f"{kind}-{target}-{from_frame}-{by_frame}", providers=rules)
    if kind == "tp-ready":
        duty["requires"] = [target]
    scope = list(enemies)
    if kind == "field-hit" and target not in scope:
        scope.append(target)
    if scope:
        duty["enemy_ids"] = scope
    result = dict(schema=1, duties=[duty])
    validate_duties(result)
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("profiles", type=Path)
    parser.add_argument("kind", choices=("tp-ready", "field-hit"))
    parser.add_argument("--target", type=int, required=True, help="ally recipient or recorded enemy ID")
    parser.add_argument("--by-frame", type=int, required=True)
    parser.add_argument("--from-frame", type=int, default=0)
    parser.add_argument("--min-count", type=int, default=1)
    parser.add_argument("--part", type=int, help="required for field-hit")
    parser.add_argument("--provider", type=int, action="append", default=[],
                        help="restrict to this account unit, repeat for a shortlist")
    parser.add_argument("--cards", type=Path, help="character_roles catalog to rank eligible providers")
    parser.add_argument("--instead-of", type=int, help="incumbent whose substitutes should be tested")
    parser.add_argument("--limit", type=int, default=3, help="maximum alternatives to the incumbent")
    parser.add_argument("--enemy", type=int, action="append", default=[])
    parser.add_argument("--out", type=Path, help="create a new config file, defaults to stdout")
    args = parser.parse_args(argv)
    try:
        profiles = json.loads(args.profiles.read_text(encoding="utf-8-sig"))
        if not isinstance(profiles, dict):
            raise ValueError("expected an account profile object")
        cards = json.loads(args.cards.read_text(encoding="utf-8-sig")) if args.cards else None
        result = make_duty(profiles, args.kind, args.target, args.by_frame, from_frame=args.from_frame,
                           min_count=args.min_count, part=args.part, providers=args.provider, enemies=args.enemy,
                           cards=cards, instead_of=args.instead_of, limit=args.limit)
        payload = json.dumps(result, indent=2, ensure_ascii=False, allow_nan=False)
        if args.out is None:
            print(payload)
        else:
            with args.out.open("x", encoding="utf-8") as out:
                out.write(payload + "\n")
    except (ValueError, OSError, KeyError) as exc:
        parser.exit(1, f"duty_profiles: {exc}\n")


if __name__ == "__main__":
    main()
