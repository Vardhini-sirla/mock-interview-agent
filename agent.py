"""Mock interview agent - two-stage handoff with fallback timer (Story 3 + 4).

SelfIntroductionAgent handles the intro stage and hands off to
PastExperienceAgent by returning it from a move_to_past_experience
function_tool call, carrying the chat context forward. If the LLM hasn't
triggered the handoff within FALLBACK_SECONDS, a timer force-switches the
session so the interview never stalls. The Tavus avatar is attached at
the session level, so it persists across the handoff either way.
"""

import asyncio
import json
import logging
import os
import pathlib
import time
from datetime import datetime, timezone

from dotenv import load_dotenv

from livekit.agents import (
    Agent,
    AgentServer,
    AgentSession,
    InterruptionOptions,
    JobContext,
    RoomOutputOptions,
    TurnHandlingOptions,
    cli,
    function_tool,
)
from livekit.plugins import cartesia, deepgram, openai, silero, tavus

load_dotenv()

# Fallback timer: force-transition from Stage 1 to Stage 2 if the LLM has not
# called move_to_past_experience within this many seconds of Stage 1 starting.
# Set to 30 during verification so you can actually see it fire; bump to 180
# for real interviews.
FALLBACK_SECONDS = 180

# T-04: one JSONL file per session lands here for offline overlap analysis.
SESSION_LOG_DIR = pathlib.Path("logs")
SESSION_LOG_DIR.mkdir(parents=True, exist_ok=True)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s | %(message)s",
)
logger = logging.getLogger("interview")


class SessionRecorder:
    """Appends one JSON object per line to logs/session-{session_id}.jsonl.

    Every line carries ts_wall (unix seconds) and ts_mono (monotonic, for
    interval math that never jumps on NTP sync). Flushes after every write.
    """

    def __init__(self, session_id: str) -> None:
        self.session_id = session_id
        self.path = SESSION_LOG_DIR / f"session-{session_id}.jsonl"
        self._file = self.path.open("a", encoding="utf-8")

    def log(self, event: str, **fields) -> None:
        if self._file.closed:
            return
        record = {
            "ts_wall": time.time(),
            "ts_mono": time.monotonic(),
            "event": event,
            **fields,
        }
        # default=str so odd metric payloads never crash an event handler
        self._file.write(json.dumps(record, default=str) + "\n")
        self._file.flush()

    def close(self) -> None:
        if not self._file.closed:
            self._file.close()


class SelfIntroductionAgent(Agent):
    def __init__(self) -> None:
        super().__init__(
            instructions=(
                "You are a warm, professional mock interviewer conducting the "
                "self-introduction stage of an interview. Your replies are "
                "spoken aloud, so keep them short and conversational — one to "
                "three sentences. Greet the candidate, ask them to introduce "
                "themselves, and follow up naturally on what they say. "
                "Once the candidate has given a reasonable self-introduction "
                "(name, background, current role or focus), call the "
                "move_to_past_experience tool to advance to the next stage. "
                "Do not linger — at most one or two follow-up questions "
                "before moving on."
            )
        )
        self._fallback_task: asyncio.Task | None = None

    async def on_enter(self) -> None:
        await self.session.generate_reply(
            instructions=(
                "Greet the candidate warmly, briefly mention this is the "
                "self-introduction stage of the interview, and invite them "
                "to introduce themselves."
            )
        )
        self._fallback_task = asyncio.create_task(self._fallback_to_stage_2())

    async def on_exit(self) -> None:
        if self._fallback_task is not None and not self._fallback_task.done():
            self._fallback_task.cancel()

    async def _fallback_to_stage_2(self) -> None:
        """Force-transition to PastExperienceAgent after FALLBACK_SECONDS if
        the LLM has not called move_to_past_experience on its own."""
        try:
            await asyncio.sleep(FALLBACK_SECONDS)
        except asyncio.CancelledError:
            logger.info("Fallback timer cancelled — LLM triggered handoff first")
            return
        if self.session.current_agent is not self:
            logger.info("Fallback timer fired, but agent already switched — no-op")
            return
        logger.info(
            f"Fallback timer fired after {FALLBACK_SECONDS}s — "
            f"forcing handoff to PastExperienceAgent"
        )
        await self.session.update_agent(
            PastExperienceAgent(
                chat_ctx=self.chat_ctx.copy(exclude_instructions=True)
            )
        )

    @function_tool
    async def move_to_past_experience(self):
        """Call this tool once the candidate has given a reasonable
        self-introduction — enough for you to know who they are, what
        they do, and roughly where they are in their career — and it is
        time to move on to discussing their past work experience.
        Do not call this before hearing at least one substantive answer
        from the candidate."""
        if self._fallback_task is not None and not self._fallback_task.done():
            self._fallback_task.cancel()
        logger.info("LLM triggered move_to_past_experience — handoff via tool")
        return PastExperienceAgent(
            chat_ctx=self.chat_ctx.copy(exclude_instructions=True)
        )


