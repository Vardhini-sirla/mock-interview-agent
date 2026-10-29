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

Chrome DevTools throttling only reaches the client path, and within it only
the tab's HTTP/WebSocket traffic. Chrome does not apply it to WebRTC media,
and it cannot touch the worker's calls at all, because `LLMMetrics.ttft`,
`TTSMetrics.ttfb` and `EOUMetrics.transcription_delay` are measured on calls
the worker makes.

The runbook therefore uses `clumsy` as the primary method, because it
throttles the agent path, where the LLM/TTS/STT/avatar calls actually happen.
`clumsy` works at the network layer of the whole machine. With the browser
and the worker on the same machine, a `clumsy` run degrades both paths at
once. DevTools is kept as a documented secondary condition only; see the
Appendix for its separate matrix.

## Test Matrix

Primary matrix: 3 `clumsy` conditions x 2 runs each = 6 sessions.

| Condition | clumsy setting (both directions)                       | Purpose  | Runs | File slugs                         |
|-----------|--------------------------------------------------------|----------|------|------------------------------------|
| Baseline  | clumsy not running                                     | Control  | 2    | `t05-baseline-run1`, `-run2`       |
| Moderate  | Lag 300 ms, Drop 5%, Bandwidth 125 KB/s (~1 Mbps)      | Moderate | 2    | `t05-moderate-run1`, `-run2`       |
| Severe    | Lag 1500 ms, Drop 10%, Bandwidth 37 KB/s (~300 Kbps)   | Severe   | 2    | `t05-severe-run1`, `-run2`         |

These settings are approximate. `clumsy` applies each function per packet,
in each direction that is ticked. With Inbound and Outbound both ticked, a
request/response round trip gets the lag twice: about +600 ms RTT for
Moderate and about +3000 ms RTT for Severe. Packet loss also compounds
across the two directions. Record the exact settings you used. The filter
string and the per-function checkboxes are in Setup step 4.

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
4. Open `clumsy` as administrator (version 0.3 or later, which includes the
   Bandwidth function). Enter this filter:
   ```
   (outbound or inbound) and (udp or tcp)
   ```
   This catches WebRTC (UDP) and HTTP/WebSocket (TCP) traffic in both
   directions. A filter of only `outbound` would leave downloads unshaped,
   and every condition in the matrix is bidirectional. Enable the **Lag**,
   **Drop** and **Bandwidth** checkboxes, tick both **Inbound** and
   **Outbound** on each, and enter the values for the current condition
   from the Test Matrix. The Bandwidth limit field is in KB/s; check the
   unit label in your build. Click **Start**. For Baseline, leave `clumsy`
   stopped.
5. Caution: `clumsy` affects ALL traffic on the machine, not just this test.
   Close other apps that use bandwidth (cloud sync, updates, streaming,
   other browser tabs). Click **Stop** in `clumsy` between runs, and when
   you are done. Leaving it running will also slow the next run's worker
   startup and your own work.
6. Have a stopwatch or screen recorder ready for subjective notes, such as
   stutter, frozen avatar, or talking over each other.
7. Optional: DevTools throttling for client-path-only comparison. Only for
   the Appendix runs, with `clumsy` stopped. Open Chrome DevTools (F12) on
   the playground tab, go to the **Network** tab and choose the preset for
   the run. Keep DevTools open for the whole run: in Chrome, throttling only
   applies while DevTools is open.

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
   Rename-Item $latest.FullName "t05-severe-run2.jsonl"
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
.\venv\Scripts\python.exe scripts\analyze_session.py logs\t05-moderate-run1.jsonl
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
  the section entirely. If `LLMMetrics` is missing on Severe, that is a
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
be noted in the report. `clumsy` degrades the agent path, so the cloud-hop
latencies should respond directly to the condition.

- **Baseline:** TTFT around 400-800 ms, TTFB around 200-400 ms (typical
  cloud voice pipeline numbers).
