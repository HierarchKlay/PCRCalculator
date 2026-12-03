"""Export a region's recruitable character forms and their skill versions from a prepared SQLite master."""

import argparse
from collections import Counter, defaultdict
from contextlib import closing
from datetime import datetime, time
import json
from pathlib import Path
import re
import sqlite3
import tempfile

from .mechanisms import read_db, source


_SLOT = re.compile(r"(?:sp_)?union_burst(?:_evolution)?|(?:main|sp|ex)_skill(?:_evolution|_revolution)?_\d+")
_HASHED = re.compile(r"[a-fA-F0-9]{64}")
_OPTIONAL = ("unit_skill_data_rf", "unit_role_data", "unit_role_type", "unit_talent",
             "hatsune_unlock_unit_condition", "shiori_unlock_unit_condition",
             "unit_unique_equipment", "unique_equipment_data")


def cutoff(value):
    """Interpret dates as inclusive local calendar days in the master data's timezone."""
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        return datetime.combine(datetime.fromisoformat(value).date(), time.max)
    dt = datetime.fromisoformat(value)
    if dt.tzinfo is not None:
        raise ValueError("supply a local --as-of timestamp in the database timezone")
    return dt


def _clean(row):
    return {k: v for k, v in row.items() if not _HASHED.fullmatch(k)}


def _read_rows(con, tables, table, key, *, many=False):
    if table not in tables and table not in _OPTIONAL:
        raise ValueError(f"prepared database lacks required table {table}")
    groups = defaultdict(list)
    if table in tables:
        for row in con.execute(f"SELECT * FROM {table} ORDER BY {key}"):
            groups[row[key]].append(dict(row))
    if many:
        return groups
    if any(len(v) != 1 for v in groups.values()):
        raise ValueError(f"nonunique {table}.{key}")
    return {k: v[0] for k, v in groups.items()}


def _abilities(mapping, rf, skill_data, action_data, unknown, problems):
    result = []
    for slot, sid in sorted(mapping.items()):
        if not sid or slot == "unit_id":
            continue
        if not _SLOT.fullmatch(slot):
            unknown.add(slot)
            continue

        def resolve(effective_id):
            data = skill_data.get(effective_id)
            if data is None:
                problems["skill"].append(effective_id)
                return {}, []
            links = []
            orders = sorted(int(k[7:]) for k in data if re.fullmatch(r"action_\d+", k))
            for order in orders:
                aid = data[f"action_{order}"]
                if not aid:
                    continue
                action = action_data.get(aid)
                if action is None:
                    problems["action"].append(aid)
                links.append({"order": order, "action_id": aid, "depend_action": data.get(f"depend_action_{order}"),
                              "action": _clean(action or {})})
            return _clean(data), links

        base, actions = resolve(sid)
        variants = []
        for row in sorted(rf.get(sid, ()), key=lambda r: r["min_lv"]):
            effective_id = row["rf_skill_id"]
            effective, links = resolve(effective_id)
            variants.append({"slot": slot, "skill_id": sid, "rf_skill_id": effective_id,
                             "min_lv": row["min_lv"], "max_lv": row["max_lv"], "skill": effective, "actions": links})
        result.append({"slot": slot, "skill_id": sid, "skill": base, "actions": actions, "rf_variants": variants})
    return result