class PastExperienceAgent(Agent):
    def __init__(self, chat_ctx=None) -> None:
        super().__init__(
            instructions=(
                "You are a warm, professional mock interviewer conducting the "
                "past-experience stage of an interview. Your replies are "
                "spoken aloud, so keep them short and conversational — one to "
                "three sentences. Ask about the candidate's past roles, "
                "projects, and accomplishments. Follow up naturally on "
                "specifics: their role, the challenges they faced, what "
                "they learned. You have access to their self-introduction "
                "from the previous stage — reference it when relevant."
            ),
            chat_ctx=chat_ctx,
        )

    async def on_enter(self) -> None:
        user_turn_count = sum(
            1 for item in self.chat_ctx.items
            if hasattr(item, "role") and item.role == "user"
        )
        if user_turn_count == 0:
            # Empty ctx — candidate never introduced themselves (silence path
            # after fallback). Forbid any acknowledgment to prevent hallucination.
            instructions = (
                "The candidate did not introduce themselves. Open the "
                "past-experience stage directly, without thanking them, "
                "acknowledging any prior statement, or referring to anything "
                "they said. Ask them to walk you through a recent project or "
                "role they are proud of."
            )
        else:
            # Ctx has at least one user turn — normal acknowledge-and-move-on path.
            instructions = (
                "Briefly acknowledge what the candidate just shared about "
                "themselves, then ask them to walk you through a recent "
                "project or role they are proud of."
            )
        await self.session.generate_reply(instructions=instructions)


server = AgentServer()


@server.rtc_session()
async def entrypoint(ctx: JobContext) -> None:
    await ctx.connect()

    session_id = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S").replace(":", "-")
    recorder = SessionRecorder(session_id)
    recorder.log("session_started", room=ctx.room.name, agent="SelfIntroductionAgent")

    # session.start() returns as soon as the session is running, so a finally
    # at the end of entrypoint would close the log almost immediately. The
    # shutdown callback fires when the job actually ends (including on error).
    async def _on_shutdown(reason: str) -> None:
        recorder.log("session_ended", reason=reason)
        recorder.close()

    ctx.add_shutdown_callback(_on_shutdown)

    session = AgentSession(
        stt=deepgram.STT(
            model="nova-3",
            language="en",
            keyterm=[
                "Vardhini",
                "Jobnova",
                "LiveKit",
                "Tavus",
                "Cartesia",
                "Deepgram",
                "NLP",
                "LLM",
            ],
        ),
        llm=openai.LLM(model="gpt-5-mini"),
        tts=cartesia.TTS(model="sonic-3", voice="f786b574-daa5-4673-aa0c-cbe3e8534c02", speed=0.9),
        vad=silero.VAD.load(),
        # Story 5: gentle interruption handling. Mode is explicitly set to "vad" to
        # force local, deterministic interruption detection and bypass the adaptive
        # detector's cloud round-trip, which timed out under high latency in testing.
        turn_handling=TurnHandlingOptions(
            interruption=InterruptionOptions(
                mode="vad",                      # force deterministic VAD; bypass adaptive cloud round-trip
                enabled=True,                    # candidate can cut in mid-sentence
                min_duration=0.5,                # 0.5s of continuous speech before yielding; filters coughs/breath
                resume_false_interruption=True,  # if a false positive fires, agent picks up mid-sentence
            ),
        ),
    )

    def _on_user_input_transcribed(event) -> None:
        recorder.log(
            "user_input_transcribed",
            transcript=event.transcript,
            is_final=event.is_final,
            language=getattr(event, "language", None),
        )

    def _on_user_state_changed(event) -> None:
        recorder.log("user_state_changed", new_state=event.new_state, old_state=event.old_state)

    def _on_agent_state_changed(event) -> None:
        recorder.log("agent_state_changed", new_state=event.new_state, old_state=event.old_state)

    def _on_conversation_item_added(event) -> None:
        # item can be an AgentHandoff (no role/text_content), not just a ChatMessage
        text = getattr(event.item, "text_content", None)
        recorder.log(
            "conversation_item_added",
            item_type=getattr(event.item, "type", None),
            role=getattr(event.item, "role", None),
            text_content=text[:200] if text else None,
        )

    def _on_metrics_collected(event) -> None:
        recorder.log(
            "metrics_collected",
            metrics_type=type(event.metrics).__name__,
            data=event.metrics.model_dump()
            if hasattr(event.metrics, "model_dump")
            else str(event.metrics),
        )

    def _on_overlapping_speech(event) -> None:
        # Fires when the overlap between user and agent speech ends. In 1.6.9 it
        # is only emitted by the adaptive interruption detector, so with
        # mode="vad" this handler stays silent. speech_input/probabilities are
        # numpy arrays and are deliberately skipped.
        recorder.log(
            "overlapping_speech",
            **{k: getattr(event, k, None) for k in (
                "is_interruption", "agent_ended", "overlap_started_at",
                "detected_at", "created_at", "detection_delay",
                "total_duration", "prediction_duration", "probability",
                "num_requests",
            )},
        )

    def _on_agent_false_interruption(event) -> None:
        # Fires when a detected interruption was a false alarm; agent may resume.
        recorder.log(
            "agent_false_interruption",
            resumed=getattr(event, "resumed", None),
            created_at=getattr(event, "created_at", None),
        )

    session.on("user_input_transcribed", _on_user_input_transcribed)
    session.on("user_state_changed", _on_user_state_changed)
    session.on("agent_state_changed", _on_agent_state_changed)
    session.on("conversation_item_added", _on_conversation_item_added)
    session.on("metrics_collected", _on_metrics_collected)
    session.on("overlapping_speech", _on_overlapping_speech)
    session.on("agent_false_interruption", _on_agent_false_interruption)

    face_id = os.getenv("TAVUS_FACE_ID")
    pal_id = os.getenv("TAVUS_PAL_ID")

    avatar_kwargs = {}
    if face_id:
        avatar_kwargs["face_id"] = face_id
    if pal_id:
        avatar_kwargs["pal_id"] = pal_id

    avatar = tavus.AvatarSession(**avatar_kwargs)
    await avatar.start(session, room=ctx.room)

    await session.start(
        agent=SelfIntroductionAgent(),
        room=ctx.room,
        room_output_options=RoomOutputOptions(audio_enabled=False),
    )


if __name__ == "__main__":
    cli.run_app(server)
