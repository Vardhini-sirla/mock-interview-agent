#!/usr/bin/env python3
"""Analyze one logs/session-*.jsonl file written by agent.py's SessionRecorder.

Prints T-04 (overlapping speech) metrics: turn counts, reconstructed overlaps,
interrupt-to-silence latency and false-interruption resume rate. Designed to
be extended for T-05 / T-06.

Overlap reconstruction methodology
----------------------------------
The agent runs with InterruptionOptions(mode="vad"). In livekit-agents 1.6.9
the session's `overlapping_speech` event is only emitted by the adaptive
interruption detector, which mode="vad" disables, so that event will not be
in the log. Overlaps are therefore rebuilt from state transitions:

  * `user_state_changed` / `agent_state_changed` drive two booleans,
    user_speaking and agent_speaking (new_state == "speaking" -> True,
    anything else -> False).
  * An overlap starts at the ts_mono of the event that makes both True.
  * It ends at the first event that makes either False. If the agent stopped
    first the resolution is "agent_yielded", if the user stopped first it is
    "user_stopped". An overlap still open at the end of the log is
    "unresolved" and ends at the last event's ts_mono.

Caveats:
  * Agent state flips to non-"speaking" when the framework stops playout, not
    when audio stops at the listener. With the Tavus avatar in the path the
    audible silence comes later; these latencies are a lower bound.
  * user_state "speaking" comes from local Silero VAD onset, so it is itself
    delayed by the VAD's activation window.
  * If any `overlapping_speech` events are present (adaptive mode), they are
    counted and reported separately but not used for reconstruction.
"""

import argparse
import json
import statistics
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path


@dataclass
class OverlapEvent:
    started_mono: float
    ended_mono: float
    resolution: str  # "agent_yielded" | "user_stopped" | "unresolved"
    # "user" when the user cut in on the agent (a barge-in), "agent" when the
    # agent started talking over the user. Only "user" overlaps feed latency.
    started_by: str = "user"
    duration_s: float = field(init=False)

    def __post_init__(self) -> None:
        self.duration_s = self.ended_mono - self.started_mono


def load_jsonl(path: Path) -> list[dict]:
    events: list[dict] = []
    with path.open("r", encoding="utf-8") as f:
        for lineno, line in enumerate(f, start=1):
            line = line.strip()
            if not line:
                continue
            try:
                events.append(json.loads(line))
            except json.JSONDecodeError as e:
                raise ValueError(
                    f"{path}:{lineno}: could not parse JSON ({e.msg} at col {e.colno}): "
                    f"{line[:120]!r}"
                ) from e
    return events


def reconstruct_overlaps(events: list[dict]) -> list[OverlapEvent]:
    overlaps: list[OverlapEvent] = []
    user_speaking = False
    agent_speaking = False
    open_start: float | None = None
    open_started_by = "user"

    for ev in events:
        kind = ev.get("event")
        if kind not in ("user_state_changed", "agent_state_changed"):
            continue
        ts = ev["ts_mono"]
        speaking = ev.get("new_state") == "speaking"

        if kind == "user_state_changed":
            user_speaking = speaking
        else:
            agent_speaking = speaking

        if open_start is None and user_speaking and agent_speaking:
            open_start = ts
            open_started_by = "user" if kind == "user_state_changed" else "agent"
        elif open_start is not None and not (user_speaking and agent_speaking):
            resolution = "agent_yielded" if not agent_speaking else "user_stopped"
            overlaps.append(OverlapEvent(open_start, ts, resolution, open_started_by))
            open_start = None

    if open_start is not None and events:
        overlaps.append(
            OverlapEvent(open_start, events[-1]["ts_mono"], "unresolved", open_started_by)
        )
    return overlaps


