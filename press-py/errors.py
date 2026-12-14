"""Failures that carry a renderer/1 error code."""


class Failure(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
