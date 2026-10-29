# T-05 - Network / Latency Spike Runbook

## Objective

This scenario checks how the two-stage mock interview agent behaves when the
network is degraded. For the capstone's model-comparison thesis, per-stage
latency (STT, LLM, TTS, avatar playback) is the cost side of every model
choice. A model that looks fast on a clean connection but falls apart under
a spike is a worse choice for real candidates on home or mobile networks.

A run **passes** if:

- the agent degrades gracefully (responses are slower but still arrive),
- nothing crashes (worker and session both stay up until we disconnect),
- the conversation stays in sync (no permanent desync, meaning the agent
  answers the turn the candidate actually just finished, not an earlier
  one, and audio, avatar video and transcript stay aligned).

## What Is Actually Being Throttled

There are two network paths in this system, and they matter for reading the
results:

1. **Client path:** the browser tab (Agents Playground) <-> LiveKit SFU.
   It carries the candidate's microphone audio up, and the avatar
   audio/video down.
2. **Agent path:** the local Python worker (`agent.py`) <-> LiveKit SFU, and
   the worker <-> OpenAI (LLM), Cartesia (TTS), Deepgram (STT) and Tavus
   (avatar).

Chrome DevTools throttling only affects the client path, and within it only
the tab's HTTP/WebSocket traffic. Two things follow from that:

- It does **not** touch the agent path. `LLMMetrics.ttft`, `TTSMetrics.ttfb`
  and `EOUMetrics.transcription_delay` are measured inside the worker, on
  calls the worker makes. Browser throttling cannot slow those calls down.
- Chrome does not apply DevTools throttling to WebRTC media. The mic and
  avatar streams may not be degraded at all.

The matrix below uses the DevTools presets as specified. Interpret the
results with the limits above. If the goal is to see the cloud hops degrade,
also throttle the agent path. The usual tool on Windows is `clumsy` (free,
WinDivert-based, needs admin), which adds lag and bandwidth limits to
system-wide traffic. Whichever method is used, record it in the report for
every run.

## Test Matrix

3 network conditions x 2 runs each = 6 sessions.

| Condition | Throttle setting                                   | Purpose  | Runs | File slugs                         |
|-----------|----------------------------------------------------|----------|------|------------------------------------|
| Baseline  | No throttling                                      | Control  | 2    | `t05-baseline-run1`, `-run2`       |
| Fast 3G   | DevTools preset: ~1.6 Mbps down, ~0.75 Mbps up, 150 ms RTT | Moderate | 2    | `t05-fast3g-run1`, `-run2`         |
| Slow 3G   | DevTools preset: ~400 Kbps down, ~400 Kbps up, 2000 ms RTT | Severe   | 2    | `t05-slow3g-run1`, `-run2`         |

**Offline** is out of scope but can be observed informally. LiveKit drops
the room entirely, so it is a failure rather than a graded test. If you try
it, record what happened in one line in the report and do not analyze it.

## Setup

1. Confirm the agent branch is `sprint3/t04-overlap-instrumentation` and the
   working tree is clean:
   ```powershell
   git branch --show-current
   git status --short
   ```
2. Archive any earlier sessions so the T-05 batch starts clean:
   ```powershell
   New-Item -ItemType Directory -Force logs\_archive | Out-Null
   Move-Item logs\*.jsonl logs\_archive\ -ErrorAction SilentlyContinue
   ```
