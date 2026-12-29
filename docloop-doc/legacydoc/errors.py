"""Failures shared by the command line and binary document operations."""


class Failure(Exception):
    def __init__(self, code, message, op_index=None, details=None):
        super().__init__(message)
        self.code = code
        self.op_index = op_index
        self.details = details

    def as_dict(self):
        error = {"code": self.code, "message": str(self)[:1000]}
        if self.op_index is not None:
            error["op_index"] = self.op_index
        if self.details:
            error["details"] = self.details
        return error

    @property
    def exit_code(self):
        return {
            "invalid_request": 2,
            "invalid_input": 2,
            "unsupported_feature": 3,
            "unsupported_op": 3,
            "target_not_found": 3,
            "ambiguous_target": 3,
            "expectation_failed": 3,
            "timeout": 4,
        }.get(self.code, 1)
