"""Errors the studio can show without submitting a paid job."""


class StudioError(Exception):
    status_code = 400

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


class UnknownPricing(StudioError):
    status_code = 409


class ApprovalRequired(StudioError):
    status_code = 409


class OverBudget(StudioError):
    status_code = 409


class DoubleSubmit(StudioError):
    status_code = 409


class UncertainBlocked(StudioError):
    status_code = 409


class NotReady(StudioError):
    status_code = 409
