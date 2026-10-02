# mock-interview-agent

Real-time AI mock interviewer built on LiveKit Agents, with a two-stage voice interview and a lip-synced avatar.

## Demo

▶ Demo video: DEMO_VIDEO_URL

## What it does

The candidate joins a LiveKit room and talks to the interviewer over live audio. Stage 1 is a self-introduction round: the agent greets the candidate, asks them to introduce themselves, and asks at most one or two follow-up questions. Once the candidate has given a usable introduction — name, background, current role or focus — the LLM calls the `move_to_past_experience` tool, which returns the Stage 2 agent and carries the conversation history forward. If that tool call never comes, an `asyncio` fallback timer force-switches the session after 180 seconds, so the interview advances to the past-experience round either way.

## Architecture

Voice pipeline for a single turn:

```mermaid
flowchart LR
    C[Candidate audio] --> V[Silero VAD]
    V --> S[Deepgram STT<br/>nova-3]
    S --> L[OpenAI LLM<br/>gpt-5-mini]
    L --> T[Cartesia TTS<br/>sonic-3]
    T --> A[Tavus avatar<br/>AvatarSession]
    A --> C2[Candidate<br/>audio + video]
```

The agent's own audio track is disabled at the room level (`RoomOutputOptions(audio_enabled=False)`) because the Tavus avatar session publishes the synchronized audio and video itself.

Stage handoff:

```mermaid
flowchart LR
    S1[SelfIntroductionAgent] -->|move_to_past_experience tool call| S2[PastExperienceAgent]
    S1 -->|fallback timer: 180s| S2
```

- `SelfIntroductionAgent` starts the fallback timer in `on_enter`, right after its greeting.
- Whichever path fires first wins: the tool call cancels the timer, and the timer checks `session.current_agent` before acting.
- Both paths pass `chat_ctx.copy(exclude_instructions=True)`, so Stage 2 inherits the transcript but not Stage 1's instructions.
- The Tavus avatar is attached to the `AgentSession`, not to an individual agent, so it survives the handoff.

## Tech stack

| Component | Provider | Why |
|---|---|---|
| Transport | LiveKit Agents 1.6.9 (`AgentServer`, `AgentSession`) | WebRTC room transport with a built-in agent/session model and worker CLI. |
| STT | Deepgram `nova-3` (English, keyterm boosting) | Streaming transcription; `keyterm` biases recognition toward project-specific proper nouns. |
| LLM | OpenAI `gpt-5-mini` | Drives the interview turns and emits the `move_to_past_experience` tool call that performs the handoff. |
| TTS | Cartesia `sonic-3`, `speed=0.9` | Streaming speech synthesis; the reduced speed makes interview questions easier to follow. |
| VAD | Silero (`silero.VAD.load()`) | Local speech detection, used both for turn-taking and as the interruption trigger. |
| Avatar | Tavus `AvatarSession` | Publishes a lip-synced video avatar bound to the session, so it persists across the stage handoff. |

## Engineering decisions

**Hybrid stage transition.** Relying only on the LLM to call `move_to_past_experience` means a quiet or rambling candidate can leave the interview stuck in Stage 1 forever, since nothing else advances it. Relying only on a timer throws away the model's judgment about when the introduction is actually finished. The agent does both: the LLM calls the tool when it hears a complete introduction, and `_fallback_to_stage_2` force-switches via `session.update_agent` after `FALLBACK_SECONDS` (180). The tool call cancels the timer, and the timer re-checks `self.session.current_agent is not self` before switching, so a late timer is a logged no-op rather than a double transition.

**Hallucination guard at handoff.** Stage 2's natural opening is to thank the candidate for their introduction — but on the fallback path, there may not have been one. Acknowledging a self-introduction that never happened is a visible fabrication. `PastExperienceAgent.on_enter` counts user turns in the inherited `chat_ctx` and branches on the result: with zero user turns it uses instructions that explicitly forbid thanking the candidate or referring to anything they said, and opens the past-experience round cold. With at least one user turn it takes the normal acknowledge-and-move-on path.

**Task-leak fix.** The fallback timer is a bare `asyncio.Task` holding a reference to the agent, so an orphaned task keeps sleeping — and a live reference — after the agent is gone. `SelfIntroductionAgent.on_exit` cancels the task if it exists and hasn't completed, which covers every exit path including the tool-call handoff and session teardown. `_fallback_to_stage_2` catches `asyncio.CancelledError` around its sleep and returns cleanly instead of surfacing as a task exception.

**Keyterm boosting for proper nouns.** General-purpose STT reliably mangles names and product nouns, and in this interview those words carry the content: a garbled project name propagates straight into the LLM's follow-up question. The Deepgram STT is configured with a `keyterm` list — `Vardhini`, `Jobnova`, `LiveKit`, `Tavus`, `Cartesia`, `Deepgram`, `NLP`, `LLM` — to bias recognition toward the vocabulary this conversation actually uses.

**VAD interruption mode over adaptive.** `InterruptionOptions` is pinned to `mode="vad"` rather than left unset to auto-select adaptive mode. During testing, adaptive interruption depended on a live LiveKit Cloud round-trip: once transport latency rose above roughly 2 seconds, that call timed out with 408 errors and interruptions went undetected entirely. Forcing `mode="vad"` moves the decision on-box, so interruption handling is local and deterministic regardless of transport conditions. The surrounding settings soften the behavior: `enabled=True` lets the candidate cut in mid-sentence, and `min_duration=0.5` requires half a second of continuous speech so coughs and breaths don't stop the agent. `resume_false_interruption=True` is set but has no effect in this setup: the Tavus avatar output at the end of the audio chain doesn't support pausing, so the session logs a warning and ignores the setting, and a false-positive interruption stops the agent rather than resuming it (confirmed by source inspection of `livekit-agents` 1.6.9).

## Setup

Python 3.10+ (tested on 3.12.3).

```bash
git clone https://github.com/Vardhini-sirla/mock-interview-agent.git
cd mock-interview-agent
```

Create and activate a virtual environment.

Windows (PowerShell):

```powershell
python -m venv venv
.\venv\Scripts\Activate.ps1
```

macOS / Linux:

```bash
python3 -m venv venv
source venv/bin/activate
```

Install dependencies:

```bash
pip install -r requirements.txt
```

Copy the example environment file and fill in your own keys:

```bash
cp .env.example .env
```

`LIVEKIT_URL`, `LIVEKIT_API_KEY`, `LIVEKIT_API_SECRET`, `TAVUS_API_KEY`, `OPENAI_API_KEY`, `DEEPGRAM_API_KEY`, and `CARTESIA_API_KEY` are required. `TAVUS_FACE_ID` and `TAVUS_PAL_ID` are optional — leave them blank to use the default stock avatar, or set either one to pick a specific face or PAL without changing code.

To check your environment before starting the agent:

```bash
python test_setup.py
```

It confirms that `LIVEKIT_URL`, `LIVEKIT_API_KEY`, `LIVEKIT_API_SECRET`, `TAVUS_API_KEY`, and `OPENAI_API_KEY` are present, then generates a LiveKit access token to verify the credentials are valid.

Run the agent:

```bash
python agent.py dev
```

Then connect to the room from https://agents-playground.livekit.io.

## Project status

Built as a take-home challenge. Pinned to LiveKit Agents 1.6.9. Being extended into a model-comparison platform as an MS capstone: https://github.com/Vardhini-sirla/ai-mock-interview-platform
