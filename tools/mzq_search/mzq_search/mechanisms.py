"""Read build-specific character mechanisms from MZQ's prepared SQLite masters."""
import argparse
import hashlib
import json
import math
import sqlite3
import sys
from contextlib import ExitStack, closing
from pathlib import Path

# UnitCtrl.BuffParamKind and BuffDebuffAction.GetChangeParamKind
STATS = dict(enumerate((
    "ATK DEF MAGIC_STR MAGIC_DEF DODGE PHYSICAL_CRITICAL MAGIC_CRITICAL ENERGY_RECOVER_RATE "
    "LIFE_STEAL MOVE_SPEED PHYSICAL_CRITICAL_DAMAGE_RATE MAGIC_CRITICAL_DAMAGE_RATE ACCURACY "
    "RECEIVE_CRITICAL_DAMAGE_RATE RECEIVE_PHYSICAL_AND_MAGIC_DAMAGE_PERCENT "
    "RECEIVE_PHYSICAL_DAMAGE_PERCENT RECEIVE_MAGIC_DAMAGE_PERCENT PHYSICAL_DAMAGE_UP_PERCENT "
    "MAGIC_DAMAGE_UP_PERCENT"
).split(), 1))
CONTROLS = dict(enumerate((
    "SLOW HASTE CONTROL_PARALYSIS CONTROL_FREEZE CONTROL_BIND CONTROL_SLEEP CONTROL_STUN "
    "CONTROL_PETRIFY CONTROL_DETAIN CONTROL_FAINT CONTROL_PAUSE CONTROL_NPC_STUN "
    "CONTROL_CRYSTALIZE CONTROL_STUN2 CONTROL_BIND"
).split(), 1))
MODES = {1: "fixed", 2: "percent", 3: "current_percent"}
BARRIERS = {1: "physical", 2: "magic", 3: "absorb_physical", 4: "absorb_magic",
            5: "both", 6: "absorb_both"}


def selected_slots(row, build):
    """Mirror UB/star and attack-pattern evolution choices. SP uses character level."""
    levels = build["skillLevel"]
    if len(levels) != 4:
        raise ValueError("skillLevel must specify UB, skill 1, skill 2 and EX")
    equipped = {1: build["uniqueEqLv"] > 0, 2: build["uniqueEq2Lv"] >= 0}
    plus = {1: build.get("uniqueEqPlus", False), 2: build.get("uniqueEq2Plus", False)}
    selected = []

    def add(slot, column, level, variant="base", conditional=False):
        if row.get(column) and level > 0:
            selected.append((slot, column, int(row[column]), level, variant, conditional))

    ub6 = build["rarity"] == 6 and row.get("union_burst_evolution")
    add("union_burst", "union_burst_evolution" if ub6 else "union_burst",
        levels[0], "rarity" if ub6 else "base")
    for family, size in (("main_skill", 2), ("sp_skill", 5)):
        for i in range(1, size + 1):
            slot = f"{family}_{i}"
            if not row.get(slot):
                continue
            variant, col = "base", slot
            for suffix, enabled in (("evolution", equipped), ("revolution", plus)):
                key = f"{family}_{suffix}_{i}"
                if enabled.get(i) and levels[i] > 0 and row.get(key) and row.get(f"main_skill_{suffix}_{i}"):
                    col = key
                    variant = f"ue{i}" if suffix == "evolution" else f"ue{i}_plus"
            special = family == "sp_skill"
            level = build["level"] if special else levels[i]
            if not special and variant == "base" and build["rank"] < (2 if i == 1 else 4):
                level = 0
            add(slot, col, level, variant, special)
    add("sp_union_burst", "sp_union_burst", build["level"], conditional=True)
    ex5 = build["rarity"] >= 5 and row.get("ex_skill_evolution_1")
    add("ex_skill_1", "ex_skill_evolution_1" if ex5 else "ex_skill_1",
        levels[3] if build["rank"] >= 7 else 0, "rarity" if ex5 else "base")
    return selected


