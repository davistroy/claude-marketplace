"""Read the text of a Claude Messages API reply.

Every Claude call in this tool asks for a JSON answer and reads it from the
reply's text. Current Claude models run adaptive thinking when the request
omits ``thinking``, so the reply can open with a ``thinking`` block and the
text block is not necessarily ``content[0]``. A reply can also stop early: a
``max_tokens`` stop cuts the JSON off and a ``refusal`` stop carries no answer.
Reading ``content[0].text`` turned the first case into an ``AttributeError``
and the other two into a JSON parse error that hid the real cause.

:func:`reply_text` is the one place a reply is read. It checks ``stop_reason``
first and raises :class:`ClaudeReplyError` with the reason, then returns the
text of the reply's text blocks, skipping any other block type.
"""

from __future__ import annotations

from typing import Any

# max_tokens for every Claude call in this tool. Current models think by default
# and thinking tokens count against max_tokens, so the old 2000-4096 limits left
# little room for the JSON answer after a long think. 8192 keeps the SDK's own
# time estimate for a reply this size (60 min x 8192 / 128000 = ~230 s) under
# the default ``claude_timeout_seconds`` of 240 s.
CLAUDE_MAX_TOKENS = 8192

# Stop reasons that mean the reply holds no complete answer. Thinking tokens
# count against max_tokens, so a long think can also end in "max_tokens".
_INCOMPLETE_STOPS: dict[str, str] = {
    "refusal": "Claude declined the request (stop_reason 'refusal')",
    "max_tokens": (
        "Claude's reply was cut off at the max_tokens limit (stop_reason 'max_tokens'); "
        "thinking tokens count against that limit"
    ),
    "model_context_window_exceeded": (
        "Claude's reply was cut off at the model's context window "
        "(stop_reason 'model_context_window_exceeded')"
    ),
}


class ClaudeReplyError(ValueError):
    """Raised when a Claude reply has no usable text answer.

    Subclasses ``ValueError`` so callers that already treat an invalid Claude
    response as a ``ValueError`` (concept analysis) report it unchanged; the
    prompt generator, refiner and evaluator wrap it in their own error type.

    Attributes:
        stop_reason: The reply's ``stop_reason``, when it was a string.
    """

    def __init__(self, message: str, stop_reason: str | None = None) -> None:
        super().__init__(message)
        self.stop_reason = stop_reason


def reply_text(response: Any) -> str:
    """Return the text of a Claude reply, or raise if it holds no answer.

    Args:
        response: A ``Message`` returned by ``client.messages.create``.

    Returns:
        The text of every ``text`` block in the reply, joined in order.

    Raises:
        ClaudeReplyError: If the reply stopped on ``refusal``, ``max_tokens``
            or the context window, or carries no non-empty text block.
    """
    stop_reason = getattr(response, "stop_reason", None)
    if not isinstance(stop_reason, str):
        stop_reason = None
    if stop_reason in _INCOMPLETE_STOPS:
        raise ClaudeReplyError(_INCOMPLETE_STOPS[stop_reason], stop_reason)

    texts = [
        block.text
        for block in getattr(response, "content", None) or []
        if getattr(block, "type", None) == "text" and isinstance(getattr(block, "text", None), str)
    ]
    text = "".join(texts)
    if not text.strip():
        raise ClaudeReplyError(
            f"Claude's reply contained no text (stop_reason {stop_reason!r})", stop_reason
        )
    return text
