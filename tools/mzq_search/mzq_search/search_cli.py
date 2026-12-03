"""CLI for recipe-free search, separate from the existing plan/run recipe commands."""

import argparse
import json
from pathlib import Path

from . import __version__
from .optimize import optimize, fingerprint
from .search_sim import Simulations


def add_parser(sub):
    p = sub.add_parser(
        "optimize", help="search a baseline, a fixed team, a roster neighborhood or a pool"
    )
    p.add_argument("scenario", choices=["improve", "construct", "neighbors", "pool"])
    p.add_argument("template", help="single battle request JSON, or a one-entry array")
    p.add_argument("--pool", help="JSON array of fully specified player objects for roster search")
    p.add_argument(
        "--cohorts", help="optional JSON array of unit-ID groups for stratified roster sampling"
    )
    p.add_argument(
        "--genesis",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="search partial SET and scripted UB release policies in cold modes",
    )
    p.add_argument(
        "--inner-budget",
        type=int,
        default=0,
        help="reserve this many simulations for each of up to two finalists to build an axis from scratch",
    )
    p.add_argument(
        "--mechanisms", help="JSON profiles generated from the game database for this party pool"
    )
    p.add_argument(
        "--party-frameworks", help="private role, candidate and partner catalog for pool or neighbors search"
    )
    p.add_argument("--duty-checks", help="private per-provider replay checks for roster repair")
    p.add_argument("--boss-tag", action="append", default=[], help="verified encounter feature (repeatable)")
    p.add_argument(
        "--survival-starts",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="use a survival-first cold initialization with a late-loss alternative",
    )
    p.add_argument(
        "--cold-polish",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="refine a constructed axis with the same neighborhood used for supplied axes",
    )
    p.add_argument(
        "--preserve-actions",
        action="store_true",
        help="try completing interrupted regular skills during survival-first initialization",
    )
    p.add_argument("--expert-model", help="private demonstration model for fixed-team cold construction")
    p.add_argument("--joint-windows", action="store_true", help="transfer coordinated UB windows or whole tracks from the expert model during refinement")
    p.add_argument(
        "--field-deadline", action="store_true",
        help="advance manual UBs when an observed periodic attack field could land another tick before timeout",
    )
    p.add_argument("--lock", type=int, action="append", default=[], help="required unitId (repeatable)")
    p.add_argument(
        "--exclude", type=int, action="append", default=[], help="excluded unitId (repeatable)"
    )
    p.add_argument(
        "--swaps",
        type=int,
        default=None,
        help="maximum changes from reference in neighbors mode (default 1)",
    )
    for name, default in dict(
        budget=240,
        teams=10,
        width=4,
        rounds=4,
        moves=16,
        confirm=3,
        holdout=16,
        search_seed=20261202,
        batch_size=6,
    ).items():
        p.add_argument("--" + name.replace("_", "-"), type=int, default=default)
    p.add_argument("--endpoint", default="http://127.0.0.1:8080")
    p.add_argument("--engine-label", default="unspecified")
    p.add_argument("--out", required=True)


def run(args):
    if args.swaps is not None and args.scenario != "neighbors":
        raise ValueError("--swaps applies only to neighbors")
    base = json.loads(Path(args.template).read_text(encoding="utf-8-sig"))
    if isinstance(base, list) and len(base) == 1:
        base = base[0]
    pool = json.loads(Path(args.pool).read_text(encoding="utf-8-sig")) if args.pool else None
    cohorts = json.loads(Path(args.cohorts).read_text(encoding="utf-8-sig")) if args.cohorts else []
    if not isinstance(cohorts, list):
        raise ValueError("cohorts must be an array of unit-ID arrays")
    profiles = (
        json.loads(Path(args.mechanisms).read_text(encoding="utf-8-sig")) if args.mechanisms else None
    )
    frameworks = (
        json.loads(Path(args.party_frameworks).read_text(encoding="utf-8-sig"))
        if args.party_frameworks else None
    )
    duties = json.loads(Path(args.duty_checks).read_text(encoding="utf-8-sig")) if args.duty_checks else None
    if args.duty_checks and not isinstance(duties, dict):
        raise ValueError("duty-checks requires a catalog object")
    if args.party_frameworks and not isinstance(frameworks, dict):
        raise ValueError("party-frameworks requires a catalog object")
    expert_model = (
        json.loads(Path(args.expert_model).read_text(encoding="utf-8-sig"))
        if args.expert_model
        else None
    )
    if args.expert_model and expert_model is None:
        raise ValueError("expert model must be a nonempty JSON array of demonstrations")
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=False)

    def save(**files):
        for name, payload in files.items():
            tmp = out / (name + ".tmp")
            tmp.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
                encoding="utf8",
            )
            tmp.replace(out / (name + ".json"))

    sim = Simulations(args.endpoint, args.budget, args.batch_size)
    settings = {
        k: getattr(args, k)
        for k in ("teams", "width", "rounds", "moves", "confirm", "holdout", "search_seed")
    }
    context = dict(
        version=__version__,
        scenario=args.scenario,
        engine=args.engine_label,
        settings=settings,
        template_sha256=fingerprint(base),
        pool_sha256=fingerprint(pool),
        budget=args.budget,
        locked=args.lock,
        excluded=args.exclude,
        max_swaps=args.swaps,
        cohorts_sha256=fingerprint(cohorts),
        genesis=args.genesis,
        survival_starts=args.survival_starts,
        preserve_actions=args.preserve_actions,
        cold_polish=args.cold_polish,
        mechanism_profiles_sha256=fingerprint(profiles) if profiles is not None else None,
        inner_budget=args.inner_budget,
    )
    if duties is not None:
        context["duty_checks_sha256"] = fingerprint(duties)
    if frameworks is not None:
        context["party_frameworks_sha256"] = fingerprint(frameworks)
        context["boss_tags"] = sorted(set(args.boss_tag))
    if expert_model is not None:
        context["expert_model_sha256"] = fingerprint(expert_model)
    if args.joint_windows:
        context["joint_windows"] = True
    if args.field_deadline:
        context["field_deadline"] = True
    save(report={**context, "status": "running"})
    try:
        result = optimize(
            base,
            args.scenario,
            sim,
            pool=pool,
            locked=args.lock,
            excluded=args.exclude,
            swaps=1 if args.swaps is None else args.swaps,
            cohorts=cohorts,
            genesis=args.genesis,
            survival_starts=args.survival_starts,
            preserve_actions=args.preserve_actions,
            mechanisms=profiles,
            party_frameworks=frameworks,
            duty_checks=duties,
            boss_tags=args.boss_tag,
            expert_model=expert_model,
            joint_windows=args.joint_windows,
            field_deadline=args.field_deadline,
            cold_polish=args.cold_polish,
            inner_budget=args.inner_budget,
            checkpoint=save,
            **settings,
        )
    except (KeyError, ValueError, OSError, RuntimeError) as exc:
        save(report={**context, "status": "incomplete", "simulations": sim.used, "error": str(exc)})
        raise
    save(report={**context, **result})
    print(
        json.dumps(
            {
                "simulations": sim.used,
                "screened_teams": result["screened_teams"],
                **{k: v for k, v in result["holdout"].items() if k != "paired"},
            },
            ensure_ascii=False,
        )
    )