def interrupt_to_silence_latencies(
    events: list[dict], overlaps: list[OverlapEvent]
) -> list[float]:
    """Latency (ms) from user barge-in to the agent leaving "speaking".

    Only user-initiated overlaps resolved as "agent_yielded" count. By
    construction this equals that overlap's duration; it is computed from the
    raw stream so the definition stays independent if reconstruction changes.
    """
    agent_stops = [
        ev["ts_mono"]
        for ev in events
        if ev.get("event") == "agent_state_changed" and ev.get("new_state") != "speaking"
    ]
    latencies: list[float] = []
    for ov in overlaps:
        if ov.resolution != "agent_yielded" or ov.started_by != "user":
            continue
        stop = next((ts for ts in agent_stops if ts > ov.started_mono), None)
        if stop is not None:
            latencies.append((stop - ov.started_mono) * 1000)
    return latencies


def false_interruption_summary(events: list[dict]) -> dict:
    fi = [ev for ev in events if ev.get("event") == "agent_false_interruption"]
    count = len(fi)
    resumed = sum(1 for ev in fi if ev.get("resumed") is True)
    return {
        "count": count,
        "resumed_count": resumed,
        "resume_rate_pct": (resumed / count * 100) if count else None,
    }


def turn_summary(events: list[dict]) -> dict:
    roles = {"user": 0, "assistant": 0, "unknown": 0}
    for ev in events:
        if ev.get("event") != "conversation_item_added":
            continue
        role = ev.get("role")
        roles[role if role in ("user", "assistant") else "unknown"] += 1
    duration = events[-1]["ts_mono"] - events[0]["ts_mono"] if events else 0.0
    return {
        "user_turns": roles["user"],
        "assistant_turns": roles["assistant"],
        "other_items": roles["unknown"],
        "duration_s": duration,
    }


# Seconds-valued latency fields per metrics class (livekit-agents 1.6.9).
# An allowlist, not "every numeric field": data also holds unix timestamps,
# token/character counts and tokens_per_second, which must not become "ms".
LATENCY_FIELDS: dict[str, tuple[str, ...]] = {
    "STTMetrics": ("duration", "acquire_time"),
    "LLMMetrics": ("ttft", "duration"),
    "TTSMetrics": ("ttfb", "duration", "acquire_time"),
    "EOUMetrics": ("end_of_utterance_delay", "transcription_delay", "on_user_turn_completed_delay"),
    "VADMetrics": ("inference_duration_total",),
    "AvatarMetrics": ("playback_latency",),
    "EOTInferenceMetrics": ("total_duration", "detection_delay", "prediction_duration"),
    "InterruptionMetrics": ("total_duration", "detection_delay", "prediction_duration"),
    "RealtimeModelMetrics": ("ttft", "duration"),
}


def _stats_ms(values_ms: list[float]) -> dict:
    # inclusive: the default "exclusive" method extrapolates past max on small n
    p95 = (
        statistics.quantiles(values_ms, n=20, method="inclusive")[-1]
        if len(values_ms) >= 2
        else max(values_ms)
    )
    return {
        "n": len(values_ms),
        "median": statistics.median(values_ms),
        "p95": p95,
        "max": max(values_ms),
    }


def latency_summary(events: list[dict]) -> dict:
    """Median / p95 / max (ms) of each stage's latency fields.

    Values <= 0 are dropped: in 1.6.9 they mean "not measured" (STT duration
    is 0.0 when streaming, EOU delays are 0.0 when end of speech was not
    detected, realtime ttft is -1 when no audio token was sent).
    """
    samples: dict[str, dict[str, list[float]]] = {}
    counts: dict[str, int] = {}
    for ev in events:
        if ev.get("event") != "metrics_collected":
            continue
        mtype = ev.get("metrics_type") or "unknown"
        counts[mtype] = counts.get(mtype, 0) + 1
        data = ev.get("data")
        if not isinstance(data, dict):
            continue
        for name in LATENCY_FIELDS.get(mtype, ()):
            value = data.get(name)
            if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
                continue
            samples.setdefault(mtype, {}).setdefault(name, []).append(value * 1000)

    summary: dict[str, dict] = {}
    for mtype, count in counts.items():
        stage: dict = {"count": count}
        for name, values in samples.get(mtype, {}).items():
            stage[name] = _stats_ms(values)
        summary[mtype] = stage
    return summary