def decode_effect(a, level):
    """Nominal parameters before trigger branches, target resistance, seals and enhancements."""
    typ, d1, d2 = (a[x] for x in ("action_type", "action_detail_1", "action_detail_2"))
    v1, v2, v3, v4, v5, v6, v7 = (a[f"action_value_{i}"] for i in range(1, 8))
    side = {1: "enemy", 2: "ally", 3: "both"}.get(a["target_assignment"], "unknown")
    if side == "ally" and a["target_type"] == 7:
        side = "self"
    e = {k: a[k] for k in ("action_id", "action_type", "target_type", "target_count",
                            "target_range", "target_number", "target_assignment", "target_area")}
    e.update(target_side=side, direction="apply")
    if typ in (10, 38):
        stat = {1: "MAX_HP", 200: "BUFF_ENHANCE", 210: "DEBUFF_ENHANCE"}.get(
            d1, STATS.get((d1 % 1000) // 10))
        if not stat:
            return None
        down = d1 % 10 == 1
        if typ == 38:
            # Target selection centers the field; recipients come from FieldTargetType.
            e.update(target_side="enemy" if down else "ally", field_radius=v5,
                     base_magnitude=v1 + level * v2, duration_seconds=v3 + level * v4,
                     magnitude_mode=MODES.get(d2, "unknown"), talent_filter_id=a["action_value_7"])
        else:
            e.update(base_magnitude=v2 + level * v3, duration_seconds=v4 + level * v5,
                     magnitude_mode=MODES.get(v1, "unknown"))
        e.update(kind=stat, direction="down" if down else "up")
    elif typ == 8 and d1 in CONTROLS:
        e.update(kind=CONTROLS[d1], duration_seconds=v3 + level * v4)
    elif typ == 6 and d1 in BARRIERS:
        e.update(kind="BARRIER", barrier_type=BARRIERS[d1], base_magnitude=v1 + level * v2,
                 magnitude_mode="fixed", duration_seconds=v3 + level * v4)
    elif typ == 16 and d1 in (1, 2, 3, 4):
        e.update(kind="TP", direction="up" if d1 in (1, 4) else "down",
                 magnitude_mode="set_percent_of_current" if d1 == 3 else "fixed",
                 base_magnitude=v1 + math.ceil(level * v2))
    elif typ == 1 and d1 in (1, 2, 3) and any((v1, v2, v3)):
        # A database row can be an unused prefab action. In particular, Fallen Precia's
        # magical placeholders explicitly describe physical damage. Leave conflicts in raw actions.
        opposite = ("物理ダメージ", "物理伤害", "物理傷害") if d1 == 2 else ("魔法ダメージ", "魔法伤害", "魔法傷害")
        if any(word in (a.get("description") or "") for word in opposite):
            return None
        e["kind"] = "DAMAGE_PHYSICAL" if d1 in (1, 3) else "DAMAGE_MAGIC"
    elif typ == 4 and v1 in (1, 2):
        e.update(kind="HEAL", delivery="direct", base_magnitude=v2 + level * v3,
                 magnitude_mode="target_max_hp_percent" if v1 == 2 else "flat_plus_stat")
        if v1 == 1:
            e.update(stat="ATK" if d1 == 1 else "MAGIC_STR", coefficient=v4 + level * v5)
    elif typ == 37:
        e.update(kind="HEAL", delivery="field", target_side="ally", field_radius=v7,
                 duration_seconds=v5 + level * v6, base_magnitude=v1 + level * v2,
                 magnitude_mode="flat_plus_stat", stat="ATK" if d1 % 2 else "MAGIC_STR",
                 coefficient=v3 + level * v4, repeat=d1 > 2)
    elif typ == 48 and d2 in (1, 2, 3, 4):
        hp = d2 in (1, 3)
        e.update(kind="HEAL" if hp else "TP", direction="apply" if hp else "up",
                 delivery="regeneration", tick_seconds=1, duration_seconds=v5 + level * v6,
                 base_magnitude=v1 + level * v2, magnitude_mode="flat_plus_stat" if hp else "fixed")
        if hp:
            e.update(stat="ATK" if d1 == 1 else "MAGIC_STR", coefficient=v3 + level * v4)
    elif typ == 90 and 1 <= d1 <= 7:
        # Applied as initial stats by GetEXSkillApplyedValue, independent of in-battle buff windows.
        stat = ("MAX_HP", "ATK", "DEF", "MAGIC_STR", "MAGIC_DEF", "PHYSICAL_CRITICAL", "MAGIC_CRITICAL")[d1 - 1]
        e.update(kind="BASE_" + stat, direction="up", target_side="self",
                 base_magnitude=v2 + level * v3, magnitude_mode="fixed", delivery="passive")
    elif typ == 20:
        e.update(kind="TAUNT", duration_seconds=v1 + level * v2)
    elif typ == 21 and d1 == 2:
        e.update(kind="PHYSICAL_EVASION", duration_seconds=v1 + level * v2)
    elif typ == 13 and d1 in (0, 1):
        e.update(kind="CONTROL_SILENCE" if d1 == 0 else "CONTROL_UB_SILENCE",
                 duration_seconds=v1 + level * v2, base_hit_parameter=v3 + level * v4)
    elif typ == 46 and d1 in (1, 2, 3):
        e.update(kind="DAMAGE_HP_RATIO", base_magnitude=v1 + level * v2,
                 magnitude_mode={1: "target_max_hp_percent", 2: "target_current_hp_percent",
                                 3: "target_start_max_hp_percent"}[d1],
                 ignores_defense=True, damage_type_code=d2)
        if v3:
            e["damage_cap"] = v3
    elif typ == 35:
        e.update(kind="SEAL", seal_id=int(v2), stack_delta=int(v4), max_stacks=int(v1),
                 duration_seconds=v3)
    elif typ == 9:
        e.update(kind="DAMAGE_OVER_TIME", subtype=d1, duration_seconds=v3 + level * v4)
    else:
        return None
    return e


def single(conn, table, key, value):
    row = conn.execute(f"SELECT * FROM {table} WHERE {key}=?", (value,)).fetchone()
    return dict(row) if row else {}


def read_db(path):
    con = sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    return con


def source(path):
    path = Path(path)
    with path.open("rb") as stream:
        digest = hashlib.sha256()
        for block in iter(lambda: stream.read(1 << 20), b""):
            digest.update(block)
    return {"filename": path.name, "sha256": digest.hexdigest()}


def labels(row, translated, *keys):
    return {key: translated.get(key) or row.get(key) or "" for key in keys}


def read_skill(con, translations, slot, column, skill_id, level, variant, conditional, rf):
    # UnitActionController uses the highest min_lv reached and retains the original runtime SkillId.
    replacement = rf.execute("SELECT * FROM unit_skill_data_rf WHERE skill_id=? AND min_lv<=? "
                             "ORDER BY min_lv DESC LIMIT 1", (skill_id, level)).fetchone()
    if replacement:
        replacement = dict(replacement)
    effective_id = replacement["rf_skill_id"] if replacement else skill_id
    data = single(con, "skill_data", "skill_id", effective_id)
    if not data:
        raise ValueError(f"missing skill_data {effective_id} (slot {column})")
    localized = single(translations, "skill_data", "skill_id", effective_id)
    skill = dict(slot=slot, column=column, variant=variant, skill_id=skill_id, level=level,
                 data_skill_id=effective_id, conditional=conditional, cast_time=data["skill_cast_time"],
                 skill_area_width=data["skill_area_width"],
                 **labels(data, localized, "name", "description"), actions=[], effects=[])
    if replacement:
        skill["level_replacement"] = replacement
    for i in range(1, 21):
        aid = data.get(f"action_{i}", 0)
        if not aid:
            continue
        a = single(con, "skill_action", "action_id", aid)
        if not a:
            raise ValueError(f"missing skill_action {aid} in {effective_id}")
        raw = {key: a[key] for key in ("action_id", "action_type", "target_type", "target_count",
                                        "target_range", "target_area", "target_assignment", "target_number")}
        raw.update(index=i, depends_on=data.get(f"depend_action_{i}", 0),
                   detail=[a[f"action_detail_{j}"] for j in range(1, 4)],
                   values=[a[f"action_value_{j}"] for j in range(1, 8)],
                   **labels(a, single(translations, "skill_action", "action_id", aid), "description"))
        skill["actions"].append(raw)
        effect = decode_effect(a, level)
        if effect:
            skill["effects"].append(effect)
    by_id = {a["action_id"]: a for a in skill["actions"]}
    for effect in skill["effects"]:
        aid = effect["action_id"]
        ancestors = []
        parent = by_id[aid]["depends_on"]
        while parent in by_id and parent != aid and parent not in ancestors:
            ancestors.append(parent)
            parent = by_id[parent]["depends_on"]
        if ancestors:
            effect["depends_on_action_ids"] = ancestors
        modifiers = [a["action_id"] for a in skill["actions"]
                     if a["action_type"] in (26, 27, 74, 107, 127) and a["detail"][0] == aid]
        if modifiers:
            effect["modifier_action_ids"] = modifiers
        lineage = {aid, *ancestors}
        guards = [a["action_id"] for a in skill["actions"]
                  if a["action_type"] in (23, 28, 43, 53)
                  and (a["action_id"] in ancestors or lineage.intersection(a["detail"][1:]))]
        if guards:
            effect["guard_action_ids"] = guards
    return skill


def unit_profile(con, local, regional, cn, build):
    uid = build["unitId"]
    # In MZQ's mixed character/region configuration, CN has explicit overrides for these IDs.
    cn_unit = uid // 10000 == 17 or uid == 105701
    units = cn if cn_unit else con
    skills = cn if uid // 10000 == 17 else con
    progression = cn if uid // 10000 == 17 else regional
    meta = single(units, "unit_data", "unit_id", uid)
    row = single(units, "unit_skill_data", "unit_id", uid)
    if not meta or not row:
        raise ValueError(f"missing unit or skill mapping for {uid}")
    if ((build.get("uniqueEqPlus") and "main_skill_revolution_1" not in row) or
            (build.get("uniqueEq2Plus") and "main_skill_revolution_2" not in row)):
        raise ValueError(f"{uid}: prepared database lacks requested unique-equipment revolution columns")
    name = labels(meta, single(local, "unit_data", "unit_id", uid), "unit_name")["unit_name"]
    patterns = []
    for p in skills.execute("SELECT * FROM unit_attack_pattern WHERE unit_id=? ORDER BY pattern_id", (uid,)):
        raw = [p[f"atk_pattern_{i}"] for i in range(1, p["loop_end"] + 1)]
        patterns.append(dict(pattern_id=p["pattern_id"], loop_start=p["loop_start"], loop_end=p["loop_end"],
                             opening=raw[:p["loop_start"] - 1], loop=raw[p["loop_start"] - 1:]))
    equipment = []
    for r in progression.execute("SELECT * FROM unit_unique_equipment WHERE unit_id=? ORDER BY equip_slot", (uid,)):
        eid, slot = r["equip_id"], r["equip_slot"]
        raw = single(progression, "unique_equipment_data", "equipment_id", eid)
        named = single(local, "unique_equipment_data", "equipment_id", eid)
        lv = build["uniqueEqLv" if slot == 1 else "uniqueEq2Lv"]
        equipment.append(dict(slot=slot, equip_id=eid, equipped=lv > 0 if slot == 1 else lv >= 0,
                              level=lv, **labels(raw, named, "equipment_name")))
    talents = [r["talent_id"] for r in units.execute("SELECT talent_id FROM unit_talent WHERE unit_id=? ORDER BY setting_id", (uid,))]
    role = single(skills, "unit_role_data", "unit_id", uid)
    return dict(unit_id=uid, name=name, role_id=role.get("unit_role_id"), talent_id=talents[0] if talents else None, talent_ids=talents,
                build={k: build[k] for k in ("level", "rarity", "rank", "skillLevel", "uniqueEqLv", "uniqueEq2Lv",
                                             "uniqueEqPlus", "uniqueEq2Plus") if k in build},
                search_area_width=meta["search_area_width"], normal_attack_type=meta["atk_type"],
                normal_attack_cast_time=meta["normal_atk_cast_time"], patterns=patterns,
                unique_equipment=equipment, skills=[read_skill(skills, local, *entry, progression)
                                                    for entry in selected_slots(row, build)])


def build_profiles(database, pool, labels_db=None, regional_db=None, cn_db=None):
    """database is mgrCharacter; regional_db is the selected region's master (defaults to character)."""
    with ExitStack() as stack:
        con = stack.enter_context(closing(read_db(database)))
        local = stack.enter_context(closing(read_db(labels_db))) if labels_db else con
        regional = stack.enter_context(closing(read_db(regional_db))) if regional_db else con
        cn = stack.enter_context(closing(read_db(cn_db))) if cn_db else regional
        units = {}
        for player in pool:
            key = str(player["unitId"])
            if key in units:
                raise ValueError(f"duplicate unit {key} in build pool")
            units[key] = unit_profile(con, local, regional, cn, player)
    return dict(schema=1, source=dict(character=source(database),
                                      regional=source(regional_db or database),
                                      cn_overrides=source(cn_db or regional_db or database),
                                      labels=source(labels_db or database)), units=units)


def query_profiles(profiles, kind, direction=None, side=None, min_targets=None, min_duration=None):
    """Yield inspectable action matches. A DB target count is a selection limit, not achieved coverage."""
    if profiles.get("schema") != 1:
        raise ValueError("expected a schema 1 mechanism profile")
    if min_targets is not None and min_targets < 1:
        raise ValueError("min-targets must be at least one")
    if min_duration is not None and (not math.isfinite(min_duration) or min_duration < 0):
        raise ValueError("min-duration must be finite and nonnegative")
    for unit in profiles["units"].values():
        for skill in unit["skills"]:
            for effect in skill["effects"]:
                if effect["kind"] != kind.upper():
                    continue
                if (direction and effect["direction"] != direction) or (side and effect["target_side"] != side):
                    continue
                if min_targets is not None:
                    # A field's recipient count depends on geometry; target_count selects only its center.
                    if (min_targets > 1 and "field_radius" in effect) or effect["target_count"] < min_targets:
                        continue
                if min_duration is not None and effect.get("duration_seconds", -1) < min_duration:
                    continue
                action_ids = {effect["action_id"], *effect.get("modifier_action_ids", ()),
                              *effect.get("guard_action_ids", ()), *effect.get("depends_on_action_ids", ())}
                yield dict(unit_id=unit["unit_id"], unit_name=unit["name"], slot=skill["slot"],
                           variant=skill["variant"], skill_id=skill["skill_id"], data_skill_id=skill["data_skill_id"],
                           skill_name=skill["name"], skill_description=skill["description"],
                           conditional_slot=skill["conditional"], **effect,
                           related_actions=[a for a in skill["actions"] if a["action_id"] in action_ids])


def run_query(argv):
    parser = argparse.ArgumentParser(description="Search extracted skill actions by mechanism and target selector")
    parser.add_argument("profiles", type=Path)
    parser.add_argument("--kind", required=True, help="e.g. ATK, DEF, TP, HEAL, CONTROL_BIND")
    parser.add_argument("--direction", choices=("up", "down", "apply"))
    parser.add_argument("--target-side", choices=("self", "ally", "enemy", "both", "unknown"))
    parser.add_argument("--min-targets", type=int, help="minimum raw selector count; excludes uncertain field counts")
    parser.add_argument("--min-duration", type=float, help="minimum nominal duration in seconds")
    args = parser.parse_args(argv)
    profiles = json.loads(args.profiles.read_text(encoding="utf-8-sig"))
    result = query_profiles(profiles, args.kind, args.direction, args.target_side, args.min_targets, args.min_duration)
    print(json.dumps(list(result), ensure_ascii=False, indent=2))


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["query"]:
        return run_query(argv[1:])
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database", type=Path, help="prepared mgrCharacter database")
    parser.add_argument("pool", type=Path, help="JSON list of player builds")
    parser.add_argument("-o", "--output", type=Path, required=True)
    parser.add_argument("--labels-db", type=Path, help="optional translated labels by matching IDs")
    parser.add_argument("--regional-db", type=Path, help="selected region master for RF and unique equipment")
    parser.add_argument("--cn-overrides-db", type=Path, help="CN override master for units 17xxxx and 105701 (defaults to regional master)")
    args = parser.parse_args(argv)
    profiles = build_profiles(args.database, json.loads(args.pool.read_text(encoding="utf-8-sig")),
                              args.labels_db, args.regional_db, args.cn_overrides_db)
    args.output.parent.mkdir(exist_ok=True, parents=True)
    args.output.write_text(json.dumps(profiles, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