def _compile(con, as_of):
    tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    def read(table, key="unit_id", *, many=False):
        return _read_rows(con, tables, table, key, many=many)

    units = read("unit_data")
    unlock = read("unlock_unit_condition")
    events = {table: read(table, many=True) for table in _OPTIONAL if table.endswith("_unlock_unit_condition")}
    event_ids = set().union(*events.values())
    candidates = set(unlock) | event_ids
    if candidates - units.keys():
        raise ValueError("unlock records reference missing units")
    mapping = read("unit_skill_data")
    skills, actions = read("skill_data", "skill_id"), read("skill_action", "action_id")
    rf = read("unit_skill_data_rf", "skill_id", many=True)
    patterns = read("unit_attack_pattern", many=True)
    rarity, ranks = read("unit_rarity", many=True), read("unit_promotion", many=True)
    roles, role_names = read("unit_role_data", many=True), read("unit_role_type", "unit_role_id")
    talents = read("unit_talent", many=True)
    equipment, equip_data = read("unit_unique_equipment", many=True), read("unique_equipment_data", "equipment_id")
    unknown, problems = set(), defaultdict(list)
    included, auxiliary, deferred, unparsed_dates = [], [], [], []
    by_summon = defaultdict(list)
    for uid, raw in sorted(units.items()):
        name = raw.get("unit_name")
        if uid not in candidates:
            auxiliary.append(dict(unit_id=uid, name=name, basis="no_unlock_record",
                                  skill_slots={k: v for k, v in mapping.get(uid, {}).items() if v and _SLOT.fullmatch(k)},
                                  role_data=roles[uid], patterns=patterns[uid]))
            continue
        value = raw.get("start_time")
        try:
            release = datetime.fromisoformat(value.replace("/", "-")) if isinstance(value, str) else None
        except ValueError:
            try:
                release = datetime.strptime(value, "%Y/%m/%d %H:%M:%S")
            except ValueError:
                release = None
        if release is None:
            unparsed_dates.append(dict(unit_id=uid, name=name, start_time=value))
            continue
        if release > as_of:
            deferred.append(dict(unit_id=uid, name=name, start_time=value))
            continue
        declared = _abilities(mapping.get(uid, {}), rf, skills, actions, unknown, problems)
        for skill in declared:
            for variant in [skill, *skill["rf_variants"]]:
                for link in variant["actions"]:
                    if link["action"].get("action_type") == 15:
                        helper = link["action"]["action_detail_2"]
                        by_summon[helper].append(dict(unit_id=uid, slot=skill["slot"], skill_id=skill["skill_id"],
                                                      effective_skill_id=variant.get("rf_skill_id", skill["skill_id"]),
                                                      action_id=link["action_id"]))
        basis = dict(unlock_unit_condition=uid in unlock, event_unlock_tables=[t for t, v in events.items() if uid in v],
                     start_time=value)
        parts = {k: v for k, v in _clean(raw).items() if k not in ("comment", "kana")}
        equipment_rows = [dict(e, equipment_name=equip_data.get(e["equip_id"], {}).get("equipment_name", ""))
                          for e in sorted(equipment[uid], key=lambda r: r["equip_slot"])]
        role_rows = [dict(r, role_name=role_names.get(r["unit_role_id"], {}).get("unit_role_name")) for r in roles[uid]]
        included.append(dict(unit_id=uid, name=name, roster_basis=basis, unit=parts, talents=talents[uid],
                             roles=role_rows, rarities=sorted(r["rarity"] for r in rarity[uid]),
                             max_rank=max((r["promotion_level"] for r in ranks[uid]), default=None),
                             equipment=equipment_rows, patterns=patterns[uid], skills=declared))

    direct = [s for u in included for s in u["skills"]]
    upgrades = [v for s in direct for v in s["rf_variants"]]
    base_actions = [a for s in direct for a in s["actions"]]
    upgrade_actions = [a for v in upgrades for a in v["actions"]]
    summon_problems = defaultdict(list)
    summons = []
    for uid, refs in sorted(by_summon.items()):
        body = _abilities(mapping.get(uid, {}), rf, skills, actions, unknown, summon_problems)
        summons.append(dict(unit_id=uid, name=units.get(uid, {}).get("unit_name"), referenced_by=refs, skills=body,
                            patterns=patterns[uid]))
    coverage = dict(unit_data_rows=len(units), unlock_rows=len(unlock), included=len(included),
                    excluded_unit_data=len(units)-len(included), future=deferred, unparsed_start_times=unparsed_dates,
                    event_only_unlocks=sorted(event_ids-set(unlock)), missing_optional_tables=sorted(set(_OPTIONAL)-tables),
                    skill_slots=len(direct), unique_skill_ids=len({s["skill_id"] for s in direct}),
                    action_slots=len(base_actions), unique_action_ids=len({a["action_id"] for a in base_actions}),
                    rf_variant_slots=len(upgrades), rf_distinct_skills=len({v["rf_skill_id"] for v in upgrades}),
                    rf_action_slots=len(upgrade_actions), rf_unique_action_ids=len({a["action_id"] for a in upgrade_actions}),
                    missing_skill_references=sorted(set(problems["skill"])), missing_action_references=sorted(set(problems["action"])),
                    units_without_skill_refs=[u["unit_id"] for u in included if not u["skills"]],
                    units_without_patterns=[u["unit_id"] for u in included if not u["patterns"]],
                    distinct_slots=sorted({s["slot"] for s in direct}), ignored_non_slot_columns=sorted(unknown),
                    action_type_observations=dict(sorted(Counter(a["action"]["action_type"] for a in base_actions if a["action"]).items())),
                    database_role_labels={k: v["unit_role_name"] for k, v in role_names.items()},
                    direct_summoners=len({r["unit_id"] for refs in by_summon.values() for r in refs}),
                    direct_summons=len(summons), summons_missing_skill_map=[u["unit_id"] for u in summons if not u["skills"]],
                    missing_summon_references={k: sorted(set(v)) for k, v in summon_problems.items() if v})
    return included, auxiliary, summons, coverage


