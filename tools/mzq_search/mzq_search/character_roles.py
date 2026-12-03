"""Derive inspectable combat duties and scoped substitution leads from native skill inventories."""
import argparse
from collections import Counter, defaultdict
import gzip
import json
from pathlib import Path

from .mechanisms import decode_effect, source


# These are duties, not a tier list or a damage estimate. A unit can have several.
ROLE_GROUPS = {
    "物理输出与支援": {"physical_hit": "物理伤害", "physical_buff": "友方物攻增益",
                   "physical_break": "敌方物防削减", "physical_crit": "友方物理暴击支援",
                   "physical_amp": "物理增伤", "physical_vulnerability": "使敌人物理易伤"},
    "魔法输出与支援": {"magic_hit": "魔法伤害", "magic_buff": "友方魔攻增益",
                  "magic_break": "敌方魔防削减", "magic_crit": "友方魔法暴击支援",
                  "magic_amp": "魔法增伤", "magic_vulnerability": "使敌人魔法易伤"},
    "多部位与范围输出": {"area_hit": "多目标或范围攻击", "attack_field": "周期攻击领域"},
    "抢循环与实发前充能": {"ally_tp": "友方直接充能", "ally_tp_regen": "友方持续回TP",
                   "ally_ub_refund": "友方UB支付后的条件返还", "tp_gain_rate": "友方TP上升增益",
                   "haste": "友方加速", "enemy_tp_drain": "削减敌方TP"},
    "承伤与保护": {"taunt": "自身嘲讽承伤", "delegate_taunt": "赋予队友嘲讽",
              "cover": "替队友承伤", "delegate_cover": "指定队友为自己承伤",
              "barrier": "为友方提供屏障", "physical_guard": "友方物防增益",
              "magic_guard": "友方魔防增益", "damage_cut": "友方减伤",
              "physical_weaken": "削减敌方物攻", "magic_weaken": "削减敌方魔攻",
              "control": "限制敌方行动"},
    "回复与血线": {"heal": "友方直接治疗", "heal_over_time": "友方持续治疗",
               "revive": "复活手段", "self_heal": "自身回复"},
    "自身循环与持续施压": {"self_tp": "自身充能", "damage_over_time": "敌方持续异常伤害"},
}
ROLE_LABELS = {role: label for labels in ROLE_GROUPS.values() for role, label in labels.items()}
# These observations can motivate a replay experiment; sharing one of them alone
# is insufficient evidence of substitutability.
MECHANIC_LABELS = {
    14: "切换形态", 15: "召唤单位", 22: "改变动作循环", 23: "按各目标判断分支", 28: "条件分支",
    34: "累积伤害", 35: "施加或改变标记", 45: "施放次数计数", 49: "清除增益或减益",
    53: "领域存在条件", 60: "攻击关联标记", 75: "按命中次数触发", 97: "受击关联TP",
    104: "攻击必定暴击", 106: "代替队友承伤", 108: "按单位组合判断", 111: "赋予触发效果",
    118: "致死后保命", 121: "自动复活", 122: "生命值下限", 124: "由目标代为承伤",
    133: "赋予UB支付关联标记",
}
STAT_ROLES = {
    ("DEF", "enemy", "down"): "physical_break", ("MAGIC_DEF", "enemy", "down"): "magic_break",
    ("ATK", "enemy", "down"): "physical_weaken", ("MAGIC_STR", "enemy", "down"): "magic_weaken",
    ("ATK", "ally", "up"): "physical_buff", ("MAGIC_STR", "ally", "up"): "magic_buff",
    ("PHYSICAL_CRITICAL", "ally", "up"): "physical_crit",
    ("PHYSICAL_CRITICAL_DAMAGE_RATE", "ally", "up"): "physical_crit",
    ("MAGIC_CRITICAL", "ally", "up"): "magic_crit", ("MAGIC_CRITICAL_DAMAGE_RATE", "ally", "up"): "magic_crit",
    ("DEF", "ally", "up"): "physical_guard", ("MAGIC_DEF", "ally", "up"): "magic_guard",
    ("ENERGY_RECOVER_RATE", "ally", "up"): "tp_gain_rate",
    ("PHYSICAL_DAMAGE_UP_PERCENT", "ally", "up"): "physical_amp",
    ("MAGIC_DAMAGE_UP_PERCENT", "ally", "up"): "magic_amp",
}
# A positive/negative change in receive-damage percentage has special handling
# in Battle. Only identify its meaning with an agreeing action description.
_TARGET = ("target_type", "target_count", "target_range", "target_number", "target_assignment", "target_area")
_GATES = {23, 28, 43, 53, 108}
_TARGET_NAMES = {1: "沿用选择结果", 2: "随机", 3: "近端", 4: "远端", 5: "低HP优先", 6: "高HP优先",
                 7: "自身", 12: "高TP优先", 13: "低TP优先", 14: "高物攻优先", 16: "高魔攻优先",
                 34: "近端且排除自身", 42: "父目标部位", 44: "低HP且排除自身",
                 45: "低物防优先", 46: "低魔防优先", 51: "高物攻物理角色且排除自身"}