WORD_BINS: tuple[tuple[str, int, int | None], ...] = (
    ("very_short_1-3_words", 1, 3),
    ("short_4-10_words", 4, 10),
    ("medium_11-30_words", 11, 30),
    ("long_31-100_words", 31, 100),
    ("very_long_100+_words", 101, None),
)


def _word_stats(counts: list[int]) -> dict:
    return {
        "n": len(counts),
        "min": min(counts) if counts else None,
        "max": max(counts) if counts else None,
        "median": statistics.median(counts) if counts else None,
        "mean": statistics.mean(counts) if counts else None,
    }


def user_turn_lengths(events: list[dict]) -> dict:
    """Word counts of Deepgram finals, plus words per committed user turn.

    The 1.6.9 Deepgram plugin emits a final for every Deepgram is_final
    segment (endpointing_ms defaults to 25 ms), and LiveKit joins several
    finals into one committed user turn. So finals per turn > 1 is normal;
    words_per_turn is the actual turn length.
    """
    final_counts: list[int] = []
    finals = 0
    longest = ""
    turns = 0
    words_per_turn: list[int] = []
    pending_words = 0
    for ev in events:
        kind = ev.get("event")
        if kind == "user_input_transcribed" and ev.get("is_final") is True:
            finals += 1
            transcript = (ev.get("transcript") or "").strip()
            if not transcript:
                continue
            words = len(transcript.split())
            final_counts.append(words)
            pending_words += words
            if len(transcript) > len(longest):
                longest = transcript
        elif kind == "conversation_item_added" and ev.get("role") == "user":
            turns += 1
            words_per_turn.append(pending_words)
            pending_words = 0

    distribution = {
        name: sum(1 for c in final_counts if c >= lo and (hi is None or c <= hi))
        for name, lo, hi in WORD_BINS
    }
    return {
        "final_transcripts": finals,
        "conversation_turns": turns,
        "fragmentation_ratio": finals / turns if turns else None,
        "word_counts": {**_word_stats(final_counts), "distribution": distribution},
        "words_per_turn": _word_stats(words_per_turn),
        "longest_transcript": longest[:200],
    }


FAST_FOLLOW_S = 1.5


def possible_turn_cutoffs(events: list[dict]) -> dict:
    """Event-order patterns suggesting LiveKit closed a user turn too early.

    Turn numbers are 1-based ordinals per role (user turn 3 is the third
    user conversation item). Items with no role (agent handoffs) are ignored.

    Pattern A: two user items with no assistant item between them. gap_s is
    commit-to-commit time; words_prev / words_curr sum the non-empty finals
    since the previous user item (or session start) for each of the two.

    Pattern B: a user item that directly follows an assistant item (no other
    user item between) within FAST_FOLLOW_S. The assistant item is added
    when the agent's speech ends or is interrupted, so a short gap can also
    be a deliberate barge-in.
    """
    pattern_a: list[dict] = []
    pattern_b: list[dict] = []
    user_n = 0
    agent_n = 0
    pending_words = 0
    prev_user: tuple[int, float, int] | None = None  # (turn number, ts_mono, words)
    last_item: tuple[str, int, float] | None = None  # (role, turn number, ts_mono)

    for ev in events:
        kind = ev.get("event")
        if kind == "user_input_transcribed" and ev.get("is_final") is True:
            pending_words += len((ev.get("transcript") or "").split())
            continue
        if kind != "conversation_item_added":
            continue
        role = ev.get("role")
        ts = ev["ts_mono"]
        if role == "assistant":
            agent_n += 1
            last_item = ("assistant", agent_n, ts)
        elif role == "user":
            user_n += 1
            words = pending_words
            pending_words = 0
            if last_item is not None and last_item[0] == "user" and prev_user is not None:
                pattern_a.append({
                    "user_turn_indices": (prev_user[0], user_n),
                    "gap_s": ts - prev_user[1],
                    "words_prev": prev_user[2],
                    "words_curr": words,
                })
            elif last_item is not None and last_item[0] == "assistant":
                gap = ts - last_item[2]
                if gap <= FAST_FOLLOW_S:
                    pattern_b.append({"agent_index": last_item[1], "user_index": user_n, "gap_s": gap})
            prev_user = (user_n, ts, words)
            last_item = ("user", user_n, ts)

    return {
        "pattern_a_back_to_back": pattern_a,
        "pattern_b_fast_follow": pattern_b,
        "pattern_a_count": len(pattern_a),
        "pattern_b_count": len(pattern_b),
    }


