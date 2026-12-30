"""What the checks of every engine share."""


class CheckSkipped(Exception):
    """A check cannot run here; says why and what would make it work."""

    def __init__(self, reason: str, next_step: str):
        super().__init__(reason)
        self.reason = reason
        self.next_step = next_step
