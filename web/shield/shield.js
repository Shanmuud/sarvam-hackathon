// Upload a voice note, show the verdict. Everything from the note is set with textContent.
const VERDICTS = {
  scam: { title: "This looks like a scam", icon: "!" },
  suspicious: { title: "Be careful", icon: "?" },
  no_signals: { title: "No scam signals found", icon: "i" },
};
const FAILED = "We could not check this note. Please try again, and do not send money until you have called the sender.";

const $ = (id) => document.getElementById(id);
const note = $("note");
const audio = $("audio");

function showError(message) {
  $("error").textContent = message;
  $("error").hidden = false;
}

function setPlaying(playing) {
  $("playIcon").textContent = playing ? "■" : "▶";
  $("playLabel").textContent = playing ? "Stop" : "Play the advice";
}

function show(result) {
  const verdict = VERDICTS[result.verdict];
  $("result").dataset.verdict = result.verdict;
  $("verdictIcon").textContent = verdict.icon;
  $("verdictTitle").textContent = verdict.title;
  $("advice").textContent = result.advice;
  $("advice").lang = result.language;
  $("reason").textContent = `Why: ${result.reason}`;
  $("reason").hidden = result.verdict === "no_signals";
  $("transcript").textContent = result.transcript;
  audio.src = `data:${result.mime};base64,${result.audio_b64}`;
  setPlaying(false);
  $("result").hidden = false;
  $("verdictTitle").focus();
}

async function check(file) {
  audio.pause();
  $("result").hidden = true;
  $("error").hidden = true;
  $("status").textContent = "Checking…";
  note.disabled = true;

  const body = new FormData();
  body.append("audio", file);
  body.append("language", $("language").value);
  try {
    const response = await fetch("/api/shield/voice-note", { method: "POST", body });
    const data = await response.json();
    if (response.ok) show(data);
    // A 502 names Sarvam, which tells a parent nothing about what to do.
    else showError(response.status < 500 && typeof data.detail === "string" ? data.detail : FAILED);
  } catch {
    showError(FAILED);
  } finally {
    $("status").textContent = "";
    note.disabled = false;
    note.value = ""; // so that the same file can be chosen again
  }
}

note.addEventListener("change", () => {
  if (note.files.length) check(note.files[0]);
});

$("play").addEventListener("click", () => {
  if (audio.paused) {
    audio.play().catch(() => showError("This phone could not play the advice. Please read it above."));
  } else {
    audio.pause();
    audio.currentTime = 0;
  }
});

for (const [event, playing] of [["play", true], ["pause", false], ["ended", false]]) {
  audio.addEventListener(event, () => setPlaying(playing));
}