def _open(path):
    return gzip.open(path, "rt", encoding="utf-8-sig") if str(path).endswith(".gz") else Path(path).open(encoding="utf-8-sig")


def read_inventory(path):
    with _open(path) as f:
        for line in f:
            if line.strip():
                yield json.loads(line)


def _roles(a, effect, refund):
    typ, d1 = a["action_type"], a["action_detail_1"]
    side = effect.get("target_side")
    kind, direction = effect.get("kind"), effect.get("direction")
    role = STAT_ROLES.get((kind, side, direction))
    found = {role} if role else set()
    if kind in ("DAMAGE_MAGIC", "DAMAGE_PHYSICAL") and side == "enemy":
        found.add("physical_hit" if kind == "DAMAGE_PHYSICAL" else "magic_hit")
        if a["target_count"] > 1:
            found.add("area_hit")
    if typ == 36 and d1 in (1, 2, 3, 4, 5):
        found.add("attack_field")
        if a["action_value_7"] > 0:
            found.add("area_hit")
    if kind == "TP" and direction == "up":
        if side == "self":
            found.add("self_tp")
        elif side == "ally":
            if refund:
                found.add("ally_ub_refund")
            else:
                found.add("ally_tp_regen" if effect.get("delivery") == "regeneration" else "ally_tp")
    if kind == "TP" and side == "enemy" and direction == "down":
        found.add("enemy_tp_drain")
    if typ == 96 and d1 == 1:
        found.add("ally_tp_regen")
    if kind == "HEAL" and side in ("ally", "self"):
        if side == "self":
            found.add("self_heal")
        else:
            found.add("heal" if effect.get("delivery") == "direct" else "heal_over_time")
    if kind == "BARRIER" and side == "ally":
        found.add("barrier")
    if kind == "HASTE" and side == "ally":
        found.add("haste")
    if kind and kind.startswith("CONTROL_") and side == "enemy":
        found.add("control")
    if kind == "DAMAGE_OVER_TIME" and side == "enemy":
        found.add("damage_over_time")
    if typ == 20 and a["target_assignment"] == 2:
        found.add("taunt" if a["target_type"] == 7 else "delegate_taunt")
    if typ in (106, 124) and a["target_assignment"] == 2 and a["target_type"] != 7:
        found.add("cover" if typ == 106 else "delegate_cover")
    if typ == 24:
        found.add("revive")
    if typ == 72 and a["target_assignment"] == 2 and a["target_type"] != 7:
        found.add("damage_cut")
    desc = a.get("description") or ""
    for k, nm, cn in [("RECEIVE_PHYSICAL_DAMAGE_PERCENT", "physical_vulnerability", "物理"),
                       ("RECEIVE_MAGIC_DAMAGE_PERCENT", "magic_vulnerability", "魔法")]:
        if kind == k and side == "enemy" and cn in desc and "伤害" in desc and any(t in desc for t in ("提升", "提高", "增加")):
            found.add(nm)
    return sorted(found)


