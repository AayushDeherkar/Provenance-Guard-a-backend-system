"""
Stylometric detection signal (Signal 2).

Pure-Python statistical analysis of *structural* properties of text. This signal
knows nothing about meaning -- it only measures how the text is shaped. The core
intuition: AI-generated prose tends to be *uniform* (consistent sentence lengths,
moderate vocabulary diversity, even punctuation) while human writing is *variable*
(bursty sentence lengths, idiosyncratic punctuation, contractions, typos).

Output: a dict with a single combined `ai_likelihood` score in [0, 1] where higher
means "looks more AI-like", plus the individual metric breakdown for transparency.

Blind spots (documented): highly polished/edited human writing (essays, journalism)
scores as AI-like; very short texts have unstable statistics; deliberately "messy"
AI output (prompted to sound casual) evades these heuristics.
"""

import re
import math

# Words that rarely appear in casual human writing but are common in LLM output.
AI_MARKER_PHRASES = [
    "it is important to note",
    "it is worth noting",
    "furthermore",
    "moreover",
    "in conclusion",
    "delve into",
    "navigate the",
    "in today's",
    "plays a crucial role",
    "plays a vital role",
    "a testament to",
    "when it comes to",
    "in the realm of",
    "it is essential to",
    "rich tapestry",
    "ever-evolving",
    "paradigm shift",
    "multifaceted",
]

CONTRACTIONS = [
    "n't", "'re", "'ve", "'ll", "'d", "'m", "'s ", "gonna", "wanna", "kinda",
    "yeah", "ok ", "okay", "lol", "honestly", "basically",
]


def _split_sentences(text):
    parts = re.split(r"[.!?]+", text)
    return [s.strip() for s in parts if s.strip()]


def _tokenize(text):
    return re.findall(r"[a-zA-Z']+", text.lower())


def _clamp(x, lo=0.0, hi=1.0):
    return max(lo, min(hi, x))


def analyze(text):
    """Return {'ai_likelihood': float, 'metrics': {...}, 'notes': str}."""
    words = _tokenize(text)
    sentences = _split_sentences(text)
    n_words = len(words)
    n_sentences = max(1, len(sentences))

    # --- Metric 1: sentence-length variation (coefficient of variation) ---
    # Humans vary sentence length a lot; AI is more even. Low CV -> AI-like.
    lengths = [len(_tokenize(s)) for s in sentences] or [n_words]
    mean_len = sum(lengths) / len(lengths)
    if mean_len > 0 and len(lengths) > 1:
        variance = sum((l - mean_len) ** 2 for l in lengths) / len(lengths)
        cv = math.sqrt(variance) / mean_len  # coefficient of variation
    else:
        cv = 0.5
    # cv ~0.2 (very uniform) -> AI-like ~0.8; cv ~0.7+ (bursty) -> human ~0.1
    burstiness_ai = _clamp(1.0 - (cv / 0.7))

    # --- Metric 2: type-token ratio (vocabulary diversity) ---
    # Very high TTR can be human (rich) OR very short text; AI clusters mid-range.
    # We flag *repetitive* low-diversity long texts and unnaturally even diversity.
    ttr = len(set(words)) / n_words if n_words else 0.5
    # AI tends to sit in a moderate 0.4-0.6 band on medium texts.
    ttr_ai = _clamp(1.0 - abs(ttr - 0.5) * 2.0) if n_words > 40 else 0.5

    # --- Metric 3: punctuation & informality density ---
    # Humans use more varied/expressive punctuation, contractions, casual markers.
    lower = text.lower()
    contraction_hits = sum(lower.count(c) for c in CONTRACTIONS)
    expressive = text.count("!") + text.count("?") + text.count("...") + text.count("—")
    informality = (contraction_hits + expressive) / max(1, n_sentences)
    # more informality -> more human. Scale so ~1+ per sentence reads human.
    informality_ai = _clamp(1.0 - informality)

    # --- Metric 4: AI marker phrases ---
    marker_hits = sum(1 for p in AI_MARKER_PHRASES if p in lower)
    marker_ai = _clamp(marker_hits / 3.0)  # 3+ markers -> strong AI signal

    # Weighted blend of the four structural cues.
    ai_likelihood = _clamp(
        0.35 * burstiness_ai
        + 0.20 * ttr_ai
        + 0.25 * informality_ai
        + 0.20 * marker_ai
    )

    metrics = {
        "word_count": n_words,
        "sentence_count": len(sentences),
        "mean_sentence_length": round(mean_len, 2),
        "sentence_length_cv": round(cv, 3),
        "type_token_ratio": round(ttr, 3),
        "informality_per_sentence": round(informality, 3),
        "ai_marker_hits": marker_hits,
        "sub_scores": {
            "burstiness_ai": round(burstiness_ai, 3),
            "ttr_ai": round(ttr_ai, 3),
            "informality_ai": round(informality_ai, 3),
            "marker_ai": round(marker_ai, 3),
        },
    }

    note = "short text: statistics unstable" if n_words < 40 else "ok"

    return {
        "ai_likelihood": round(ai_likelihood, 4),
        "metrics": metrics,
        "notes": note,
        "low_confidence": n_words < 40,
    }
