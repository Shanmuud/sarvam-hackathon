"""Latency of both voices on hard Indian telephony lines. Run by hand: it spends credits.

    python scripts/bench_tts.py

Writes BETA_FEEDBACK.md (gitignored) and both voices' clips under data/bench/, for listening.
"""
import pathlib
import statistics
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from server import sarvam, voice  # noqa: E402

LINES = [
    ("hi-IN", "OTP, CVV ya UPI PIN kisi ko mat batana."),
    ("hi-IN", "Aapke account se ₹1,24,999 debit hue hain."),
    ("hi-IN", "Aapka KYC update pending hai, IFSC code SBIN0001234 check kijiye."),
    ("hi-IN", "EMI ₹4,350 ki due date 5 January hai."),
    ("hi-IN", "<whisper> Sir, ek minute, main thoda dheere bolta hoon."),
    ("hi-IN", "[SIGH] <sad> Parcel aaj nahi aa payega, traffic bahut hai."),
    ("en-IN", "Your PNR 4521879630 is confirmed for coach B2, seat 34."),
    ("en-IN", "Please call 1930 or visit cybercrime.gov.in to report it."),
    ("te-IN", "మీ బ్యాంక్ KYC గడువు ముగిసింది, OTP చెప్పండి అని అడిగారు."),
    ("te-IN", "<happy> అమ్మా, మీ ₹2,500 refund వచ్చేసింది."),
    ("ta-IN", "உங்கள் electricity bill ₹1,780, நாளைக்குள் கட்ட வேண்டும்."),
    ("ta-IN", "<happy> அப்பா, உங்க courier இன்னைக்கு சாயங்காலம் வரும்."),
]
VOICES = [("Bulbul v4 Flash", False), ("Sarvam's latest TTS model", True)]


def main(report: pathlib.Path = ROOT / "BETA_FEEDBACK.md", audio_dir: pathlib.Path = ROOT / "data" / "bench"):
    audio_dir.mkdir(parents=True, exist_ok=True)
    # Without a configured model the second column would be Flash under the wrong name.
    configured = voice.expressive_model() != voice.FLASH_MODEL
    times = {label: [] for label, _ in VOICES}
    rows = []
    for number, (language, text) in enumerate(LINES, 1):
        cells = []
        for label, expressive in VOICES:
            if expressive and not configured:
                cells.append("not configured")
                continue
            try:
                speech = voice.speak(text, language, "warm", expressive=expressive)
            except sarvam.SarvamError as e:
                cells.append(f"failed ({e})")
                continue
            times[label].append(speech.ms)
            cells.append(f"{speech.ms} ms")
            extension = "mp3" if speech.mime == "audio/mpeg" else "wav"
            suffix = "latest" if expressive else "flash"  # never the model ID
            (audio_dir / f"{number:02d}-{language}-{suffix}.{extension}").write_bytes(speech.audio)
        rows.append(f"| {number} | {language} | {text.replace('|', '/')} | {cells[0]} | {cells[1]} |")
        print(f"{number}/{len(LINES)}: {' | '.join(cells)}")

    header = "| # | Language | Line | " + " | ".join(label for label, _ in VOICES) + " |"
    medians = [
        f"- {label}: median {round(statistics.median(ms))} ms over {len(ms)} lines" if ms
        else f"- {label}: no successful request"
        for label, ms in times.items()
    ]
    notes = "Listening notes (data/bench/):\n\n- "
    report.write_text(
        "\n".join(["# TTS beta feedback", "", *medians, "", header, "|---|---|---|---|---|", *rows, "", notes, ""]),
        encoding="utf-8",
    )
    print(f"wrote {report.name}")


if __name__ == "__main__":
    main()
