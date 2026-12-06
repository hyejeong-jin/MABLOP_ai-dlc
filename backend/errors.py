"""Error shapes + HTTP status mapping (Req 5.1, 5.3, 5.4; design Error Handling)."""
import json

# code -> HTTP status (design Interfaces: common error shape).
STATUS = {
    "unauthorized": 401,  # token (5.1)
    "bad_request": 400,  # unknown/malformed action (8.1 dispatch)
    "validation_error": 400,  # common action input validation
    "forbidden": 403,  # role/grant denied (user-auth-admin 16.7)
    "not_found": 404,  # unknown target (user-auth-admin 16.7)
    "rate_limited": 429,  # rate (5.3)
    "budget_exhausted": 429,  # research budget stopped additional work
    "quota_exceeded": 429,  # monthly lite-tier draft quota reached (Req 15.2)
    "partial_result": 206,  # reserved for callers that expose partial results as an error
    "body_too_large": 413,  # body length (5.4)
    "bedrock_error": 502,  # Bedrock upstream
    "conflict": 409,  # turn sequence / concurrent write conflict (chat)
    "provider_error": 502,  # chat provider failed; saved state is unchanged
    "provider_schema_invalid": 502,  # chat provider returned an unusable result
    "configuration_error": 500,  # Role_Markdown unreadable/invalid; operator fix, not retryable
    "internal_error": 500,  # other
}


class MablopError(Exception):
    """Carries an error code the handler maps to a status + error body."""

    def __init__(self, code, message="", retryable=None, reason=None):
        super().__init__(message or code)
        self.code = code
        self.message = message or code
        self.retryable = retryable  # optional: whether the caller may retry later
        self.reason = reason  # optional policy reason code (e.g. provider quota)

    @property
    def status(self):
        """HTTP status for this code (500 if unknown)."""
        return STATUS.get(self.code, 500)


def error_body(code, message="", retryable=None, reason=None):
    """Common error body: {"error": {"code","message"}}; retryable/reason only when given."""
    body = {"error": {"code": code, "message": message or code}}
    if retryable is not None:
        body["error"]["retryable"] = bool(retryable)
    if reason:
        body["error"]["reason"] = reason
    return body


def response(status, body):
    """Lambda Function URL response: statusCode + JSON body + content-type."""
    return {
        "statusCode": status,
        "headers": {"content-type": "application/json"},
        "body": json.dumps(body),
    }


def error_response(err):
    """Build an error response from a MablopError (or code string)."""
    if isinstance(err, MablopError):
        code, message = err.code, err.message
    else:
        code, message = "internal_error", str(err)
    if isinstance(err, MablopError):
        return response(STATUS.get(code, 500), error_body(code, message, err.retryable, err.reason))
    return response(STATUS.get(code, 500), error_body(code, message))
