"""Frame endpoints of MZQ BuffDebuffEventData used by the search diagnostics."""


def buff_end_exclusive(event, battle_end):
    """A live event lasts through the final observed frame. An incomplete endpoint is unknown."""
    end = event.get("EndFrame")
    if type(end) is int and end >= 0:
        return end
    if (
        end == -1
        and event.get("IsActiveAtBattleEnd") is True
        and type(battle_end) is int
        and battle_end >= 0
    ):
        return battle_end + 1
    return None
