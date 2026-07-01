# Provenance Guard

A backend system a creative-sharing platform can plug into to classify submitted
text as human- or AI-written, score genuine confidence in that classification,
surface a plain-language transparency label, and handle creator appeals — with
rate limiting and a structured audit log for production safety.

The design goal is **honesty about uncertainty**, not binary verdicts. Perfect AI
detection is unsolved, so the system is built to say "we're not sure" when it isn't,
to bias against falsely accusing human writers, and to give creators a path to appeal.

---

## Quick start

```bash
python -m venv .venv
source .venv/Scripts/activate        # Windows Git Bash;  .venv\Scripts\activate on cmd
pip install -r requirements.txt
cp .env.example .env                  # then paste your GROQ_API_KEY into .env
python app.py                         # serves http://localhost:5000
```

The system runs **without** a Groq key too (stylometry-only, confidence capped at
0.70 and clearly flagged), but the LLM signal is needed to reach high-confidence
labels. `python test_calibration.py` runs the four canonical test inputs end-to-end.

### Endpoints

| Method | Path       | Purpose                                                |
|--------|------------|--------------------------------------------------------|
| POST   | `/submit`  | Classify text (rate limited). `{text, creator_id}`     |
| POST   | `/appeal`  | Contest a classification. `{content_id, creator_reasoning}` |
| GET    | `/log`     | Structured audit log (JSON)                            |
| GET    | `/queue`   | Appeal queue a human reviewer sees                     |
| GET    | `/stats`   | Analytics dashboard metrics (stretch)                  |
| GET    | `/health`  | Liveness + whether the LLM key is configured           |

---

## Architecture overview — the path a submission takes

```
POST /submit → [rate limiter] → Signal 1 (LLM/Groq)  ┐
                              → Signal 2 (Stylometry) ┴→ confidence scoring
   → verdict + confidence → transparency label → audit log → JSON response
```

1. `POST /submit {text, creator_id}` passes the **rate limiter** (10/min, 100/day).
2. The raw text fans out to **two independent signals**, each returning an
   `ai_likelihood` in `[0,1]`.
3. The **scoring module** fuses them (weighted average + disagreement penalty +
   one-signal ceiling) into a single combined `ai_likelihood`, then derives a
   **verdict** (`likely_ai` / `uncertain` / `likely_human`) and a **confidence** in
   `[0.5, 1.0]`.
4. The **label module** turns `(verdict, confidence)` into one of three plain-language
   transparency labels.
5. A structured row (both signal scores, combined score, verdict, confidence, label
   variant, timestamp) is written to the **SQLite audit log**.
6. The JSON response returns the content id, attribution, confidence, per-signal
   detail, and the label.

Appeals: `POST /appeal {content_id, creator_reasoning}` flips the original decision's
status to `under_review` and writes a linked appeal event to the audit log; a human
reviews it via `/queue`. See [planning.md](planning.md) for the full diagram and spec.

---

## Detection signals

Two **genuinely distinct** signals — one semantic, one structural — combined so the
pair is more informative than either alone.

### Signal 1 — LLM classification (Groq `llama-3.3-70b-versatile`)
- **What it measures:** whether the writing *reads* human or AI — voice, specificity
  of detail, emotional texture, logical flow, generic "LLM-ish" phrasing. A holistic
  judgment no formula can make.
- **Why I chose it:** it captures *meaning and coherence*, the dimension statistics
  are blind to. A human's lived specifics and uneven reasoning read differently from
  an LLM's fluent, hedged generality.
- **What it misses:** the model is itself imperfect and can be confidently wrong; it
  is biased toward labeling polished/formal writing "AI"; it is non-deterministic (run
  at temperature 0 to reduce variance); and submitted text could contain adversarial
  prompt injection. It produces an opinion, not proof.

