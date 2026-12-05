"""Evaluate a simultaneous clan-battle finish from ordered, full 90-second damage rolls."""
import argparse
import json

DURATION = 90
BONUS = 20


def simultaneous_finish(boss_hp: int, damages: list[int]) -> dict:
    """Return the last player's carryover under the +20s, round-up rule.

    All players entered before the first settlement. Each input is the damage
    of one complete fight against the original HP, in settlement order.
    Solo entries against a damaged boss need the actual kill time instead.
    """
    if type(boss_hp) is not int or boss_hp <= 0:
        raise ValueError("boss_hp must be a positive integer")
    if len(damages) < 2 or any(type(d) is not int or d < 0 for d in damages):
        raise ValueError("supply at least two nonnegative integer damage rolls")
    remaining = max(0, boss_hp - sum(damages[:-1]))
    result = {"residual_hp_before_closer": remaining, "carryover_seconds": None}
    if remaining == 0:
        return {**result, "status": "already_defeated"}
    # ceil(90 + 20 - 90*r/d) reaches 90 only when 90*r < 21*d.
    minimum = DURATION * remaining // (BONUS + 1) + 1
    result["minimum_closer_damage_for_full_carryover"] = minimum
    closer = damages[-1]
    if closer < remaining:
        return {**result, "status": "boss_survives"}
    result["carryover_seconds"] = min(DURATION, DURATION + BONUS - DURATION * remaining // closer)
    return {**result, "status": "defeated_by_closer"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--boss-hp", required=True, type=int)
    parser.add_argument("--damages", required=True, type=int, nargs="+", help="full damage rolls in settlement order")
    args = parser.parse_args()
    try:
        result = simultaneous_finish(args.boss_hp, args.damages)
    except ValueError as exc:
        parser.error(str(exc))
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