3. Open the LiveKit Agents Playground (https://agents-playground.livekit.io)
   in Chrome, but do not connect yet.
4. Open Chrome DevTools (F12) on that tab, go to the **Network** tab and set
   throttling to the condition for this run. Keep DevTools open for the
   whole run: in Chrome, throttling only applies while DevTools is open.
5. Have a stopwatch or screen recorder ready for subjective notes, such as
   stutter, frozen avatar, or talking over each other.

## Procedure (one run)

1. In PowerShell at the project root, start the worker:
   ```powershell
   .\venv\Scripts\python.exe agent.py dev
   ```
2. Wait for the `registered worker` line in the console.
3. Click **Connect** in the playground.
4. Follow this scripted interview flow exactly, so every run is comparable:
   - When the agent greets you, say: "Hi, I'm Shia, a Master's student at
     Clark."
   - When it asks a follow-up, give a one-sentence answer.
   - When it moves to past experience, say: "I worked on an AI resume
     classifier project this past summer."
   - When it asks for detail, give one more sentence.
   - Then disconnect from the playground.
5. In PowerShell, press Ctrl+C to stop the worker. The `session_ended` line
   is written when the job shuts down, so stop the worker before renaming.
6. Rename the new JSONL so the file name records the condition and run
   number:
   ```powershell
   $latest = Get-ChildItem logs\session-*.jsonl | Sort-Object LastWriteTime | Select-Object -Last 1
   Rename-Item $latest.FullName "t05-slow3g-run2.jsonl"
   ```
   Replace the slug and run number for each run (see the Test Matrix).
7. Note in your run log which way the stage handoff happened. The console
   shows either `LLM triggered move_to_past_experience` or
   `Fallback timer fired after 180s`. A fallback handoff under throttling is
   itself a finding.
8. Set throttling for the next condition and start again from step 1.

## Analysis

Run the analyzer on each file:

```powershell
.\venv\Scripts\python.exe scripts\analyze_session.py logs\t05-fast3g-run1.jsonl
```

Add `--json` to also get the full summary as JSON on stderr.

What to look at in the **Pipeline Latencies** section:

- `LLMMetrics.ttft`: time to first token from OpenAI. This is the longest
  cloud hop and the usual place for spikes. It only rises if the agent
  path is throttled.
- `TTSMetrics.ttfb`: time to first audio byte from Cartesia. Same
  agent-path caveat.
- `AvatarMetrics.playback_latency`: delay between the worker sending audio
  to Tavus and playback starting. This is the delay the candidate actually
  feels.
- `EOUMetrics.end_of_utterance_delay` and `EOUMetrics.transcription_delay`:
  end-of-turn decision time and Deepgram transcript delay. Deepgram
  streams, so `STTMetrics.duration` is 0 and is filtered out; use
  `transcription_delay` as the STT latency number.
- Sample counts: each stage header shows how many metric events it saw,
  and each field shows its own `n=`. A stage with no events is left out of
  the section entirely. If `LLMMetrics` is missing on Slow 3G, that is a
  finding in itself: the session probably stalled before a complete turn.

Also check the **Overlaps** and **False Interruptions** sections. Extra
lag can make the agent start talking late, over the candidate, which shows
up as overlaps `started by agent`.

## Comparing Runs

No extra script is needed for six files. Run the analyzer on each one,
paste each Pipeline Latencies section into one text file under a heading
naming the file, and compare median and p95 across conditions by eye.
Compare the two runs of each condition first: if they disagree a lot, the
noise is too high to draw conclusions across conditions. If this gets
tedious over more sessions, a follow-up script can batch it later.

## Expected Findings

These are our expectations before running, written down so surprises can
be noted in the report. They assume the agent path is degraded along with
the condition. With DevTools-only throttling, expect the LLM and TTS numbers
to stay close to baseline.

- **Baseline:** TTFT around 400-800 ms, TTFB around 200-400 ms (typical
  cloud voice pipeline numbers).
- **Fast 3G:** TTFT around 1-2 s, TTFB around 600-1200 ms; the conversation
  is still usable.
- **Slow 3G:** TTFT above 3 s, likely noticeable stuttering, possibly
  dropped frames on the avatar video track.

## Caveats to Record in the Report

- DevTools throttling applies to one tab, not the whole system, and does
  not shape WebRTC media. It never affects the worker's calls to
  OpenAI, Cartesia, Deepgram or Tavus. Name the throttling method used for
  each run and treat DevTools-only results as client-path results.
- Results depend on which LiveKit SFU and OpenAI region served the
  session. Two runs per condition filter out one-off network noise, but not
  a consistent bias from routing or region.
- What the candidate hears is set by the Tavus avatar playback path, not
  the raw LLM/TTS turn. Cite `AvatarMetrics.playback_latency` for perceived
  delay.
- The T-04 barge-in latency in the same report is measured when the agent
  stops sending audio, before Tavus playback. It is a lower bound on what
  the candidate hears.
- Times are measured on the worker's clock (`ts_mono`). They are comparable
  within one session, not across machines.

## Known-good Baseline Numbers (filled in after test session)

All values in ms, median / p95.

| Run                 | Throttle method | Handoff (tool / fallback) | LLM ttft | TTS ttfb | Avatar playback_latency | EOU end_of_utterance_delay | EOU transcription_delay | Notes |
|---------------------|-----------------|---------------------------|----------|----------|-------------------------|----------------------------|-------------------------|-------|
| t05-baseline-run1   |                 |                           |          |          |                         |                            |                         |       |
| t05-baseline-run2   |                 |                           |          |          |                         |                            |                         |       |
| t05-fast3g-run1     |                 |                           |          |          |                         |                            |                         |       |
| t05-fast3g-run2     |                 |                           |          |          |                         |                            |                         |       |
| t05-slow3g-run1     |                 |                           |          |          |                         |                            |                         |       |
| t05-slow3g-run2     |                 |                           |          |          |                         |                            |                         |       |