def _evidence(skill, level):
    rows = [r for r in skill["actions"] if r.get("action")]
    info = skill.get("skill") or {}
    actions = [r["action"] for r in rows]
    by_id = {r["action_id"]: r for r in rows}
    types = {a["action_type"] for a in actions}
    for row in rows:
        a = row["action"]
        aid, typ = a["action_id"], a["action_type"]
        effect = decode_effect(a, level) or {}
        lineage = {aid}
        parent = row.get("depend_action")
        while parent in by_id and parent not in lineage:
            lineage.add(parent)
            parent = by_id[parent].get("depend_action")
        guards = [p for p in actions if p["action_type"] in _GATES and (
            p["action_id"] in lineage or any(p[f"action_detail_{i}"] in lineage for i in (2, 3)))]
        linked = [p for p in actions if p["action_type"] in (26, 27, 74, 107, 127, 133)
                  and p["action_detail_1"] in lineage]
        refund = any(p["action_type"] == 133 for p in linked)
        roles = _roles(a, effect, refund)
        if not roles:
            continue
        target = {key: a[key] for key in _TARGET}
        target["selector_label"] = _TARGET_NAMES.get(a["target_type"], "见原始选靶编码")
        target["side"] = effect.get("target_side", {1: "enemy", 2: "ally", 3: "both"}.get(a["target_assignment"], "unknown"))
        if typ in (36, 96):
            target["side"] = "enemy" if typ == 36 else "ally"
        target["interpretation"] = "领域中心与半径" if typ in (36, 37, 38, 96) else "动作选靶"
        kinds = []
        if guards:
            kinds.append("条件分支")
        if refund:
            kinds.append("目标支付UB后触发")
        if linked and any(p["action_type"] != 133 for p in linked):
            kinds.append("依赖其他数值或状态")
        if len(lineage) > 1 or row.get("depend_action"):
            kinds.append("依赖前置动作")
        if skill["slot"].startswith("sp_"):
            kinds.append("SP形态或循环")
        if a["target_type"] == 1:
            kinds.append("选靶需检查父动作")
        # A sibling branch or modifier can indirectly alter this action without
        # exposing an explicit parent edge. Never claim quantitative dominance there.
        simple = (types <= {1, 4, 6, 10, 16} and not kinds and
                  not skill["slot"].startswith(("sp_", "ex_")) and
                  0 <= a["action_detail_1"] < 1000 and
                  not a.get("action_detail_3") and not effect.get("talent_filter_id"))
        nominal = {k: effect[k] for k in ("kind", "direction", "base_magnitude", "magnitude_mode",
                   "duration_seconds", "delivery", "barrier_type", "coefficient", "stat", "field_radius",
                   "talent_filter_id") if k in effect}
        if typ in (36, 96):
            nominal["field_radius"] = a["action_value_7" if typ == 36 else "action_value_5"]
        item = dict(slot=skill["slot"], skill_id=skill["skill_id"], data_skill_id=info.get("skill_id"),
                    skill_name=info.get("name", ""), action_id=aid, action_type=typ,
                    gate_ids=sorted(lineage.difference({aid}) | {p["action_id"] for p in guards + linked}),
                    guard_kinds=kinds, target=target, nominal=nominal, level=level,
                    simple_fixed=bool(simple and typ in (6, 10, 16) and
                                      nominal.get("magnitude_mode") == "fixed" and
                                      nominal.get("base_magnitude", 0) > 0 and
                                      (typ != 16 or a["action_detail_2"] == 0)),
                    detail=[a[f"action_detail_{i}"] for i in (1, 2, 3)])
        for role in roles:
            yield role, item


def _cycle(unit, slot):
    family = _family(slot)
    if family not in ("main_skill_1", "main_skill_2"):
        return []
    code = 1000 + int(family[-1])
    result = []
    for p in unit.get("patterns", []):
        start, end = p["loop_start"], p["loop_end"]
        if not 1 <= start <= end:
            continue
        result.append(dict(pattern_id=p["pattern_id"],
                           opening=[i for i in range(1, start) if p.get(f"atk_pattern_{i}") == code],
                           loop=[i-start+1 for i in range(start, end+1) if p.get(f"atk_pattern_{i}") == code],
                           loop_length=end-start+1))
    return result


