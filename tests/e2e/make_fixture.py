"""Regenerates fixtures/caller.wav with Bulbul. Spends credits; the wav is committed, so rarely needed.

Run from the repo root: python -m tests.e2e.make_fixture   (needs SARVAM_API_KEY and ffmpeg)
"""
import base64
import pathlib
import subprocess
import tempfile

from server import sarvam

LINE = "मैं रमेश हूँ, आपका कूरियर लाया हूँ।"
FIXTURE = pathlib.Path(__file__).parent / "fixtures" / "caller.wav"


def main() -> None:
    FIXTURE.parent.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        speech = pathlib.Path(tmp) / "speech.wav"
        speech.write_bytes(base64.b64decode(sarvam.tts(LINE, "hi-IN", pathlib.Path(tmp) / "cache")))
        # Chromium loops the file as its microphone; the pause separates one repeat from the next.
        subprocess.run(
            ["ffmpeg", "-y", "-loglevel", "error", "-i", str(speech), "-af", "apad=pad_dur=0.6",
             "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", "-bitexact", str(FIXTURE)],
            check=True,
        )
    print(f"wrote {FIXTURE} ({FIXTURE.stat().st_size} bytes)")


if __name__ == "__main__":
    main()
