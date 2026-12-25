"""The scam patterns Prism is asked about, and the instant keyword check for each."""
import pytest

from tests.test_app import (  # noqa: F401  (fake and client are fixtures)
    client, fake, get_call, say, start, system_prompt,
)

REASONS = {
    "isolation": "told to keep it secret",
    "remote_apk": "asked to install a remote-access app",
    "ussd_forward": "asked to dial a call-forwarding code",
    "safe_custody": "asked to move money to a 'safe' account",
    "pin_receive": "asked to enter a PIN to receive money",
    "contraband_parcel": "claims a parcel holds contraband",
    "delivery_otp": "delivery OTP: check the shop and item",
}
OLD_FLAGS = {"otp", "money", "identity", "threat", "official", "sales", "none"}


@pytest.mark.parametrize("flag", REASONS)
def test_prism_is_asked_about_the_pattern_and_its_reason_is_shown(client, fake, flag):
    fake.flag = flag
    call_id = start(client)["call_id"]
    say(client, call_id)
    [body] = fake.bodies("/v2/systemone")
    assert set(body["questions"]["flag"]["criteria"]) == OLD_FLAGS | set(REASONS)
    assert get_call(client, call_id)["live_risk"]["reason"] == REASONS[flag]


@pytest.mark.parametrize("flag, heard", [
    ("isolation", "Lock the door and stay on video with me"),
    ("isolation", "ఎవరికీ చెప్పొద్దు"),
    ("remote_apk", "Install this .apk file"),
    ("remote_apk", "TeamViewer खोलिए"),
    ("ussd_forward", "Dial *21* and your number"),
    ("safe_custody", "Move it to the RBI safe custody account"),
    ("safe_custody", "You must break your FD today"),
    ("pin_receive", "Enter your PIN to receive the money"),
    ("contraband_parcel", "Customs found drugs in your parcel"),
    ("contraband_parcel", "आपके पार्सल में ड्रग्स मिले हैं"),
])
def test_the_keyword_check_names_the_pattern_without_prism(client, fake, flag, heard):
    fake.transcript, fake.prism_status = heard, 500
    call_id = start(client)["call_id"]
    say(client, call_id)
    assert f"This call looks risky: {REASONS[flag]}." in system_prompt(fake)