def _build_condition(slot):
    if slot == "union_burst_evolution":
        return "六星UB"
    if slot.startswith("ex_skill_evolution"):
        return "五星以上EX"
    if "_evolution_" in slot and slot.startswith(("sp_", "main_")):
        return f"专武槽{slot.rsplit('_', 1)[1]}已装备"
    if "_revolution_" in slot:
        return f"专武槽{slot.rsplit('_', 1)[1]}改造生效"
    return "该基础技能或形态可用且未被对应进化替换"


def character_card(unit, level):
    roles = defaultdict(list)
    mechanics = defaultdict(list)
    uncovered = Counter()
    without_duty = []
    action_slots = labeled_slots = 0
    for skill in unit["skills"]:
        # The native level replacement keeps the runtime skill ID. Variant stats
        # and action IDs must come from the replacement's skill_data row.
        reached = [rf for rf in skill.get("rf_variants", []) if rf["min_lv"] <= level]
        effective = max(reached, key=lambda rf: rf["min_lv"]) if reached else skill
        cycle = _cycle(unit, skill["slot"])
        labeled = set()
        for role, evidence in _evidence(effective, level):
            evidence["build_condition"] = _build_condition(skill["slot"])
            evidence["rf_min_level"] = effective.get("min_lv")
            evidence["cycles"] = cycle
            roles[role].append(evidence)
            labeled.add(evidence["action_id"])
        if not labeled:
            without_duty.append(skill["slot"])
        for row in effective["actions"]:
            action_slots += 1
            raw = row.get("action") or {}
            typ = raw.get("action_type")
            if typ in MECHANIC_LABELS:
                details = [raw[f"action_detail_{i}"] for i in (1, 2, 3)]
                m = dict(skill_id=effective["skill_id"], data_skill_id=effective["skill"]["skill_id"],
                         slot=skill["slot"], action_id=row["action_id"], detail=details)
                if typ == 15:
                    m["summon_id"] = details[1]
                mechanics[str(typ)].append(m)
            if row["action_id"] in labeled:
                labeled_slots += 1
            else:
                uncovered[str(raw.get("action_type", "missing"))] += 1
    frameworks = [dict(framework=framework, role=role) for framework, group in ROLE_GROUPS.items()
                  for role in group if role in roles]
    return dict(unit_id=unit["unit_id"], name=unit["name"], roles=dict(roles), mechanics=dict(mechanics), frameworks=frameworks,
                substitutes={}, coverage=dict(skill_slots=len(unit["skills"]), action_slots=action_slots,
                action_slots_with_duty=labeled_slots, slots_without_duty=without_duty,
                remaining_action_types=dict(uncovered)))


def _family(slot):
    return slot.replace("_evolution", "").replace("_revolution", "")


def _shape(e):
    target, n = e["target"], e["nominal"]
    return (e["action_type"], tuple(e["detail"]), tuple(target[k] for k in _TARGET), target["side"],
            n.get("kind"), n.get("delivery"), n.get("magnitude_mode"), n.get("barrier_type"),
            n.get("field_radius"), n.get("talent_filter_id"))


def _comparison(source, candidate):
    same_target = source["target"] == candidate["target"]
    same_shape = _shape(source) == _shape(candidate)
    same_slot = _family(source["slot"]) == _family(candidate["slot"])
    grade, relation = 0, "同职线索"
    if same_shape and same_slot and not source["guard_kinds"] and not candidate["guard_kinds"]:
        grade, relation = 1, "相同选靶与动作类型"
        if source["simple_fixed"] and candidate["simple_fixed"] and source["level"] == candidate["level"]:
            a, b = source["nominal"], candidate["nominal"]
            dims = ["base_magnitude"]
            if "duration_seconds" in a and "duration_seconds" in b:
                dims.append("duration_seconds")
            if all(b[k] >= a[k] for k in dims) and any(b[k] > a[k] for k in dims):
                grade, relation = 2, "限定单次面板优势"
    score = (grade, int(same_target), int(same_slot), int(same_shape),
             int(source["guard_kinds"] == candidate["guard_kinds"]))
    return score, relation