### Signal 2 — Stylometric heuristics (pure Python)
- **What it measures:** four structural statistics — sentence-length **burstiness**
  (coefficient of variation), **type–token ratio** (vocabulary diversity),
  **punctuation/informality density** (contractions, `!?…`, casual markers), and
  **AI marker-phrase hits** ("it is important to note", "furthermore", "delve into"…).
- **Why I chose it:** it's genuinely independent of the LLM — purely structural, no
  notion of meaning. AI prose is *uniform* (even sentence lengths, sparse informality);
  human prose is *variable* (bursty sentences, contractions, expressive punctuation).
- **What it misses:** polished/edited human writing (essays, journalism) looks uniform
  → scores AI-like (the main false-positive risk); short texts (< 40 words) have
  unstable statistics; AI deliberately prompted to sound casual evades it. It knows
  nothing about whether the text actually *means* anything.

Both signals are shown in every response and log entry (individual `ai_likelihood`
scores alongside the combined score) — see the audit log sample below.

---

## Confidence scoring

**The confidence number is a design decision first.** We surface a **confidence in a
verdict**, in `[0.5, 1.0]` — *not* a raw probability of AI. **0.5 means "coin flip /
genuinely uncertain"; 1.0 means "as sure as this system gets".** So a 0.51 and a 0.95
produce visibly different labels, which was the whole point.

**How signals are combined:**
1. Weighted average when the LLM is available: `0.6·llm + 0.4·stylo` (the LLM is the
   stronger single signal for semantic coherence; stylometry is the independent check).
2. **Disagreement penalty:** if the two signals differ by more than 0.4, the combined
   score is pulled toward 0.5 — real disagreement means we're genuinely less sure.
3. **One-signal ceiling:** with no LLM key, we fall back to stylometry alone but cap
   confidence at 0.70 — one structural signal can never be "high confidence".
4. Confidence = `0.5 + min(0.5, |combined − 0.5| · 1.35)`. The 1.35 stretch
   compensates for our deliberately cautious signals (the LLM rarely exceeds ~0.85
   even on obvious AI text), so a clear lean still becomes a communicable "high
   confidence".

**Thresholds** (on combined `ai_likelihood`, 0 = human … 1 = AI):

| combined score | verdict        | | confidence | wording |
|----------------|----------------|-|------------|---------|
| ≥ 0.60         | `likely_ai`    | | ≥ 0.75     | high-confidence |
| 0.40 – 0.60    | `uncertain`    | | < 0.75     | hedged / uncertain |
| ≤ 0.40         | `likely_human` | | | |

**False-positive asymmetry.** Falsely calling a human's work AI is the worst outcome
on a writing platform, so the AI verdict clears a higher bar: an `likely_ai` result
whose combined score is under 0.70 has its confidence capped at 0.70, landing it in
the *uncertain* label instead of accusing the creator. This is where the hint's
asymmetry shows up in the design.

**How I validated it's meaningful.** I ran four deliberately chosen inputs (clearly
AI, clearly human, borderline formal human, lightly-edited AI) via
`test_calibration.py` and checked scores matched intuition; where a signal
misbehaved I printed both signal scores separately to find which one. The clearly-AI
and clearly-human cases land far apart; the two borderline cases correctly land in the
uncertain middle rather than being forced to a side.

### Two real submissions with noticeably different confidence (from live runs)

**High-confidence case — clearly human** (`author-bob`):
```json
{
  "attribution": "likely_human",
  "confidence": 0.9075,
  "signals": {
    "llm_groq":   {"ai_likelihood": 0.2,    "available": true},
    "stylometry": {"ai_likelihood": 0.1953},
    "combined_ai_likelihood": 0.1981,
    "signal_disagreement": 0.0047
  },
  "transparency_label": {"variant": "high_confidence_human",
    "headline": "✅ Likely human-written"}
}
```

