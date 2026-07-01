"""
Confidence scoring + transparency label generation.

Design philosophy (decided before implementation, see planning.md):
- The number we surface is a CONFIDENCE in a verdict, in [0.5, 1.0], NOT a raw
  "probability of AI". 0.5 means "no better than a coin flip / genuinely uncertain",
  1.0 means "as sure as this system gets".
- False positives (calling a human's work AI) are worse than false negatives on a
  writing platform. So we bias toward "uncertain": the AI verdict requires a higher
  bar than the human verdict, and disagreement between signals collapses toward
  uncertainty.

Pipeline:
1. Each signal emits an `ai_likelihood` in [0,1].
2. Combine via a weighted average. The LLM (semantic) signal is trusted more when
   available; if it is unavailable we fall back to stylometry with a capped ceiling
   on confidence (we can never be "high confidence" on one structural signal alone).
3. Convert the combined ai_likelihood into (verdict, confidence).
"""

# Weights when both signals are available. LLM is the stronger single signal for
# semantic coherence; stylometry is a useful independent structural check.
W_LLM = 0.6
W_STYLO = 0.4

# Thresholds on the combined ai_likelihood (0 = human, 1 = AI).
AI_THRESHOLD = 0.60      # >= this -> "likely AI"
HUMAN_THRESHOLD = 0.40   # <= this -> "likely human"; between -> "uncertain"

# Confidence band boundary. Above this the label speaks with more certainty.
HIGH_CONFIDENCE = 0.75


def combine_signals(llm_result, stylo_result):
    """Return dict with combined ai_likelihood, verdict, confidence, and detail."""
    llm_score = llm_result["ai_likelihood"]
    stylo_score = stylo_result["ai_likelihood"]
    llm_available = llm_result.get("available", False)

    if llm_available:
        combined = W_LLM * llm_score + W_STYLO * stylo_score
        confidence_ceiling = 0.98
    else:
        # Only the structural signal is trustworthy. Use it, but never let the
        # system claim high confidence off one signal.
        combined = stylo_score
        confidence_ceiling = 0.70

    # Disagreement penalty: if the two signals point opposite directions, we are
    # genuinely less sure -> pull the combined score toward 0.5 (uncertain).
    disagreement = abs(llm_score - stylo_score)
    if llm_available and disagreement > 0.4:
        # blend combined toward 0.5 proportional to disagreement
        pull = min(1.0, (disagreement - 0.4) / 0.6) * 0.5
        combined = combined * (1 - pull) + 0.5 * pull

    combined = max(0.0, min(1.0, combined))

    # Verdict from thresholds.
    if combined >= AI_THRESHOLD:
        verdict = "likely_ai"
    elif combined <= HUMAN_THRESHOLD:
        verdict = "likely_human"
    else:
        verdict = "uncertain"

    # Confidence = how far the combined score sits from the coin-flip midpoint,
    # rescaled to [0.5, 1.0]. Uncertain verdicts stay near 0.5 by construction.
    # A modest stretch factor (1.35) accounts for our signals being deliberately
    # cautious at the extremes (the LLM rarely emits >0.85 even on obvious AI text),
    # so a clear lean still translates into a communicable "high confidence".
    confidence = 0.5 + min(0.5, abs(combined - 0.5) * 1.35)  # in [0.5, 1.0]
    confidence = min(confidence, confidence_ceiling)

    # Asymmetry: to *declare* AI we demand the score be clearly over the line.
    # If it's an AI verdict but only marginally, soften confidence a little more.
    if verdict == "likely_ai" and combined < 0.70:
        confidence = min(confidence, 0.70)

    return {
        "ai_likelihood": round(combined, 4),
        "verdict": verdict,
        "confidence": round(confidence, 4),
        "high_confidence": confidence >= HIGH_CONFIDENCE,
        "llm_score": round(llm_score, 4),
        "stylo_score": round(stylo_score, 4),
        "llm_available": llm_available,
        "signal_disagreement": round(disagreement, 4),
    }


def _pct(x):
    return f"{round(x * 100)}%"


def make_label(scored):
    """Map a scored result to plain-language transparency label text.

    Three variants: high-confidence AI, high-confidence human, and uncertain.
    Returns {'headline', 'body', 'confidence_display', 'variant'}.
    """
    verdict = scored["verdict"]
    confidence = scored["confidence"]
    conf_display = _pct(confidence)
    high = scored["high_confidence"]

    if verdict == "likely_ai" and high:
        variant = "high_confidence_ai"
        headline = "⚠️ Likely AI-generated"
        body = (
            f"Our analysis suggests this text was probably created with the help of "
            f"AI (about {conf_display} confidence). This is an automated estimate, "
            f"not a certainty. If you're the creator and you wrote this yourself, "
            f"you can appeal and a human will review it."
        )
    elif verdict == "likely_human" and high:
        variant = "high_confidence_human"
        headline = "✅ Likely human-written"
        body = (
            f"Our analysis suggests this text was probably written by a person "
            f"(about {conf_display} confidence). This is an automated estimate and "
            f"not a guarantee of authorship."
        )
    else:
        # Everything that isn't a confident AI or confident human call: the honest
        # "we're not sure" bucket. This also catches low-confidence AI/human leans.
        variant = "uncertain"
        lean = {
            "likely_ai": "leans slightly toward AI",
            "likely_human": "leans slightly toward human",
            "uncertain": "shows a mix of human and AI-like traits",
        }[verdict]
        headline = "❔ Uncertain — not enough signal to say"
        body = (
            f"We couldn't confidently determine whether this text was written by a "
            f"person or generated by AI. Our analysis {lean}, but the confidence is "
            f"low ({conf_display}), so we are not making a call. No penalty is applied "
            f"and the work is shown normally."
        )

    return {
        "variant": variant,
        "headline": headline,
        "body": body,
        "confidence_display": conf_display,
    }
