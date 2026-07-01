# Provenance Guard — Planning & Spec

*Written before implementation (Milestone 2). This is the design contract the code
implements. Updated once before adding stretch features (see the changelog at the
bottom).*

## Problem & Architecture Narrative

Provenance Guard is a backend a creative-sharing platform can call to answer one
question about a piece of submitted text: *does this read as human-written or
AI-generated, and how sure are we?* The system never claims certainty — perfect AI
detection is unsolved — so its job is to produce an **honest, calibrated confidence**
and a **plain-language label**, and to give creators a **path to appeal**.

The path a single submission takes:

1. A creator (or the platform on their behalf) `POST`s `{text, creator_id}` to
   `/submit`. The request first passes the **rate limiter**.
2. The text runs through **two independent detection signals**:
   - **Signal 1 — LLM (Groq `llama-3.3-70b-versatile`)**: a holistic semantic read.
   - **Signal 2 — Stylometry**: pure-Python structural statistics.
3. Both signals emit an `ai_likelihood` in `[0,1]`. The **scoring module** combines
   them (weighted average + disagreement penalty + one-signal ceiling) into a single
   `ai_likelihood`, then derives a **verdict** (`likely_ai` / `uncertain` /
   `likely_human`) and a **confidence** in `[0.5, 1.0]`.
4. The **label module** maps `(verdict, confidence)` to one of three plain-language
   **transparency label** variants.
5. Everything is written to the **audit log** (SQLite): content id, creator, both
   signal scores, combined score, verdict, confidence, label variant, timestamp.
6. The structured JSON response — content id, attribution, confidence, per-signal
   detail, and the label — returns to the caller.

The appeal path: a creator `POST`s `{content_id, creator_reasoning}` to `/appeal`.
The system flips the original classification's status to `under_review`, writes a
distinct **appeal event** into the audit log that references the original decision,
and returns a confirmation. No automated re-classification — a human reviews.

## Architecture

```
                            ┌───────────────────────────────────────────┐
                            │              SUBMISSION FLOW                │
                            └───────────────────────────────────────────┘

  creator ──{text, creator_id}──►  [ Rate Limiter ]  ──(within 10/min)──►  POST /submit
                                        │
                                        │ raw text
                                        ▼
                    ┌───────────────────┴────────────────────┐
                    │                                         │
              raw text                                   raw text
                    ▼                                         ▼
        ┌───────────────────────┐              ┌──────────────────────────┐
        │ Signal 1: LLM (Groq)  │              │ Signal 2: Stylometry      │
        │ semantic/holistic     │              │ structural statistics     │
        │  -> ai_likelihood 0–1 │              │  -> ai_likelihood 0–1      │
        └───────────┬───────────┘              └────────────┬─────────────┘
                    │ llm_score                              │ stylo_score
                    └───────────────┬────────────────────────┘
                                    ▼
                       ┌─────────────────────────┐
                       │  Confidence Scoring      │
                       │  weighted avg +          │
                       │  disagreement penalty +  │
                       │  1-signal ceiling        │
                       │  -> combined score       │
                       │  -> verdict + confidence │
                       └───────────┬─────────────┘
                                   │ (verdict, confidence)
                                   ▼
                       ┌─────────────────────────┐
                       │  Transparency Label      │
                       │  3 plain-language        │
                       │  variants                │
                       └───────────┬─────────────┘
                                   │ label text
                    ┌──────────────┴───────────────┐
                    ▼                               ▼
        ┌───────────────────────┐      ┌──────────────────────────┐
        │  Audit Log (SQLite)   │      │  JSON response to caller  │
        │  structured row       │      │  id, attribution,         │
        │  (both scores, etc.)  │      │  confidence, label,       │
        └───────────────────────┘      │  per-signal detail        │
                                        └──────────────────────────┘

                            ┌───────────────────────────────────────────┐
                            │                APPEAL FLOW                  │
                            └───────────────────────────────────────────┘

  creator ──{content_id, creator_reasoning}──►  POST /appeal
                                    │
                                    ▼
                       ┌─────────────────────────┐
                       │ Audit Log               │
                       │  1. find original row   │
                       │  2. status -> under_review
                       │  3. insert appeal event │
                       │     (refs original id)  │
                       └───────────┬─────────────┘
                                   │ confirmation + original decision
                                   ▼
                          JSON response to creator
                          (status: under_review)
```

