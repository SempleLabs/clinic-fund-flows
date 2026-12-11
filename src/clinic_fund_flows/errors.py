"""Control exceptions. A control that fails raises; nothing in the code bypasses one."""


class ControlError(Exception):
    """Base class for every refusal."""


class UnbalancedEntryError(ControlError):
    """Journal entry lines do not sum to zero."""


class UnknownAccountError(ControlError):
    """Account is not valid for the entity, or a required counterparty is missing."""


class ClosedPeriodError(ControlError):
    """Posting into a closed month."""


class RoleError(ControlError):
    """The user does not hold the role the action requires."""


class SelfApprovalError(ControlError):
    """The approver is the person who prepared the item."""


class NotApprovedError(ControlError):
    """Executing a transfer that is not approved."""


class InvalidTransitionError(ControlError):
    """An item is not in a state that allows the action."""


class SegregationOfDutiesError(ControlError):
    """The reconciler prepared or approved cash movements on the account."""


class CloseBlockedError(ControlError):
    """One or more close checks failed."""

    def __init__(self, failed):
        self.failed = failed
        super().__init__("close blocked by " + ", ".join(f"{c.id} ({c.name})" for c in failed))


class OutOfBalanceError(ControlError):
    """A report does not balance, or intercompany amounts do not eliminate."""


class ImportFileError(ControlError):
    """A bank or payment file has a problem, so nothing in it is loaded."""