def _fmt(value: float | None, digits: int, unit: str) -> str:
    return "n/a" if value is None else f"{value:.{digits}f} {unit}"


def pretty_print(session_path: Path, summary: dict) -> None:
    turns = summary["turns"]
    overlaps = summary["overlaps"]
    latencies = summary["latencies_ms"]
    fi = summary["false_interruptions"]

    durations = [o["duration_s"] for o in overlaps]
    by_res = {r: sum(1 for o in overlaps if o["resolution"] == r)
              for r in ("agent_yielded", "user_stopped", "unresolved")}
    by_start = {s: sum(1 for o in overlaps if o["started_by"] == s) for s in ("user", "agent")}

    print("== Session ==")
    print(f"file:                    {session_path}")
    print(f"events:                  {summary['event_count']}")
    print(f"duration:                {_fmt(turns['duration_s'], 2, 's')}")
    print()
    print("== Turns ==")
    print(f"user turns:              {turns['user_turns']}")
    print(f"assistant turns:         {turns['assistant_turns']}")
    print(f"other items:             {turns['other_items']}")
    print()
    print("== Overlaps (reconstructed from state changes) ==")
    print(f"count:                   {len(overlaps)}")
    print(f"started by user:         {by_start['user']}")
    print(f"started by agent:        {by_start['agent']}")
    print(f"agent yielded:           {by_res['agent_yielded']}")
    print(f"user stopped:            {by_res['user_stopped']}")
    print(f"unresolved:              {by_res['unresolved']}")
    print(f"mean duration:           {_fmt(statistics.mean(durations) if durations else None, 2, 's')}")
    print(f"median duration:         {_fmt(statistics.median(durations) if durations else None, 2, 's')}")
    print(f"longest:                 {_fmt(max(durations) if durations else None, 2, 's')}")
    print(f"overlapping_speech evts: {summary['native_overlap_events']} (adaptive mode only)")
    print()
    print("== Latencies (user barge-in -> agent leaves speaking) ==")
    print(f"samples:                 {len(latencies)}")
    print(f"mean:                    {_fmt(statistics.mean(latencies) if latencies else None, 1, 'ms')}")
    print(f"median:                  {_fmt(statistics.median(latencies) if latencies else None, 1, 'ms')}")
    print(f"min:                     {_fmt(min(latencies) if latencies else None, 1, 'ms')}")
    print(f"max:                     {_fmt(max(latencies) if latencies else None, 1, 'ms')}")
    print()
    print("== False Interruptions ==")
    print(f"count:                   {fi['count']}")
    print(f"resumed:                 {fi['resumed_count']}")
    print(f"resume rate:             {_fmt(fi['resume_rate_pct'], 1, '%')}")
    print()
    print("== Pipeline Latencies ==")
    stages = summary["latencies_by_stage"]
    if not stages:
        print("no metrics_collected events")
    for mtype, stage in stages.items():
        if stage["count"] == 0:
            continue
        print(f"-- {mtype} ({stage['count']} samples) --")
        for name, st in stage.items():
            if name == "count":
                continue
            print(
                f"{name:<30} median: {_fmt(st['median'], 1, 'ms')}   "
                f"p95: {_fmt(st['p95'], 1, 'ms')}   max: {_fmt(st['max'], 1, 'ms')}   "
                f"(n={st['n']})"
            )
    print()
    _print_user_turn_lengths(summary["user_turn_lengths"])
    print()
    _print_possible_cutoffs(summary["possible_cutoffs"])


