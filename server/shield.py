"""Is a forwarded voice note a scam? Nothing from the note is stored or logged here."""
import io
import logging
import pathlib
import shutil
import subprocess
import tempfile
import wave

from fastapi import HTTPException

from server import agent, sarvam, voice

log = logging.getLogger("kavalis")

MAX_SECONDS = 30  # the most Saaras takes in one request
MAX_BYTES = 10 * 1024 * 1024

UNREADABLE = "We could not read this as a voice note. Please send an ogg, opus, m4a, mp3, wav or webm file."
TOO_LONG = "This voice note is longer than 30 seconds. Please send a shorter part of it."
CANNOT_MEASURE = "This server can only read wav voice notes right now."
NO_WORDS = "We could not hear any words in this voice note. Please call the sender yourself before doing anything."
UNPROVEN_REASON = "sounds like a scam attempt"

# Fixed lines, never written from the note: a scammer must not be able to choose what is read to a parent.
ADVICE = {
    "en-IN": {
        "scam": "This sounds like a scam, so don't send any money or codes. "
                "Call your family member on their usual number to check.",
        "suspicious": "Please be careful and don't send money or codes yet. "
                      "First call the person back on a number you already know.",
        "no_signals": "No scam signals found. If money is involved, still check by calling them back.",
    },
    "hi-IN": {
        "scam": "यह धोखा लगता है, इसलिए कोई पैसा या कोड मत भेजिए। "
                "अपने परिवार वाले को उनके पुराने नंबर पर फ़ोन करके पूछ लीजिए।",
        "suspicious": "थोड़ा सावधान रहिए, अभी कोई पैसा या कोड मत भेजिए। "
                      "पहले किसी जाने-पहचाने नंबर पर फ़ोन करके पक्का कर लीजिए।",
        "no_signals": "धोखे का कोई संकेत नहीं मिला। अगर पैसे की बात है, तो फिर भी उन्हें वापस फ़ोन करके पूछ लीजिए।",
    },
    "te-IN": {
        "scam": "ఇది మోసంలా ఉంది, కాబట్టి డబ్బు గానీ కోడ్‌లు గానీ పంపకండి. "
                "మీ కుటుంబ సభ్యుల పాత నంబర్‌కి ఫోన్ చేసి అడిగి తెలుసుకోండి.",
        "suspicious": "జాగ్రత్తగా ఉండండి, ఇప్పుడే డబ్బు గానీ కోడ్‌లు గానీ పంపకండి. "
                      "ముందుగా మీకు తెలిసిన నంబర్‌కి ఫోన్ చేసి నిర్ధారించుకోండి.",
        "no_signals": "మోసం సంకేతాలు ఏవీ కనిపించలేదు. డబ్బు విషయమైతే, అయినా సరే తిరిగి ఫోన్ చేసి నిర్ధారించుకోండి.",
    },
}


def container(audio: bytes) -> str | None:
    """ffmpeg's demuxer for the formats WhatsApp exports, from the bytes. None for anything else."""
    if audio[:4] == b"RIFF" and audio[8:12] == b"WAVE":
        return "wav"
    if audio[:4] == b"OggS":
        return "ogg"
    if audio[:4] == b"\x1a\x45\xdf\xa3":
        return "matroska"
    if audio[4:8] == b"ftyp":
        return "mov"
    if audio[:3] == b"ID3" or (len(audio) > 1 and audio[0] == 0xFF and audio[1] & 0xE6 == 0xE2):
        return "mp3"
    return None


