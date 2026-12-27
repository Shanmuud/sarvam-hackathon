"""One caller turn, and the end of a call.

A call's state lock is held only to read or write it, never while Sarvam is being asked something,
so the owner's requests are answered at once. Turns and summaries of one call still run one at a
time, behind its busy lock.
"""
import logging
from concurrent.futures import wait
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import NamedTuple

from fastapi import HTTPException

from server import agent, keywords, sarvam, voice
from server.store import Store

log = logging.getLogger("kavalis")

MAX_OWNER_RETRIES = 2  # then the message is marked failed and dropped from the queue
# Each turn can spend credits, so heard or not, failed or not, they all count.
MAX_TURNS_PER_CALL = 12
MAX_SUMMARY_ATTEMPTS = 3  # for the public routes; the owner may always ask again


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def line(role: str, text: str) -> dict:
    return {"role": role, "text": text, "ts": now()}


def _owner_line(message: dict, **extra) -> dict:
    return {"role": "owner", "text": message["text"], "ts": message["ts"], **extra}


def _warning(risk: dict | None, previous: dict | None) -> str:
    return (risk["reason"] or "possible scam") if agent.is_risky(risk, previous) else ""


def _usable(risk: dict | None) -> dict | None:
    # A repaired calls.json holds null where it had NaN.
    return risk if risk and risk.get("scam") is not None else None


class Reply(NamedTuple):
    text: str
    speech: tuple[str, str]  # (base64 audio, mime type), from voice.say
    done: bool
    sent: range | list = []  # positions in the owner's queue that were spoken
    unsent: range | list = []  # and those that could not be
    hung_up: bool = False


