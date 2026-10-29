# T-06 - Short vs Long Answer Runbook

## Objective

This scenario tests how the pipeline handles the two extremes of answer
length: candidates who answer in one to three words, and candidates who
give one long, uninterrupted story. For the capstone it exercises three
things that differ between model choices: end-of-turn detection (does the
system know when the candidate has actually finished?), LLM follow-up
quality (does it probe a thin answer and engage with a rich one?), and
context handling (does the full monologue reach the LLM intact?).

A run **passes** if:

- **Short:** the agent either probes for more detail or moves on
  gracefully. It does not stall, loop on the same question, or invent
  details the candidate never said. A fallback handoff is allowed but is
  recorded.
- **Long:** all of the monologue's content reaches the LLM (the pieces add
  up to roughly the script length), and the agent's next reply engages with
  what was said instead of a generic "tell me more". The monologue may be
  split into several user turns (see Expected Findings); a pass requires
  that the split does not derail the conversation.
- **All runs:** nothing crashes, and the session stays in sync.

## Test Matrix

3 cases x 2 runs each = 6 sessions.

| Condition  | What the candidate does                         | Runs | File slugs                     |
|------------|-------------------------------------------------|------|--------------------------------|
| Baseline   | Natural, medium-length answers (control)        | 2    | `t06-baseline-run1`, `-run2`   |
| Short      | Deliberately 1-3 word answers only              | 2    | `t06-short-run1`, `-run2`      |
| Long       | One ~60-75 second scripted monologue (122 words) | 2    | `t06-long-run1`, `-run2`       |

## Setup

Standard setup with no network throttling. Same as the T-05 setup except:

- Skip the `clumsy` and DevTools throttling steps entirely.
- Confirm nothing else on the machine is adding latency: `clumsy` is
  stopped (or closed), and no large downloads, sync or streaming are
  running.

Steps:

1. Confirm the branch and a clean working tree:
   ```powershell
   git branch --show-current
   git status --short
   ```
2. Archive earlier sessions:
   ```powershell
   New-Item -ItemType Directory -Force logs\_archive | Out-Null
   Move-Item logs\*.jsonl logs\_archive\ -ErrorAction SilentlyContinue
   ```
