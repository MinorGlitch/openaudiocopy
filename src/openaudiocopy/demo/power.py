"""The virtual workspace's computer: power actions are reported, never done."""

from openaudiocopy.application.power import WARNING_VERBS, PowerAction


class VirtualPower:
    """Records the requested action instead of turning the real computer off."""

    def __init__(self) -> None:
        self.performed: list[PowerAction] = []

    def perform(self, action: PowerAction) -> None:
        self.performed.append(action)

    def describe(self, action: PowerAction) -> str:
        return f"Virtual workspace: the computer would now be {WARNING_VERBS[action]}."