**Lower-confidence case — borderline formal human** (`author-carol`):
```json
{
  "attribution": "uncertain",
  "confidence": 0.5961,
  "signals": {
    "llm_groq":   {"ai_likelihood": 0.6,    "available": true},
    "stylometry": {"ai_likelihood": 0.5279},
    "combined_ai_likelihood": 0.5712,
    "signal_disagreement": 0.0721
  },
  "transparency_label": {"variant": "uncertain",
    "headline": "❔ Uncertain — not enough signal to say"}
}
```

0.91 vs 0.60 — a large, meaningful gap that maps to two different labels, not a binary
flip at 0.5. (An egregiously AI text scored `combined 0.7466 → confidence 0.83 →
high_confidence_ai`, so all three variants are reachable.)

---

## Transparency label

Three variants, plain language, no jargon. `{conf}` is the confidence as a percentage.
The label text **differs by confidence level**, not just the number.

| Variant | Trigger | Exact text |
|---------|---------|-----------|
| **High-confidence AI** | `likely_ai` and confidence ≥ 0.75 | **⚠️ Likely AI-generated** — "Our analysis suggests this text was probably created with the help of AI (about {conf} confidence). This is an automated estimate, not a certainty. If you're the creator and you wrote this yourself, you can appeal and a human will review it." |
| **High-confidence human** | `likely_human` and confidence ≥ 0.75 | **✅ Likely human-written** — "Our analysis suggests this text was probably written by a person (about {conf} confidence). This is an automated estimate and not a guarantee of authorship." |
| **Uncertain** | everything else (incl. low-confidence leans) | **❔ Uncertain — not enough signal to say** — "We couldn't confidently determine whether this text was written by a person or generated by AI. Our analysis {leans slightly toward AI / leans slightly toward human / shows a mix of human and AI-like traits}, but the confidence is low ({conf}), so we are not making a call. No penalty is applied and the work is shown normally." |

Design notes: no jargon ("classifier", "logit") — a non-technical reader learns *what
the verdict is*, *how sure we are in plain %*, and *what to do about it*. The AI label
always names the appeal path; the uncertain label reassures that no penalty applies
(the false-positive-averse stance made visible in the UX).

---

## Rate limiting

**Limits: `10 per minute` and `100 per day`, per IP**, applied to `/submit` via
Flask-Limiter (in-memory storage).

**Reasoning, tied to real writing-platform usage:**
- A genuine creator submits their *own* work — a poem, a story excerpt, a few
  revisions. Even an active author iterating on drafts rarely exceeds a handful of
  submissions per minute; **10/min** leaves comfortable headroom for legitimate
  revision cycles while stopping a script from flooding the (paid, LLM-backed)
  pipeline.
- **100/day** caps a single IP's daily cost and blunts a slow-drip adversary who stays
  under the per-minute limit but tries to grind through the pipeline all day.
- The pipeline calls a metered LLM API, so unbounded traffic is a real cost and
  availability risk — the limit protects both the budget and honest users' latency.

**Evidence** (12 rapid requests; earlier submissions in the same minute already
counted toward the window, so 429s begin at request 8):
```
request 1 -> 200      request 7 -> 200
request 2 -> 200      request 8 -> 429
request 3 -> 200      request 9 -> 429
request 4 -> 200      request 10 -> 429
request 5 -> 200      request 11 -> 429
request 6 -> 200      request 12 -> 429
```
A 429 returns a friendly JSON message rather than a raw error page.

---

## Audit log

SQLite-backed, structured. Every classification and every appeal is a row capturing
timestamp, content id, creator, attribution, confidence, **both individual signal
scores**, signals used, status, label variant, and (for appeals) the reasoning + a
reference to the original decision. Read it via `GET /log`.

Sample (most recent first — a full submission history plus an appeal):