def export(database, out, as_of, prefix="roster", version=None):
    """Read an immutable prepared master and write one inventory into a new directory."""
    if not re.fullmatch(r"[A-Za-z][0-9A-Za-z_-]{0,63}", prefix):
        raise ValueError("prefix must start with a letter and contain only ASCII letters, digits, underscores or hyphens")
    if not database.is_file():
        raise ValueError("database must be an existing file")
    if out.exists() or out.is_symlink():
        raise ValueError("output directory must be new")
    day = cutoff(as_of)
    with closing(read_db(database)) as con:
        con.execute("BEGIN")
        if con.execute("PRAGMA quick_check").fetchone()[0] != "ok":
            raise ValueError("SQLite quick_check failed")
        included, auxiliary, summons, facts = _compile(con, day)
    facts.update(version=version, database_file=database.name, snapshot_sha256=source(database)["sha256"],
                 as_of=day.isoformat(), sqlite_quick_check="ok")
    # Stage everything before claiming the destination. Concurrent exporters cannot replace an existing run.
    with tempfile.TemporaryDirectory(dir=out.parent) as tmp:
        stage = Path(tmp)
        for kind, records in (("units", included), ("auxiliary", auxiliary)):
            with (stage/f"{prefix}_{kind}.jsonl").open("w", encoding="utf8") as stream:
                for row in records:
                    stream.write(json.dumps(row, ensure_ascii=False, separators=(",", ":"), allow_nan=False) + "\n")
        for kind, body in (("summon_skills", summons), ("coverage", facts)):
            (stage/f"{prefix}_{kind}.json").write_text(json.dumps(body, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
                                                      encoding="utf8")
        out.mkdir()
        committed = []
        try:
            for name in sorted(stage.iterdir()):
                target = out/name.name
                name.rename(target)
                committed.append(target)
        except OSError:
            for target in committed:
                target.unlink()
            out.rmdir()
            raise
    return facts


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database", type=Path)
    parser.add_argument("--as-of", required=True, help="local date (inclusive) or local ISO timestamp")
    parser.add_argument("--prefix", default="roster")
    parser.add_argument("--version", help="resource version verified by the caller")
    parser.add_argument("--out", type=Path, required=True, help="new directory under an existing parent")
    args = parser.parse_args(argv)
    try:
        result = export(args.database, args.out, args.as_of, args.prefix, args.version)
    except (ValueError, KeyError, OSError, sqlite3.Error) as exc:
        parser.exit(1, f"character_inventory: {exc}\n")
    print(json.dumps({k: result[k] for k in ("included", "skill_slots", "rf_variant_slots", "action_slots")}))


if __name__ == "__main__":
    main()