**Narrative.** In the submission flow, raw text fans out to two independent signals
whose `ai_likelihood` scores are fused into one calibrated confidence and verdict,
turned into a plain-language label, and persisted to the audit log before the JSON
response returns. In the appeal flow, a `content_id` + reasoning flips the original
decision to `under_review` and writes a linked appeal event into the same audit log,
so a human reviewer sees the appeal next to the decision it contests.

## 1. Detection Signals

Two **genuinely distinct** signals — one semantic, one structural — so the
combination is more informative than either alone.

### Signal 1 — LLM classification (Groq `llama-3.3-70b-versatile`)
- **Measures:** whether the writing *reads* human or AI — voice, specificity of
  detail, emotional texture, logical flow, generic "LLM-ish" phrasing. A holistic
  judgment statistics can't make.
- **Why it differs H vs AI:** humans embed lived specifics and uneven reasoning; LLMs
  produce fluent, generic, well-hedged prose.
- **Output:** `ai_probability` in `[0,1]` (via a JSON-only prompt, temperature 0) +
  a one-sentence rationale.
- **Blind spot:** the model is itself imperfect and biased toward calling polished /
  formal writing "AI"; it's non-deterministic; and text can contain adversarial
  prompt injection. It also can't *prove* anything — it's an opinion.

