"""
"MEDIANT -- Identify the Actual Mistake-Detection Failure" (2026-11-30):
final narrowing of verified_alignment_diagnostic.py's result. With
alignment already proven not to be the bottleneck (recall 0/6 under
both DTW and verified ground-truth alignment), is the failure (i) CREPE
never detecting a usable event near the injected note's real time at
all, or (ii) CREPE detecting the actual injected (wrong) pitch
accurately, with find_wrong_note_candidates' own comparator logic
(squeak filter / confidence or duration gates / semitone-distance
threshold) then suppressing it?

RESULT: (ii) in all 6 cases -- CREPE detects the real injected pitch
every time, with usable confidence (65-89%). The suppression traces to
two concrete mechanisms in find_wrong_note_candidates, confirmed by
direct inspection (not guessed): the squeak filter's own confidence
threshold (_SQUEAK_CONF=70) sits ABOVE the main evidence gate's
(MIN_CONF=65), so a real wrong note detected at 65-70% confidence
passes the main gate but gets discarded first as a "squeak" (3/6
cases); and the measure-wide "must be >=2 semitones AND >=2
pitch-classes from EVERY pitch anywhere in the bar" tolerance -- meant
to excuse alignment slop -- also excuses a genuine wrong note whenever
it happens to land close to some OTHER, unrelated pitch elsewhere in a
dense/multi-note measure, which is confirmed in all 6/6 cases (min_dist
or min_pc_dist = 1 against some note in the bar other than the one
actually expected at that beat). See agent_workspace/AGENT_TASKS.md for
the full case-by-case numbers.

Usage:
    python why_recall_zero.py
(requires the isolated real-audio-stack venv; fixtures at
modal_worker/injected_cases/.)
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import worker as w  # noqa: E402

INJECTED_DIR = Path(__file__).parent / "injected_cases"
manifest = json.load(open(INJECTED_DIR / "manifest.json"))

for case in manifest:
    pid = case["piece"]
    instrument = case["instrument"]
    onset, offset = case["onset_sec"], case["offset_sec"]
    wav_bytes = Path(case["wav_path"]).read_bytes()

    events = w.run_pitch_tracking(wav_bytes, instrument=instrument)
    # Find any detected event overlapping the injected note's real window
    # (+/- 0.3s margin, generous for onset-detection slack).
    nearby = [ev for ev in events
              if ev.get("time_sec") is not None
              and onset - 0.3 <= ev["time_sec"] <= offset + 0.3]

    print(f"\ncase {case['case']} ({pid}, {instrument}): "
          f"original_note={case['original_note']} new_note(injected)={case['new_note']} "
          f"window=[{onset:.2f}, {offset:.2f}]s")
    if not nearby:
        print("  NO detected event at all in this window -- CREPE/audio-event miss")
        continue
    for ev in nearby:
        midi = ev.get("midi_raw", ev.get("midi"))
        print(f"  detected: midi={midi} pitches={ev.get('pitches')} "
              f"t={ev.get('time_sec'):.2f}s conf={ev.get('confidence')} "
              f"held_sec={ev.get('held_sec')} stable_sec={ev.get('stable_sec')} "
              f"from_probe={ev.get('from_probe')}")
        if midi is not None:
            if int(round(midi)) == case["new_note"]:
                print("    -> matches the INJECTED (wrong) pitch accurately")
            elif int(round(midi)) == case["original_note"]:
                print("    -> matches the ORIGINAL (expected) pitch -- splice not reflected in CREPE's read")
            else:
                print(f"    -> matches NEITHER (detected something else entirely)")