class Calls:
    def __init__(self, store: Store):
        self.store = store
        voice.use_cache(store.tts_dir)
        self._cautions: dict[str, str] = {}  # why each live call looked risky at its last score
        self._turns: dict[str, int] = {}
        self._summaries: dict[str, int] = {}

    def require(self, call_id: str) -> dict:
        call = self.store.get(call_id)
        if call is None:
            raise HTTPException(404, "No such call")
        return call

    @contextmanager
    def editing(self, call_id: str):
        """The call as it is now, saved on the way out. Never ask Sarvam anything in here."""
        with self.store.lock(call_id):
            call = self.require(call_id)
            yield call
            self.store.save(call)

    def turn(self, call_id: str, audio: bytes) -> dict:
        with self.store.busy(call_id):
            if self.require(call_id)["status"] != "live":
                raise HTTPException(409, "Call has ended")
            count = self._turns[call_id] = self._turns.get(call_id, 0) + 1
            # Past the limit (earlier turns failed) the audio is not even transcribed.
            silent = not audio or count > MAX_TURNS_PER_CALL  # a phone line that recorded nothing
            caller_text, detected = ("", None) if silent else sarvam.stt(audio)
            heard = line("caller", caller_text) if caller_text else None
            # The owner sees the words now, not when the reply is ready.
            with self.editing(call_id) as call:
                language = agent.speakable(detected, call["language"]) if heard else call["language"]
                call["live_risk"] = _usable(call["live_risk"])
                earlier = self._caution(call)
                if heard:
                    call["transcript"].append(heard)

            scoring = None
            if heard and not call["hangup_requested"]:
                scoring = agent.POOL.submit(self._score, call_id, call["transcript"])
            try:
                reply = self._reply(call, language, heard, earlier, count >= MAX_TURNS_PER_CALL)
                # The owner hung up while this goodbye was being made: there is no next turn.
                if reply.done and not reply.hung_up and self.require(call_id)["hangup_requested"]:
                    reply = self._hang_up(language)
            except Exception:
                if scoring:
                    wait([scoring])
                if heard:  # the turn did not happen, so it can be retried
                    with self.editing(call_id) as call:
                        call["transcript"].remove(heard)
                raise
            if scoring:
                wait([scoring])
            self._commit(call_id, language, reply)

        return {
            "caller_text": caller_text,
            "language": language,
            "reply_text": reply.text,
            "reply_audio_b64": reply.speech[0],
            "reply_audio_mime": reply.speech[1],
            "done": reply.done,
        }

    def _caution(self, call: dict) -> str:
        """Why earlier turns looked risky, or empty."""
        if call["call_id"] in self._cautions:
            return self._cautions[call["call_id"]]
        return _warning(_usable(call.get("live_risk")), None)

    def _score(self, call_id: str, transcript: list[dict]) -> None:
        """Ask Prism, and put its answer on the dashboard as soon as it arrives."""
        try:
            risk = agent.assess(transcript)
            if risk:
                with self.editing(call_id) as call:
                    self._cautions[call_id] = _warning(risk, _usable(call.get("live_risk")))
                    call["live_risk"] = risk
        except Exception:  # a score is never worth losing the turn over
            log.exception("Live risk crashed")

    def _hang_up(self, language: str) -> Reply:
        text = agent.hangup_warning(language)
        return Reply(text, voice.say(text, language, fixed=True), True, hung_up=True)

    def _reply(self, call: dict, language: str, heard: dict | None, earlier: str, last: bool) -> Reply:
        if call["hangup_requested"]:
            return self._hang_up(language)  # queued messages stay undelivered
        if last:  # nothing more may be spent on this call
            text = agent.GOODBYE.get(language, agent.GOODBYE["en-IN"])
            return Reply(text, voice.say(text, language, fixed=True), True)
        transcript, queue = call["transcript"], call["pending_owner_messages"]

        # After a failure the oldest goes alone, so one bad message cannot sink the others.
        batch = queue[:1] if queue and queue[0].get("attempts") else queue
        translations = agent.relay([m["text"] for m in batch], language)
        sent = [i for i, said in enumerate(translations) if said]
        unsent = [i for i, said in enumerate(translations) if not said]
        if sent:
            # The owner's message is the reply, word for word.
            text = " ".join(translations[i] for i in sent)
            done = agent.is_last_turn(transcript)
            if done:
                text = f"{text} {agent.GOODBYE.get(language, agent.GOODBYE['en-IN'])}"
            try:
                return Reply(text, voice.say(text, language), done, sent, unsent)
            except sarvam.SarvamError as e:
                # A message Bulbul will not speak must not fail every later turn.
                log.warning("Owner message not spoken: %s", e)
                unsent = range(len(batch))

        if heard:
            flag = keywords.flag(transcript)
            warning = agent.FLAGS[flag][1] if flag else earlier
            text, done = agent.respond(transcript, language, warning)
        else:
            text, done = agent.REPEAT.get(language, agent.REPEAT["en-IN"]), False
        # respond() may also hand back a set line, when the model's answer could not be used.
        fixed = text in {*agent.REPEAT.values(), *agent.GOODBYE.values()}
        return Reply(text, voice.say(text, language, fixed=fixed), done, unsent=unsent)

    def _commit(self, call_id: str, language: str, reply: Reply) -> None:
        with self.editing(call_id) as call:
            # Only turns take messages off the queue, so positions still match; later ones are kept.
            queue = call["pending_owner_messages"]
            given_up = []
            for i in reply.unsent:
                queue[i]["attempts"] = queue[i].get("attempts", 0) + 1
                if queue[i]["attempts"] > MAX_OWNER_RETRIES:
                    given_up.append(i)
            call["transcript"] += [_owner_line(queue[i], failed=True) for i in given_up]
            call["transcript"] += [_owner_line(queue[i]) for i in reply.sent]
            call["transcript"].append(line("agent", reply.text))
            call["pending_owner_messages"] = [
                m for i, m in enumerate(queue) if i not in reply.sent and i not in given_up
            ]
            call["language"] = language
            if reply.done:
                call["status"] = "ended"
                self._cautions.pop(call_id, None)
            if reply.hung_up:
                call["ended_by"] = "owner"

    def finish(self, call_id: str, ended_by: str | None = None, owner: bool = False) -> dict:
        """End the call and summarise it. Safe to repeat; retries a summary that failed."""
        with self.store.busy(call_id):
            call = self.require(call_id)
            if call["status"] == "ended":
                if call["summary_status"] in ("ready", "empty"):
                    return call
                if not owner and self._summaries.get(call_id, 0) >= MAX_SUMMARY_ATTEMPTS:
                    return call
            with self.editing(call_id) as call:
                if call["status"] != "ended":
                    call["status"], call["ended_by"] = "ended", ended_by
                call["summary_status"] = "pending" if agent.heard_caller(call["transcript"]) else "empty"
            self._cautions.pop(call_id, None)
            if call["summary_status"] == "empty":
                return call

            self._summaries[call_id] = self._summaries.get(call_id, 0) + 1
            try:
                summary = agent.summarise(call["transcript"])
            except Exception:  # whatever went wrong, the summary must not stay pending
                log.exception("Summary crashed")
                summary = None
            with self.editing(call_id) as call:
                call["summary"] = summary
                call["summary_status"] = "ready" if summary else "failed"
            return call