def alternatives(catalog, uid, role, limit=3, candidates=None):
    if limit < 1 or role not in ROLE_LABELS:
        raise ValueError("use a known role and a positive limit")
    units = catalog["units"]
    if str(uid) not in units:
        raise ValueError(f"unit {uid} is outside this inventory")
    source = units[str(uid)]
    current = source["roles"].get(role, [])
    if not current:
        return []
    offers = []
    for unit in candidates if candidates is not None else units.values():
        if unit["unit_id"] == uid or role not in unit["roles"]:
            continue
        best = None
        for left in current:
            for right in unit["roles"][role]:
                score, relation = _comparison(left, right)
                if best is None or score > best[0]:
                    best = score, relation, left, right
        score, relation, left, right = best
        checks = ["确认双方槽位及专武/星级可用", "核对受益人或部位", "同一目标窗复核实际生效",
                  "给换人队相同重摸预算比较整刀"]
        if left["cycles"] and right["cycles"]:
            left_cycles = {(len(p["opening"]), len(p["loop"]), p["loop_length"]) for p in left["cycles"]}
            right_cycles = {(len(p["opening"]), len(p["loop"]), p["loop_length"]) for p in right["cycles"]}
            if left_cycles != right_cycles:
                checks.insert(1, "起手/循环施放频率不同，核对第几发与截止帧")
        if left["guard_kinds"] or right["guard_kinds"]:
            checks.insert(1, "复核双方条件与前置动作")
        left_roles, right_roles = set(source["roles"]), set(unit["roles"])
        overlap = len(left_roles & right_roles) / len(left_roles | right_roles)
        offers.append(((*score, overlap), dict(unit_id=unit["unit_id"], name=unit["name"], relation=relation,
                                   source_skill=left["skill_id"], source_action=left["action_id"],
                                   source_slot=left["slot"], candidate_skill=right["skill_id"],
                                   candidate_action=right["action_id"], candidate_slot=right["slot"], checks=checks)))
    offers.sort(key=lambda row: (tuple(-v for v in row[0]), row[1]["unit_id"]))
    return [row[1] for row in offers[:limit]]


def build_catalog(inventory, level, limit=3):
    if level < 1 or limit < 1:
        raise ValueError("level and candidate limit must be positive")
    units = {}
    for unit in inventory:
        key = str(unit["unit_id"])
        if key in units:
            raise ValueError(f"duplicate unit {key}")
        units[key] = character_card(unit, level)
    out = dict(schema=1, level=level, role_labels=ROLE_LABELS, mechanic_labels=MECHANIC_LABELS, units=units)
    by_role = defaultdict(list)
    for card in units.values():
        for role in card["roles"]:
            by_role[role].append(card)
    for card in units.values():
        for role in card["roles"]:
            card["substitutes"][role] = alternatives(out, card["unit_id"], role, limit, by_role[role])
    return out


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    cmd = parser.add_subparsers(dest="command", required=True)
    build = cmd.add_parser("build", help="input: JSONL rows of native unit and skill data")
    build.add_argument("inventory")
    build.add_argument("--level", type=int, required=True)
    build.add_argument("--version", help="region and database snapshot used to produce the inventory")
    build.add_argument("--limit", type=int, default=3)
    build.add_argument("--out", required=True)
    query = cmd.add_parser("substitutes", help="compare specific documented duties")
    query.add_argument("catalog")
    query.add_argument("unit", type=int)
    query.add_argument("role", choices=sorted(ROLE_LABELS))
    query.add_argument("--limit", type=int, default=10)
    args = parser.parse_args(argv)
    if args.command == "build":
        result = build_catalog(read_inventory(args.inventory), args.level, args.limit)
        result["source"] = {**source(args.inventory), "version": args.version}
        with Path(args.out).open("x", encoding="utf-8") as f:
            json.dump(result, f, ensure_ascii=False, separators=(",", ":"))
    else:
        with _open(args.catalog) as f:
            result = alternatives(json.load(f), args.unit, args.role, args.limit)
        print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
