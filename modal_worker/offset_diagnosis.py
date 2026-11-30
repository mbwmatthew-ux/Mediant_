"""
"MEDIANT -- Identify the Actual Mistake-Detection Failure" (2026-11-30):
diagnose whether the persistent one-measure (or worse) alignment offset
on production's worst-aligned pieces is a constant shift (measure
numbering / pickup convention) or a growing one (tempo drift), using
only existing ground-truth data -- no DTW redesign, just measurement.

RESULT: neither. On both bad pieces (2222, 2297), the offset is near
ZERO in the early third (dominated by offset=0), spikes to a large,
scattered value in the MIDDLE third (not a single constant -- many
different large magnitudes), then RECOVERS back toward zero by the
late third. That shape rules out a constant pickup/numbering shift
(would show from note 1) and rules out monotonic tempo drift (would
grow, not spike-and-recover). It matches a transient DTW-path
derailment during a specific passage. Inspecting the score content at
the derailed measures (piece 2222, ~90-115) shows dense, fast
multi-note writing (six notes per beat-group, mostly sixteenth-note
runs) -- consistent with the already-documented, pre-existing finding
that CREPE's discrete event extraction becomes unreliable on fast/dense
passages, which then throws off the discrete-event DTW's path for that
stretch until clearer acoustic landmarks let it re-converge. The good
control piece (2218) stays near-zero in all three thirds. See
agent_workspace/AGENT_TASKS.md for the full numbers.

Usage:
    python offset_diagnosis.py
(requires the isolated real-audio-stack venv.)
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import worker as w  # noqa: E402
from run_p0_benchmark import load_piece  # noqa: E402
from validate_alignment_against_musicnet import nearest_ground_truth_measure  # noqa: E402

PIECES = ["2222", "2297", "2218"]  # worst, moderate, good (production's own accuracy)

for pid in PIECES:
    score, ground_truth, wav_bytes, bpm = load_piece(pid)
    manifest = json.load(open(Path(__file__).parent / "p0_sprint_frozen_eval_manifest.json"))
    instrument = manifest["instruments"][pid]

    events = w.run_pitch_tracking(wav_bytes, instrument=instrument)
    aligned = w.dtw_align_to_score(events, score, start_measure=1, beats_per_measure=bpm)
    if not aligned:
        print(f"{pid}: dtw_align_to_score declined")
        continue

    last_measure = score["measures"][-1]["number"]
    offsets = []
    for ev in aligned:
        t = ev.get("time_sec")
        pred_m = ev.get("measure")
        if t is None or pred_m is None:
            continue
        true_m = nearest_ground_truth_measure(t, ground_truth, bpm)
        if true_m is None:
            continue
        offsets.append((t, pred_m, true_m, pred_m - true_m))

    n = len(offsets)
    if n == 0:
        print(f"{pid}: no matchable events")
        continue
    # Split into thirds by position in the piece to check growth over time.
    offsets.sort(key=lambda o: o[0])
    third = max(n // 3, 1)
    early, mid, late = offsets[:third], offsets[third:2 * third], offsets[2 * third:]

    def summarize(label, chunk):
        if not chunk:
            print(f"    {label}: (empty)")
            return
        vals = [o[3] for o in chunk]
        mean = sum(vals) / len(vals)
        from collections import Counter
        hist = Counter(vals)
        top = sorted(hist.items(), key=lambda kv: -kv[1])[:5]
        print(f"    {label}: n={len(chunk)} mean_offset={mean:+.2f} "
              f"top_offsets={top}")

    print(f"\n{pid} ({instrument}), {n} matched events, last_measure={last_measure}, bpm={bpm}:")
    summarize("EARLY third", early)
    summarize("MID   third", mid)
    summarize("LATE  third", late)