def _decode(audio: bytes, demuxer: str, ffmpeg: str) -> bytes:
    """16 kHz mono wav of at most MAX_SECONDS + 1, so that a longer note still measures as longer."""
    with tempfile.TemporaryDirectory() as tmp:
        src, dst = pathlib.Path(tmp) / "in", pathlib.Path(tmp) / "out.wav"
        src.write_bytes(audio)
        try:
            # The demuxer is named and only files may be opened: a playlist cannot make ffmpeg fetch anything.
            subprocess.run(
                [ffmpeg, "-nostdin", "-loglevel", "error", "-protocol_whitelist", "file", "-f", demuxer,
                 "-i", str(src), "-map", "0:a:0", "-t", str(MAX_SECONDS + 1), "-ac", "1", "-ar", "16000",
                 "-c:a", "pcm_s16le", str(dst)],
                check=True, capture_output=True, timeout=30,
            )
            return dst.read_bytes()
        except (subprocess.SubprocessError, OSError):
            raise HTTPException(400, UNREADABLE) from None


def _seconds(wav: bytes) -> float:
    try:
        with wave.open(io.BytesIO(wav)) as w:
            return w.getnframes() / w.getframerate()
    except (wave.Error, EOFError, ZeroDivisionError):
        raise HTTPException(400, UNREADABLE) from None


def prepare(audio: bytes) -> bytes:
    """The note as a wav known to be short enough. Refused otherwise, never cut.

    sarvam.stt cuts a long upload that Saaras rejects, so nothing unmeasured may reach it.
    """
    if not audio:
        raise HTTPException(400, "This file is empty. Please choose the voice note again.")
    if len(audio) > MAX_BYTES:
        raise HTTPException(413, "This file is too big. Please send a voice note of up to 30 seconds.")
    demuxer = container(audio)
    if demuxer is None:
        raise HTTPException(400, UNREADABLE)
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg:
        audio = _decode(audio, demuxer, ffmpeg)
    elif demuxer != "wav":
        raise HTTPException(503, CANNOT_MEASURE)
    seconds = _seconds(audio)
    if seconds > MAX_SECONDS:
        raise HTTPException(413, TOO_LONG)
    if not seconds:
        raise HTTPException(400, UNREADABLE)
    return audio


def verdict_for(risk: dict) -> str:
    if risk["scam"] >= voice.FIRM_SCAM:
        return "scam"
    return "suspicious" if risk["scam"] >= agent.RISK_CAUTION else "no_signals"


def advice_for(verdict: str, language: str) -> tuple[str, str]:
    """(the advice, its language). English if it cannot be put into the note's language."""
    if language in ADVICE:
        return ADVICE[language][verdict], language
    english = ADVICE["en-IN"][verdict]
    try:
        return sarvam.translate(english, language), language
    except sarvam.SarvamError as e:
        log.warning("Shield advice not translated: %s", e)
        return english, "en-IN"


def say(text: str, language: str, cache_dir: pathlib.Path) -> tuple[str, str]:
    """(audio_b64, mime) from voice.say, or plain Bulbul until that exists."""
    speak = getattr(voice, "say", None)
    if speak:
        return speak(text, language, fixed=True)
    return sarvam.tts(text, language, cache_dir), "audio/wav"


def judge(wav: bytes, language: str | None, cache_dir: pathlib.Path) -> dict:
    """Saaras, then Prism's live risk questions, then the advice spoken aloud."""
    transcript, detected = sarvam.stt(wav)
    if not transcript:
        raise HTTPException(422, NO_WORDS)
    risk = agent.assess([{"role": "caller", "text": transcript}])
    if risk is None:
        # No score is not a clean score.
        raise sarvam.SarvamError("shield: Prism gave no risk score")
    verdict = verdict_for(risk)
    reason = risk["reason"]
    if verdict != "no_signals" and reason in ("", agent.FLAGS["none"][1]):
        reason = UNPROVEN_REASON
    advice, language = advice_for(verdict, language or agent.speakable(detected))
    audio_b64, mime = say(advice, language, cache_dir)
    return {
        "transcript": transcript,
        "language": language,
        "verdict": verdict,
        "risk": risk,
        "reason": reason,
        "advice": advice,
        "audio_b64": audio_b64,
        "mime": mime,
    }
