"""Frame-axis operators. Lanes and UB ordinals in recipes start at 1."""

from collections import Counter, defaultdict
from copy import deepcopy
from dataclasses import dataclass
from decimal import Decimal
from itertools import permutations
import math
import struct


@dataclass(frozen=True)
class Candidate:
    id: str
    request: dict


def _engine_time(value):
    """Compare slots as C# float values, retaining the original JSON for output."""
    if type(value) not in (int, float) or value < 0:
        raise ValueError("frame timestamps must be nonnegative finite numbers")
    try:
        frame = struct.unpack("!f", struct.pack("!f", value))[0]
    except (OverflowError, struct.error) as error:
        raise ValueError("frame timestamp exceeds simulator range") from error
    if not math.isfinite(frame) or frame >= 2**31:
        raise ValueError("frame timestamp exceeds simulator range")
    return frame


def _selected_inputs(request: dict, recipe: dict, minimum: int):
    if request.get("IsSemanMode", False) is not False:
        raise ValueError("this operator requires a frame axis")
    lanes = request.get("UBExecTimeList")
    if not isinstance(lanes, list) or not 1 <= len(lanes) <= 6:
        raise ValueError("expected frame rows for players, with an optional auto lane")
    frequencies = Counter()
    for row in lanes:
        if not isinstance(row, list):
            raise ValueError("every frame row must be a list")
        times = [_engine_time(value) for value in row]
        if times != sorted(times):
            raise ValueError("baseline frames must follow each lane's input order")
        frequencies.update(times)

    operations = recipe.get("operations")
    if not isinstance(operations, list) or not minimum <= len(operations) <= 6:
        raise ValueError(f"select {minimum} to 6 player inputs")
    selected = []
    ordinals = defaultdict(list)
    for item in operations:
        if not isinstance(item, (list, tuple)) or len(item) != 2:
            raise ValueError("each operation must be a [lane, ordinal] pair")
        lane, ordinal = item
        if type(lane) is not int or not 1 <= lane <= min(5, len(lanes)):
            raise ValueError("player lane is out of range (1-based)")
        if type(ordinal) is not int or not 1 <= ordinal <= len(lanes[lane - 1]):
            raise ValueError("UB ordinal is out of range (1-based)")
        if ordinal in ordinals[lane]:
            raise ValueError("the same operation was selected twice")
        value = lanes[lane - 1][ordinal - 1]
        if frequencies[_engine_time(value)] != 1:
            raise ValueError("a selected slot shares its exact encoded time; specify unique same-frame ranks")
        selected.append((value, lane))
        ordinals[lane].append(ordinal)

    return lanes, sorted(selected), ordinals


def reorder_slots(request: dict, recipe: dict) -> list[Candidate]:
    """Reassign existing slots while preserving each player's UB count and order."""
    lanes, selected, ordinals = _selected_inputs(request, recipe, 2)
    slots, original_order = zip(*selected)
    candidates = [Candidate("baseline", deepcopy(request))]
    for order in sorted(set(permutations(original_order))):
        if order == original_order:
            continue
        positions = {lane: iter(sorted(indices)) for lane, indices in ordinals.items()}
        rows = {lane: lanes[lane - 1].copy() for lane in ordinals}
        for value, lane in zip(slots, order):
            rows[lane][next(positions[lane]) - 1] = value
        # Sorting a broken row would silently change the identity of locked inputs.
        if any(row != sorted(row) for row in rows.values()):
            continue
        changed = deepcopy(request)
        for lane, row in rows.items():
            changed["UBExecTimeList"][lane - 1] = row
        candidates.append(Candidate("order-" + "-".join(map(str, order)), changed))
    return candidates


def shift_block(request: dict, recipe: dict) -> list[Candidate]:
    """Move all selected frame gates by an equal integer offset."""
    lanes, _, ordinals = _selected_inputs(request, recipe, 1)
    offsets = recipe.get("offsets")
    if not isinstance(offsets, list) or not 1 <= len(offsets) <= 719:
        raise ValueError("supply between 1 and 719 distinct nonzero frame offsets")
    if any(type(delta) is not int or delta == 0 for delta in offsets):
        raise ValueError("offsets must be nonzero integer frames")
    if len(set(offsets)) != len(offsets):
        raise ValueError("a frame offset was supplied twice")
    seconds = request.get("BattleTime", 90)
    if type(seconds) is not int or not 1 <= seconds <= (2**31 - 1) // 60:
        raise ValueError("BattleTime must be a positive simulation duration in seconds")
    last_frame_exclusive = 60 * seconds
    locked = {
        _engine_time(value)
        for lane, row in enumerate(lanes, start=1)
        for ordinal, value in enumerate(row, start=1)
        if ordinal not in ordinals.get(lane, ())
    }
    candidates = [Candidate("baseline", deepcopy(request))]
    for delta in offsets:
        if abs(delta) >= last_frame_exclusive:
            continue
        rows = {lane: lanes[lane - 1].copy() for lane in ordinals}
        moved = []
        for lane, indices in ordinals.items():
            for ordinal in indices:
                original = rows[lane][ordinal - 1]
                # Preserve .001-style same-frame ranks in the JSON representation.
                if type(original) is int:
                    value = original + delta
                else:
                    value = float(Decimal(str(original)) + delta)
                rows[lane][ordinal - 1] = value
                moved.append(value)
        if any(value < 0 or value >= last_frame_exclusive for value in moved):
            continue
        moved_keys = {_engine_time(value) for value in moved}
        if len(moved_keys) != len(moved) or moved_keys & locked:
            continue
        if any(row != sorted(row) for row in rows.values()):
            continue
        changed = deepcopy(request)
        for lane, row in rows.items():
            changed["UBExecTimeList"][lane - 1] = row
        candidates.append(Candidate(f"shift{delta:+d}", changed))
    return candidates


OPERATORS = {"reorder_slots": reorder_slots, "shift_block": shift_block}
OPERATOR_VERSIONS = {"reorder_slots": 1, "shift_block": 1}


def propose(request: dict, recipe: dict) -> list[Candidate]:
    if not isinstance(request, dict) or not isinstance(recipe, dict):
        raise ValueError("request and recipe must be JSON objects")
    name = recipe.get("operator")
    if not isinstance(name, str) or name not in OPERATORS:
        raise ValueError(f"unknown operator: {name!r}")
    return OPERATORS[name](request, recipe)