```json
{
  "entries": [
    {
      "id": 4, "event_type": "appeal",
      "content_id": "46879c25-e192-43df-958a-6f2de323b21e",
      "creator_id": "author-alice",
      "timestamp": "2026-07-01T01:21:41.015835+00:00",
      "attribution": "likely_ai", "confidence": 0.8329,
      "llm_score": 0.8, "stylo_score": 0.6665,
      "signals_used": ["llm_groq", "stylometry"],
      "status": "under_review", "label_variant": "high_confidence_ai",
      "appeal_reasoning": "I wrote this myself for a business essay. English is my second language so my writing is more formal and structured than typical, but it is my own work.",
      "detail": {"references_classification_id": 1}
    },
    {
      "id": 3, "event_type": "classification",
      "content_id": "fefffcd9-8cca-4888-981d-fba03c6993c2",
      "creator_id": "author-carol",
      "timestamp": "2026-07-01T01:21:40.691360+00:00",
      "attribution": "uncertain", "confidence": 0.5961,
      "llm_score": 0.6, "stylo_score": 0.5279,
      "signals_used": ["llm_groq", "stylometry"],
      "status": "classified", "label_variant": "uncertain"
    },
    {
      "id": 2, "event_type": "classification",
      "content_id": "3af77f44-dd09-4490-adbe-8b26b2d1c875",
      "creator_id": "author-bob",
      "timestamp": "2026-07-01T01:21:29.792852+00:00",
      "attribution": "likely_human", "confidence": 0.9075,
      "llm_score": 0.2, "stylo_score": 0.1953,
      "signals_used": ["llm_groq", "stylometry"],
      "status": "classified", "label_variant": "high_confidence_human"
    },
    {
      "id": 1, "event_type": "classification",
      "content_id": "46879c25-e192-43df-958a-6f2de323b21e",
      "creator_id": "author-alice",
      "timestamp": "2026-07-01T01:21:28.641462+00:00",
      "attribution": "likely_ai", "confidence": 0.8329,
      "llm_score": 0.8, "stylo_score": 0.6665,
      "signals_used": ["llm_groq", "stylometry"],
      "status": "under_review", "label_variant": "high_confidence_ai"
    }
  ]
}
```

Note row `id: 1` (the original classification) shows `status: under_review` after the
appeal (`id: 4`) was filed against it — the appeal is visible alongside the original
decision it contests.

---

## Appeals workflow

- **Who can appeal:** the creator of a classified piece, via its `content_id`.
- **What they provide:** `content_id` + `creator_reasoning` (free text).
- **What happens:** the original classification's status flips to `under_review`; a
  distinct appeal event is logged carrying the reasoning and a reference to the
  original decision; a confirmation echoing the original verdict is returned. No
  automated re-classification — a human decides.

```bash
curl -s -X POST http://localhost:5000/appeal -H "Content-Type: application/json" \
  -d '{"content_id":"46879c25-...","creator_reasoning":"I wrote this myself..."}'
```
```json
{
  "content_id": "46879c25-e192-43df-958a-6f2de323b21e",
  "status": "under_review",
  "message": "Your appeal has been received. This content is now under review by a human moderator...",
  "original_decision": {"attribution": "likely_ai", "confidence": 0.8329}
}
```
A human reviewer sees the pending appeals at `GET /queue`.

---

## Stretch features implemented

- **Ensemble detection.** The stylometry signal is itself a documented ensemble of
  four sub-signals with fixed weights (burstiness 0.35, type-token 0.20, informality
  0.25, marker-phrases 0.20), and it is combined with the LLM via a documented
  weighted vote (0.6/0.4). **Conflict resolution is explicit:** when the LLM and
  stylometry disagree by more than 0.4, the combined score is pulled toward 0.5
  (uncertain) proportional to the disagreement. Every sub-score and the
  `signal_disagreement` value are surfaced in the response and the audit log.
- **Analytics dashboard (`GET /stats`).** Returns ≥ 3 metrics: verdict breakdown and
  AI-vs-human ratio (detection pattern), appeal rate, and average confidence:
  ```json
  {"total_classifications": 10, "verdict_breakdown": {"likely_ai": 8, "likely_human": 1, "uncertain": 1},
   "ai_vs_human_ratio": 8.0, "total_appeals": 1, "appeal_rate": 0.1, "avg_confidence": 0.678}
  ```