def _print_user_turn_lengths(utl: dict) -> None:
    print("== User Turn Lengths ==")
    wc = utl["word_counts"]
    if wc["n"] == 0:
        print("no user finals in session")
        return
    ratio = utl["fragmentation_ratio"]
    print(f"deepgram finals:         {utl['final_transcripts']}")
    print(f"conversation turns:      {utl['conversation_turns']}")
    print(f"fragmentation ratio:     {_fmt(ratio, 2, '')}  (finals per committed turn; >1 is normal)")
    print()
    print("word count per final:")
    print(f"  min:                   {wc['min']} words")
    print(f"  max:                   {wc['max']} words")
    print(f"  median:                {_fmt(wc['median'], 1, 'words')}")
    print(f"  mean:                  {_fmt(wc['mean'], 1, 'words')}")
    print()
    wpt = utl["words_per_turn"]
    print("words per committed turn:")
    print(f"  turns:                 {wpt['n']}")
    print(f"  min:                   {wpt['min'] if wpt['n'] else 'n/a'} words")
    print(f"  max:                   {wpt['max'] if wpt['n'] else 'n/a'} words")
    print(f"  median:                {_fmt(wpt['median'], 1, 'words')}")
    print(f"  mean:                  {_fmt(wpt['mean'], 1, 'words')}")
    print()
    dist = wc["distribution"]
    print("distribution (per final):")
    print(f"  very short (1-3):      {dist['very_short_1-3_words']}")
    print(f"  short (4-10):          {dist['short_4-10_words']}")
    print(f"  medium (11-30):        {dist['medium_11-30_words']}")
    print(f"  long (31-100):         {dist['long_31-100_words']}")
    print(f"  very long (100+):      {dist['very_long_100+_words']}")
    print()
    print("longest transcript (first 200 chars):")
    print(f"  {json.dumps(utl['longest_transcript'], ensure_ascii=True)}")


def _print_possible_cutoffs(pc: dict) -> None:
    print("== Possible Turn Cut-offs ==")
    if pc["pattern_a_count"] == 0 and pc["pattern_b_count"] == 0:
        print("no patterns detected")
        return
    print()
    print("Pattern A (back-to-back user turns, no agent reply between):")
    print(f"  count: {pc['pattern_a_count']}")
    for p in pc["pattern_a_back_to_back"]:
        a, b = p["user_turn_indices"]
        print(
            f"  - between user turn {a} and {b}: gap {p['gap_s']:.2f}s "
            f"({p['words_prev']} words -> {p['words_curr']} words)"
        )
    print()
    print(f"Pattern B (user turn within {FAST_FOLLOW_S}s of previous agent reply):")
    print(f"  count: {pc['pattern_b_count']}")
    for p in pc["pattern_b_fast_follow"]:
        print(f"  - after agent turn {p['agent_index']} -> user turn {p['user_index']}: gap {p['gap_s']:.2f}s")
    print()
    print("Interpretation:")
    print("  Pattern A is the clearer T-06 cut-off signal.")
    print("  Pattern B is weaker; could also be an intentional interrupt.")


def main() -> None:
    parser = argparse.ArgumentParser(description="Analyze a session JSONL log for T-04 overlap metrics.")
    parser.add_argument("jsonl", type=Path, help="path to logs/session-*.jsonl")
    parser.add_argument("--json", action="store_true", help="also print the summary dict as JSON on stderr")
    args = parser.parse_args()

    path: Path = args.jsonl
    if not path.is_file():
        print(f"error: file not found: {path}", file=sys.stderr)
        sys.exit(1)

    events = load_jsonl(path)
    overlaps = reconstruct_overlaps(events)
    summary = {
        "event_count": len(events),
        "turns": turn_summary(events),
        "overlaps": [asdict(o) for o in overlaps],
        "latencies_ms": interrupt_to_silence_latencies(events, overlaps),
        "false_interruptions": false_interruption_summary(events),
        "native_overlap_events": sum(1 for ev in events if ev.get("event") == "overlapping_speech"),
    }
    summary["latencies_by_stage"] = latency_summary(events)
    summary["user_turn_lengths"] = user_turn_lengths(events)
    summary["possible_cutoffs"] = possible_turn_cutoffs(events)

    pretty_print(path, summary)
    if args.json:
        print(json.dumps(summary, indent=2), file=sys.stderr)
    sys.exit(0)


if __name__ == "__main__":
    main()
