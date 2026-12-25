"""An instant check for the words scams are made of. Prism's score arrives too late for this turn's reply."""
import re

from server.agent import FLAGS


def _word(pattern: str) -> str:
    # Not \b: code-mixed speech glues Indic suffixes onto English words ("OTPని").
    return rf"(?<![a-z])(?:{pattern})(?![a-z])"


PHRASES = [  # Prism's flag names, most specific first
    ("remote_apk", "|".join([
        r"any ?desk", r"team ?viewer", r"quick ?support", _word("apk"), r"screen[\s-]*shar",
        "एनीडेस्क", "स्क्रीन शेयर", "ఎనీడెస్క్", "స్క్రీన్ షేర్",
    ])),
    ("ussd_forward", r"\*\s*401|\*21\*|star\s*401"),
    ("pin_receive", "|".join([
        _word("pin") + r".{0,30}(?<![a-z])(?:receive|get (?:the |your )?money|refund)",
        r"(?:receive|get) (?:the |your )?money.{0,30}" + _word("pin"),
    ])),
    ("safe_custody", "|".join([
        r"safe custody", r"break (?:your |the )?(?:fd(?![a-z])|fixed deposit)",
    ])),
    ("contraband_parcel", "|".join([
        r"(?:parcel|package|courier).{0,60}(?:drugs|narcotic|mdma|illegal)",
        r"(?:drugs|narcotic|mdma|illegal).{0,60}(?:parcel|package|courier)",
        r"पार्सल.{0,60}(?:ड्रग|गैरकानूनी)", r"पार्सल.{0,60}(?:नशीले)",
        r"(?:పార్సెల్|పార్శిల్).{0,60}డ్రగ్స్",
    ])),
    ("otp", "|".join([
        _word(r"otp|cvv|pin(?![\s-]*code)"), "password",
        "ओटीपी", "पासवर्ड", r"पिन(?!\s*कोड)", "ఓటీపీ", "ఓటిపి", "పాస్‌?వర్డ్", r"పిన్(?!\s*కోడ్)",
    ])),
    ("isolation", "|".join([
        r"kisi ?ko (?:\w+ )?(?:mat|nahi|na) (?:bata|bol)",
        r"(?:don'?t|do not|never) tell (?:this to )?(?:anyone|anybody|your family)",
        r"lock (?:the|your) (?:door|room)", r"stay on (?:the )?video",
        r"किसी को (?:भी |कुछ )?(?:मत|न|ना|नहीं) (?:बता|बोल)",
        r"ఎవరిక[ిీ] చెప్ప(?:కండి|కు|కూడదు|ొద్దు|వద్దు)",
    ])),
]
COMPILED = [(FLAGS[flag][1], re.compile(pattern, re.IGNORECASE)) for flag, pattern in PHRASES]


def reason(transcript: list[dict]) -> str:
    """Why the caller's words so far call for care, or empty."""
    said = "\n".join(line["text"] for line in transcript if line["role"] == "caller")
    return next((why for why, pattern in COMPILED if pattern.search(said)), "")