---

## Known limitations

**The system will most reliably misclassify formal, structured writing by non-native
English speakers** (academic abstracts, business essays, technical prose). This is not
a data problem — it's baked into both signals: stylometry sees low sentence-length
burstiness and few contractions and reads "uniform → AI"; the LLM signal is
independently biased toward calling polished, generic-sounding prose "AI". Because both
signals err the same way, they *agree*, so the disagreement penalty doesn't save us —
the combined score can climb into AI territory for genuinely human writing. This is
exactly the false-positive the platform most wants to avoid, which is why the design
adds the AI-verdict confidence cap (marginal AI calls become *uncertain*) and the
appeal path, rather than pretending the detector is unbiased.

A second known failure: **minimalist or highly repetitive poetry**, where deliberate
repetition and simple vocabulary drive the type-token ratio and sentence uniformity
toward AI-like values even though the repetition is an artistic human choice.

---

## Spec reflection

**Where the spec helped.** Writing the three label variants *verbatim in planning.md
before any code* forced the confidence design to be a UX decision first: I had to
decide what "0.5" would mean to a reader (a coin flip, no call) before I could write
the uncertain label, and that pinned down the `[0.5, 1.0]` confidence range and the
0.75 high-confidence band. The label text drove the math, not the other way around —
exactly as the hint advised.

**Where the implementation diverged.** The spec's confidence formula was a plain
`0.5 + |combined − 0.5|`. In live testing that never reached the 0.75 high-confidence
band for AI text, because my cautious LLM prompt rarely emits above ~0.85 and
stylometry tops out around 0.66 — so even egregiously AI text capped at ~0.72 and *no
high-confidence-AI label was ever reachable*. I diverged by adding a 1.35 stretch
factor to the confidence mapping. This wasn't in the plan, but it was necessary to
make the spec's own three-variant design actually achievable given how conservatively
the real signals score. I kept the false-positive asymmetry cap intact so the stretch
didn't make AI accusations trigger-happy.

---

## AI usage

**Instance 1 — stylometry signal scaffolding.** I directed the AI tool (using the
Detection Signals section + the architecture diagram) to generate a pure-Python
`analyze(text)` returning an `ai_likelihood` in `[0,1]` from sentence-length variance,
type-token ratio, and punctuation density. Its first draft treated a *high* type-token
ratio as strongly AI-like — which is backwards for short human text, where TTR is
naturally high. **I overrode this**: I changed the TTR sub-score to flag the *moderate*
mid-range band AI clusters in (and to neutralize on very short texts), and I added the
AI-marker-phrase sub-signal and explicit weights, which the AI hadn't proposed.

**Instance 2 — scoring/label logic.** I asked the AI (using the Uncertainty
Representation + Label Variants sections) to generate `combine_signals` and
`make_label` matching my thresholds. The generated scoring did a clean weighted
average but **silently omitted the false-positive asymmetry** the spec called for —
it would happily emit a high-confidence AI verdict at combined 0.61. I revised it to
add the AI-verdict confidence cap below 0.70, the signal-disagreement penalty, and the
one-signal confidence ceiling for the no-LLM fallback. I also caught during testing
that the label variants were never reachable and added the confidence stretch factor
(see Spec reflection), verifying against `test_calibration.py` that all three
variants now trigger.

---

## Project layout

```
app.py                 Flask app: /submit /appeal /log /queue /stats /health + rate limiting
scoring.py             signal fusion, confidence, and the three transparency labels
audit.py               structured SQLite audit log + appeal queue + stats
signals/llm_signal.py  Signal 1 — Groq LLM classifier (graceful degradation)
signals/stylometry.py  Signal 2 — pure-Python stylometric ensemble
test_calibration.py    runs the four canonical test inputs end-to-end
planning.md            the spec written before implementation
```