### Signal 2 — Stylometric heuristics (pure Python)
- **Measures:** structural statistics — (a) **sentence-length burstiness**
  (coefficient of variation), (b) **type–token ratio** (vocabulary diversity),
  (c) **punctuation / informality density** (contractions, `!?…`, casual markers),
  (d) **AI marker-phrase hits** ("it is important to note", "furthermore", "delve
  into", …).
- **Why it differs H vs AI:** AI text is *uniform* — even sentence lengths, moderate
  diversity, sparse informality. Human text is *variable* — bursty sentences,
  contractions, expressive punctuation.
- **Output:** a single blended `ai_likelihood` in `[0,1]` plus the metric breakdown.
- **Blind spot:** polished/edited human writing (essays, journalism) looks uniform →
  scores AI-like (false-positive risk); very short texts have unstable statistics;
  AI deliberately prompted to sound casual evades it. Knows nothing about *meaning*.

### Combining them
Weighted average `0.6·llm + 0.4·stylo` when the LLM is available. Then:
- **Disagreement penalty:** if the two signals differ by > 0.4, pull the combined
  score toward 0.5 (we are genuinely less sure).
- **One-signal ceiling:** if the LLM is unavailable (no key / API error), fall back to
  stylometry alone but cap confidence at 0.70 — one structural signal can never be
  "high confidence".

## 2. Uncertainty Representation

**Decision made first:** the number we surface is a **confidence in a verdict**, in
`[0.5, 1.0]`, *not* a raw probability of AI. **0.5 = coin flip / genuinely uncertain;
1.0 = as sure as this system gets.** A user seeing "60%" should read "leaning, but
not confident", and a 0.51 must produce a visibly different label than a 0.95.

Mapping: combine signals into `combined ∈ [0,1]` (0 = human, 1 = AI). Then
`confidence = 0.5 + min(0.5, |combined − 0.5| · 1.35)`. The 1.35 stretch compensates
for our deliberately cautious signals (the LLM rarely exceeds ~0.85 even on obvious AI).

**Thresholds:**

| combined `ai_likelihood` | verdict        |
|--------------------------|----------------|
| ≥ 0.60                   | `likely_ai`    |
| 0.40 – 0.60              | `uncertain`    |
| ≤ 0.40                   | `likely_human` |

**Confidence band:** `confidence ≥ 0.75` → "high confidence" wording; below → hedged.

**False-positive asymmetry (a design requirement):** falsely calling a human's work
AI is the worst outcome on a writing platform, so the AI verdict clears a higher bar:
an `likely_ai` verdict whose combined score is below 0.70 has its confidence capped at
0.70 — it lands in the *uncertain* label rather than accusing the creator.

## 3. Transparency Label — the three variants

Written out now, before building the UI. Plain language, no jargon. `{conf}` is the
confidence as a percentage.

**High-confidence AI** (`verdict == likely_ai` and `confidence ≥ 0.75`):
> **⚠️ Likely AI-generated**
> Our analysis suggests this text was probably created with the help of AI (about
> {conf} confidence). This is an automated estimate, not a certainty. If you're the
> creator and you wrote this yourself, you can appeal and a human will review it.

**High-confidence human** (`verdict == likely_human` and `confidence ≥ 0.75`):
> **✅ Likely human-written**
> Our analysis suggests this text was probably written by a person (about {conf}
> confidence). This is an automated estimate and not a guarantee of authorship.

**Uncertain** (everything else — including low-confidence AI/human leans):
> **❔ Uncertain — not enough signal to say**
> We couldn't confidently determine whether this text was written by a person or
> generated by AI. Our analysis {leans slightly toward AI / leans slightly toward
> human / shows a mix of human and AI-like traits}, but the confidence is low
> ({conf}), so we are not making a call. No penalty is applied and the work is shown
> normally.

## 4. Appeals Workflow

- **Who:** the creator of a classified piece (identified by `content_id`).
- **They provide:** `content_id` + `creator_reasoning` (free-text explanation).
- **System does:** (1) looks up the most recent classification for that `content_id`;
  (2) updates its status to `under_review`; (3) inserts a distinct **appeal event**
  into the audit log carrying the reasoning and a reference to the original decision's
  row id; (4) returns a confirmation echoing the original verdict/confidence. **No
  automated re-classification.**
- **What a human reviewer sees (`GET /queue`):** every appeal event — the contested
  `content_id`, the original verdict + confidence, both signal scores, and the
  creator's reasoning — so they can judge the appeal against the original evidence.

## 5. Anticipated Edge Cases

1. **Formal, structured human writing by a non-native English speaker** (e.g. an
   academic abstract or business essay). Both signals lean AI: stylometry sees low
   burstiness + few contractions; the LLM is biased toward calling polished prose AI.
   This is our worst false-positive risk — mitigated by the AI-verdict confidence cap
   pushing marginal cases into *uncertain*, plus the appeal path. (The `author-alice`
   / `author-carol` cases in testing exercise exactly this.)
2. **A minimalist / repetitive poem** — deliberate repetition, simple vocabulary,
   short even lines. Stylometry misreads low type-token ratio and uniform line length
   as AI, even though the repetition is an artistic human choice. The LLM helps here
   (it recognizes poetic intent), and disagreement between the two pulls the result
   toward *uncertain* rather than a confident wrong call.
3. **Very short submissions (< 40 words)** — stylometric statistics are unstable;
   flagged with `low_confidence` in the signal output.
4. **Lightly-edited AI output** — a human rewrites a few AI sentences. Sits genuinely
   mid-range; the system correctly reports *uncertain* rather than forcing a call.

## Architecture Section (reference for M3–M5 code generation)

*(diagram above under `## Architecture`)* — used as context when prompting the AI
tool to generate the Flask skeleton, signal functions, and scoring logic so the
generated code matches the contract (signal outputs in `[0,1]`, thresholds above,
label variants verbatim).

## AI Tool Plan

**M3 — submission endpoint + first signal.**
- *Provide:* the `## Architecture` diagram + Detection Signals (Signal 1) section.
- *Ask for:* Flask app skeleton with a `POST /submit` route stub, and the Groq signal
  function returning `{ai_likelihood, rationale, available}`.
- *Verify:* call the signal function directly on 3 inputs and confirm it returns a
  float in `[0,1]`; confirm the route returns `content_id` before wiring logic in.

**M4 — second signal + confidence scoring.**
- *Provide:* Detection Signals (Signal 2) + Uncertainty Representation + diagram.
- *Ask for:* the stylometry function and the `combine_signals` scoring logic.
- *Verify:* run the 4 canonical test inputs; confirm clearly-AI vs clearly-human
  produce visibly different scores and that the implemented thresholds match the table
  above (AI tools sometimes drift from the spec's ranges — correct if so).

**M5 — production layer.**
- *Provide:* Transparency Label variants + Appeals Workflow + diagram.
- *Ask for:* the `make_label` function and the `POST /appeal` endpoint.
- *Verify:* confirm all three label variants are reachable by feeding inputs at
  different confidence levels; confirm an appeal flips status to `under_review` and
  appears in the log.

## Changelog
- **Pre-implementation:** questions 1–5, architecture, AI tool plan (this document).
- **Before stretch features:** added `## Stretch` plan below.

## Stretch (planned before building)
- **Ensemble detection (3+ signals):** the stylometry signal is itself an internal
  ensemble of 4 sub-metrics with documented weights (burstiness 0.35, TTR 0.20,
  informality 0.25, marker-phrases 0.20); combined with the LLM that is a documented
  weighted vote (0.6/0.4) with an explicit conflict-resolution rule (disagreement
  penalty). Individual sub-scores are surfaced in the response and log.
- **Analytics dashboard:** `GET /stats` returns verdict breakdown, AI-vs-human ratio,
  appeal rate, and average confidence.