3. Have the LiveKit Agents Playground (https://agents-playground.livekit.io)
   open in Chrome, not yet connected.
4. Have a stopwatch for the long-answer runs, and time the monologue from
   its first word to its last.
5. Have the monologue script (below) open on a second screen or printed.

Every run uses the same start / stop / rename mechanics as T-05 Procedure
steps 1-3 and 5-7: start the worker with
`.\venv\Scripts\python.exe agent.py dev`, wait for `registered worker`,
connect, run the case's script, disconnect, Ctrl+C the worker, rename the
newest `logs\session-*.jsonl` to the run's slug, and note whether the
handoff came from the tool or the fallback timer.

## Procedure - Baseline runs

Standard scripted interview, same as T-05 Procedure step 4:

- When the agent greets you: "Hi, I'm Shia, a Master's student at Clark."
- When it asks a follow-up: give a one-sentence answer.
- When it moves to past experience: "I worked on an AI resume classifier
  project this past summer."
- When it asks for detail: give one more sentence.
- Disconnect.

Rename to `t06-baseline-run1.jsonl` and `t06-baseline-run2.jsonl`.

## Procedure - Short-answer runs

Follow this scripted flow exactly. Every answer must be 1-3 words:

- Agent greets: "Shia."
- Agent asks a follow-up (any): "Yes." or "I did." or "At Clark."
- Agent asks a follow-up again: any 1-3 word answer.
- Agent moves to past experience: "Yes."
- Agent asks for detail: "A classifier."
- Disconnect.

Rename to `t06-short-run1.jsonl` and `t06-short-run2.jsonl`.

What to watch during the run:

- Does the agent probe for more detail, or just move on?
- Does the fallback timer fire (the console shows
  `Fallback timer fired after 180s`)?
- Does a one-word answer get ignored entirely (the agent keeps waiting or
  repeats itself)? Very short utterances are the easiest for VAD and STT
  to miss.

## Procedure - Long-answer runs

The candidate reads this script aloud when the agent asks about a project.
It is 122 words. At a natural pace (130-170 words per minute) that is about
45-55 seconds of speech, or roughly 60-75 seconds with the pauses below.

### Monologue script (read verbatim when the agent asks about a project)

> "So the project I'm most proud of is my undergraduate thesis on sign
> language recognition using LSTM networks. I built a system that could
> recognize twenty-six static alphabet signs and ten dynamic word signs
> from video input in real time. The hardest part was collecting a clean
> dataset - I had to record over three thousand short clips myself under
> different lighting conditions and backgrounds. Then I had to train
> separate LSTM models for the static and dynamic signs, because the
> temporal structure is completely different. The final system reached
> around ninety-two percent accuracy on held-out test clips, and I was
> able to demonstrate it live at my graduation showcase. I learned a lot
> about data pipelines and model generalization from that project."

The opening and closing turns stay short.

Steps:

1. Agent greets. Candidate: "Hi, I'm Shia, a Master's student at Clark."
2. Agent asks a follow-up. Candidate: "I'm focusing on AI/ML and currently
   building voice agents for interviews."
3. Agent moves to past experience. Candidate reads the monologue above
   verbatim, with natural 1-2 second pauses at commas and sentence ends.
   Keep going to the end even if the agent starts talking. Start the
   stopwatch on the first word and stop it on the last.
4. Agent asks a follow-up. Candidate: "The dataset collection was the
   hardest part."
5. Disconnect.

Rename to `t06-long-run1.jsonl` and `t06-long-run2.jsonl`. Record the
monologue duration from the stopwatch in the run log.

What to watch during the run:

- Does the agent start talking during the monologue? Note roughly where
  (after which sentence).
- When the monologue ends, does the agent respond coherently to its
  content, or fall back to a generic "tell me more"?

## Analysis

Run the analyzer on each file:

```powershell
.\venv\Scripts\python.exe scripts\analyze_session.py logs\t06-long-run1.jsonl
```

What to look at per condition:

**Baseline (control):**

- Note the baseline values in `== User Turn Lengths ==` and
  `== Possible Turn Cut-offs ==`, so the Short and Long runs have
  something to compare against.

**Short runs:**

- `== User Turn Lengths ==`:
  - `words per committed turn` median should be about 1-3.
  - Most entries in `distribution (per final)` should fall in the
    `very short (1-3)` bin.
- `== Turns ==`: compare user vs assistant turns. If there are fewer user
  turns than the script has answers (the agent moved on without probing,
  or an answer was never picked up), note it.
- Check the console for the fallback timer line. If it fired, the LLM
  never got enough of a self-introduction to hand off on its own from
  1-3 word replies; that is a quality signal.

**Long runs:**

- `== User Turn Lengths ==`:
  - `words per committed turn` max close to the script length (about
    115-125 words; Deepgram may write numbers as digits, which changes the
    count slightly) means the monologue was committed as one turn.
  - A much lower max (for example 20-40) means LiveKit split the
    monologue into several turns.
- `== Possible Turn Cut-offs ==`:
  - Pattern A hits during the monologue are the direct cut-off signal. The
    `words_prev -> words_curr` numbers show the size of each piece. For
    example, `78 words -> 45 words` means the split came about 60-65% of
    the way through the script.
  - Pattern B matters less here.
- `== Overlaps ==`: a split can also show up here instead of in Pattern A.
  If the agent had already started speaking a reply to the first piece
  when the candidate continued, the result is a user-started overlap that
  the agent yields, followed by a (possibly interrupted) assistant item,
  not a back-to-back user pair. Count these together with Pattern A.
- Raw JSONL: read the `text_content` field of each
  `conversation_item_added` entry with `"role": "user"` (logged up to 200
  characters) to see where in the script each split happened.

## Expected Findings

Written before running so surprises get noted.

- **Baseline:** no cut-offs; turn lengths spread naturally across the bins.
- **Short runs:** median words per turn of 1-3. The agent likely moves on
  without deep probing. The fallback timer may fire if the LLM cannot
  extract enough to hand off on its own.
- **Long runs:** the monologue is likely to be **split**. This agent has no
  turn-detector model, so LiveKit 1.6.9 ends a user turn after
  `endpointing.min_delay` of silence, which defaults to 0.5 s. Natural
  1-2 s pauses at sentence ends are longer than that. Expect several
  pieces (Pattern A hits and/or user-started overlaps) rather than one
  122-word turn. The useful result is whether the pieces add up to about
  the script length (nothing lost) and whether the agent's final reply
  still engages with the whole story. A run where the max words per turn
  is about 120 and Pattern A is 0 would be a surprise worth reporting.

## Caveats to Record in the Report

- The monologue timing depends on reading pace. About 60-75 s with pauses
  is expected for this script; outside that range is unusual but not
  invalid. Record the measured duration for each run.
- Pattern A `gap_s` is commit-to-commit time, not silence duration (see
  the `possible_turn_cutoffs` docstring in `scripts/analyze_session.py`).
- A quick barge-in at the very start of the agent's reply may count as a
  false Pattern A hit; the surrounding turns usually make it clear.
- End of turn is decided by LiveKit, not Deepgram. With no turn-detector
  model, the session uses VAD silence plus `endpointing.min_delay`
  (default 0.5 s, max 3.0 s). Deepgram's `endpointing_ms` (plugin default
  25 ms) only controls how often Deepgram sends a final transcript
  segment. Changing either setting, or adding a turn-detector model, would
  change these results; record the settings if any run is repeated with
  different ones.

## Known-good Baseline Numbers (filled in after test session)

| Run                | Max words/turn | Median words/turn | Pattern A count | Pattern B count | Fallback fired? | Notes |
|--------------------|----------------|-------------------|-----------------|-----------------|-----------------|-------|
| t06-baseline-run1  |                |                   |                 |                 |                 |       |
| t06-baseline-run2  |                |                   |                 |                 |                 |       |
| t06-short-run1     |                |                   |                 |                 |                 |       |
| t06-short-run2     |                |                   |                 |                 |                 |       |
| t06-long-run1      |                |                   |                 |                 |                 |       |
| t06-long-run2      |                |                   |                 |                 |                 |       |
