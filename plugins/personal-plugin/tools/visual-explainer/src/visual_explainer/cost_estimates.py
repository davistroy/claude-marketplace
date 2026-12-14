"""Rough cost estimates, the one place the tool states a dollar figure.

These are planning ESTIMATES in US dollars, not prices. Anthropic and Google
change their prices independently of this file, and the per-call figures here
were never derived from a published price list, so every displayed figure is
labelled an estimate and points the user at the providers' current pricing.
"""

from __future__ import annotations

# Estimated USD for one Gemini image generation call (one attempt).
EST_USD_PER_IMAGE_ATTEMPT = 0.10
# Estimated USD for one Claude concept analysis (once per document).
EST_USD_PER_ANALYSIS = 0.02
# Estimated USD for one Claude image evaluation (once per attempt).
EST_USD_PER_EVALUATION = 0.03

COST_CAVEAT = "Estimates only; check current Anthropic and Google pricing."


def estimate_session_usd(image_count: int, avg_attempts: float) -> float:
    """Estimate one session: one analysis plus a generation and an evaluation per attempt.

    Args:
        image_count: Number of images to generate.
        avg_attempts: Average generation attempts per image.

    Returns:
        Estimated total in US dollars.
    """
    per_attempt = EST_USD_PER_IMAGE_ATTEMPT + EST_USD_PER_EVALUATION
    return EST_USD_PER_ANALYSIS + image_count * avg_attempts * per_attempt
