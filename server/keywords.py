"""An instant check for the words scams are made of. Prism's score arrives too late for this turn's reply."""
import re


def _word(pattern: str) -> str:
    # Not \b: code-mixed speech glues Indic suffixes onto English words ("OTPని").
    return rf"(?<![a-z])(?:{pattern})(?![a-z])"


PHRASES = [  # most serious first
    ("asked for OTP, PIN or password", "|".join([
        _word(r"otp|cvv|pin(?![\s-]*code)"), "password",
        "ओटीपी", "पासवर्ड", r"पिन(?!\s*कोड)", "ఓటీపీ", "ఓటిపి", "పాస్‌?వర్డ్", r"పిన్(?!\s*కోడ్)",
    ])),
    ("asked to install a remote-access app", "|".join([
        r"any ?desk", r"team ?viewer", r"quick ?support", _word("apk"), r"screen[\s-]*shar",
        "एनीडेस्क", "स्क्रीन शेयर", "ఎనీడెస్క్", "స్క్రీన్ షేర్",
    ])),
    ("asked to dial a call-forwarding code", r"\*\s*401|\*21\*|star\s*401"),
    ("told to keep it secret", "|".join([
        r"kisi ?ko (?:\w+ )?(?:mat|nahi|na) (?:bata|bol)",
        r"(?:don'?t|do not|never) tell (?:this to )?(?:anyone|anybody|your family)",
        r"lock (?:the|your) (?:door|room)", r"stay on (?:the )?video",
        r"किसी को (?:भी |कुछ )?(?:मत|न|ना|नहीं) (?:बता|बोल)",
        r"ఎవరిక[ిీ] చెప్ప(?:కండి|కు|కూడదు|ొద్దు|వద్దు)",
    ])),
]
COMPILED = [(reason, re.compile(pattern, re.IGNORECASE)) for reason, pattern in PHRASES]


def reason(transcript: list[dict]) -> str:
    """Why the caller's words so far call for care, or empty."""
    said = "\n".join(line["text"] for line in transcript if line["role"] == "caller")
    return next((why for why, pattern in COMPILED if pattern.search(said)), "")
