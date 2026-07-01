"""
Calibration harness. Runs the four canonical test inputs through the full
pipeline and prints signal scores, combined confidence, verdict, and label.

Run: python test_calibration.py
Works with or without a GROQ_API_KEY (stylometry always runs; LLM degrades).
"""

from dotenv import load_dotenv
load_dotenv()

from signals import stylometry, llm_signal
import scoring

CASES = {
    "clearly_AI": (
        "Artificial intelligence represents a transformative paradigm shift in "
        "modern society. It is important to note that while the benefits of AI are "
        "numerous, it is equally essential to consider the ethical implications. "
        "Furthermore, stakeholders across various sectors must collaborate to ensure "
        "responsible deployment."
    ),
    "clearly_human": (
        "ok so i finally tried that new ramen place downtown and honestly? "
        "underwhelming. the broth was fine but they put WAY too much sodium in it and "
        "i was thirsty for like three hours after. my friend got the spicy version and "
        "said it was better. probably won't go back unless someone drags me there"
    ),
    "borderline_formal_human": (
        "The relationship between monetary policy and asset price inflation has been "
        "extensively studied in the literature. Central banks face a fundamental "
        "tension between their mandate for price stability and the unintended "
        "consequences of prolonged low interest rates on equity and real estate "
        "valuations."
    ),
    "borderline_edited_ai": (
        "I've been thinking a lot about remote work lately. There are genuine "
        "tradeoffs -- flexibility and no commute on one side, isolation and blurred "
        "work-life boundaries on the other. Studies show productivity varies widely "
        "by individual and role type."
    ),
}


def main():
    for name, text in CASES.items():
        stylo = stylometry.analyze(text)
        llm = llm_signal.analyze(text)
        scored = scoring.combine_signals(llm, stylo)
        label = scoring.make_label(scored)
        print("=" * 70)
        print(f"CASE: {name}")
        print(f"  stylo ai_likelihood : {stylo['ai_likelihood']}")
        print(f"  llm   ai_likelihood : {llm['ai_likelihood']} (available={llm['available']})")
        print(f"  combined            : {scored['ai_likelihood']}")
        print(f"  VERDICT             : {scored['verdict']}  confidence={scored['confidence']}")
        print(f"  LABEL [{label['variant']}]: {label['headline']}")
    print("=" * 70)


if __name__ == "__main__":
    main()