- **Moderate:** TTFT and TTFB should rise sharply, by at least the added
  round trip (about +600 ms each) plus retransmission delays from the 5%
  loss. Expect TTFT around 1.2-2 s and TTFB around 0.8-1.5 s. The
  conversation should still be usable, with noticeably longer pauses.
- **Severe:** TTFT and TTFB of several seconds (about +3 s of added round
  trip before any loss effects). The 37 KB/s cap is close to what the
  worker's own audio uploads (Deepgram stream, avatar audio) need on their
  own, so expect `transcription_delay` to grow during the session, the
  avatar to stutter or freeze, and possibly a fallback handoff instead of
  the tool-triggered one.
- **DevTools-only runs (Appendix):** expected to stay close to baseline for
  LLM/TTS/EOU latencies. That confirms the client-path vs agent-path
  distinction this runbook is built on.

## Caveats to Record in the Report

- Throttling method: the primary matrix shapes the whole machine with
  `clumsy`, so both the client and agent paths are degraded together. The
  DevTools comparison runs shape only the browser tab's HTTP/WebSocket
  traffic, by design. Name the method next to every result.
- `clumsy` affects the whole machine; results are only comparable against
  runs captured on the same machine during the same session.
- `clumsy` settings are per packet and per direction, so the effective RTT
  and loss differ from the nominal values (see Test Matrix). Report the
  settings used, not just the condition name.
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

### Primary matrix (clumsy)

| Run                 | Throttle method | Handoff (tool / fallback) | LLM ttft | TTS ttfb | Avatar playback_latency | EOU end_of_utterance_delay | EOU transcription_delay | Notes |
|---------------------|-----------------|---------------------------|----------|----------|-------------------------|----------------------------|-------------------------|-------|
| t05-baseline-run1   |                 |                           |          |          |                         |                            |                         |       |
| t05-baseline-run2   |                 |                           |          |          |                         |                            |                         |       |
| t05-moderate-run1   |                 |                           |          |          |                         |                            |                         |       |
| t05-moderate-run2   |                 |                           |          |          |                         |                            |                         |       |
| t05-severe-run1     |                 |                           |          |          |                         |                            |                         |       |
| t05-severe-run2     |                 |                           |          |          |                         |                            |                         |       |

### DevTools comparison (Appendix)

| Run                        | Throttle method | Handoff (tool / fallback) | LLM ttft | TTS ttfb | Avatar playback_latency | EOU end_of_utterance_delay | EOU transcription_delay | Notes |
|----------------------------|-----------------|---------------------------|----------|----------|-------------------------|----------------------------|-------------------------|-------|
| t05-devtools-baseline-run1 |                 |                           |          |          |                         |                            |                         |       |
| t05-devtools-fast3g-run1   |                 |                           |          |          |                         |                            |                         |       |
| t05-devtools-slow3g-run1   |                 |                           |          |          |                         |                            |                         |       |

## Appendix: DevTools-only comparison matrix

This matrix is a sanity check, not a primary result. DevTools throttling
only shapes the playground tab's HTTP/WebSocket traffic, so it should show
much smaller effects than `clumsy` on LLM/TTS/EOU latency. If it does, that
confirms the methodology: the latencies that matter are on the agent path.
If DevTools runs move those numbers as much as `clumsy` does, stop and
investigate before trusting either matrix.

Run these with `clumsy` stopped, using Setup step 7 and the same Procedure.
3 extra sessions, 1 run each, kept separate from the primary matrix.

| Condition | DevTools preset                                        | Runs | File slug                    |
|-----------|--------------------------------------------------------|------|------------------------------|
| Baseline  | No throttling                                          | 1    | `t05-devtools-baseline-run1` |
| Fast 3G   | ~1.6 Mbps down, ~0.75 Mbps up, 150 ms RTT              | 1    | `t05-devtools-fast3g-run1`   |
| Slow 3G   | ~400 Kbps down, ~400 Kbps up, 2000 ms RTT              | 1    | `t05-devtools-slow3g-run1`   |

The DevTools baseline is a fresh no-throttle run taken in the same sitting
as the two throttled runs, so they can be compared directly.
