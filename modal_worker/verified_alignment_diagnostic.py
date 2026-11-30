"""
"MEDIANT -- Identify the Actual Mistake-Detection Failure" (2026-11-30):
the one decisive diagnostic separating ALIGNMENT error from COMPARATOR
error.

Condition 1 (normal): real CREPE events -> w.dtw_align_to_score (the
production alignment) -> w.find_wrong_note_candidates (unmodified).

Condition 2 (verified alignment): the SAME real CREPE events, but each
event's measure is assigned via nearest_ground_truth_measure(event
time, ground_truth, beats_per_measure) -- MusicNet's own independently
verified onset-time-to-measure correspondence, NOT DTW's prediction and
NOT anything derived from DTW's output. This is the oracle already used
elsewhere in this codebase to SCORE DTW's accuracy -- reusing it to
build alignment, not to grade it, bypasses DTW entirely without
manufacturing new ground truth from the thing being evaluated.

Two measurements, both using the SAME unmodified find_wrong_note_candidates:

(A) Recall, using the 6 PRE-BUILT real injected-mistake fixtures
    (modal_worker/injected_cases/, manifest.json) -- real audio with a
    single real, independently-verified wrong note spliced in at a
    known measure/time. Not re-generated; reused as-is per the
    directive's "reuse trusted annotations where available."

(B) False positives, on real UNMODIFIED audio across the full 18-piece
    held-out set -- same methodology as the prior round's FP measurement.

Zero paid API calls, CPU-only, find_wrong_note_candidates/
dtw_align_to_score both used completely unmodified.

RESULT (2026-11-30): verified alignment made NO improvement to either
metric -- recall stayed 0/6 (identical to DTW alignment), and false
positives were slightly WORSE (11/18 pieces, 41 flags vs DTW's 10/18,
38 flags), not better. This rules out alignment as the dominant
bottleneck for either recall or false-positive rate. See
why_recall_zero.py for the follow-up that traces recall=0 to two
specific comparator-logic mechanisms in find_wrong_note_candidates
itself, not to CREPE or DTW. Full numbers: agent_workspace/AGENT_TASKS.md.

Usage:
    python verified_alignment_diagnostic.py
(requires the isolated real-audio-stack venv -- same as the other
modal_worker/*_alignment*.py / *_benchmark.py scripts; data expected at
/Users/matthewwu/.cache/mediant_validation/data/{midis,audio,labels}/,
fixtures at modal_worker/injected_cases/.)
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import worker as w  # noqa: E402
from run_p0_benchmark import HELD_OUT_18, load_piece  # noqa: E402
from validate_alignment_against_musicnet import (  # noqa: E402
    load_ground_truth, nearest_ground_truth_measure, calibrate_assumptions, load_rows,
)

DATA_DIR = Path("/Users/matthewwu/.cache/mediant_validation/data")
INJECTED_DIR = Path(__file__).parent / "injected_cases"
ROWS = {r["id"]: r for r in load_rows(DATA_DIR / "musicnet_metadata.csv")}


def flag_measures(flags):
    import re
    out = set()
    for f in flags:
        m = re.search(r"measure (\d+)", f)
        if m:
            out.add(int(m.group(1)))
    return out


def verified_align(events, ground_truth, bpm):
    out = []
    for ev in events:
        if not ev.get("pitches"):
            continue
        t = ev.get("time_sec")
        if t is None:
            continue
        measure = nearest_ground_truth_measure(t, ground_truth, bpm)
        if measure is None:
            continue
        ev2 = dict(ev)
        ev2["measure"] = measure
        out.append(ev2)
    return out


# ---------------------------------------------------------------------------
# (A) Recall on the 6 pre-built, real injected-mistake fixtures
# ---------------------------------------------------------------------------
print("=" * 78)
print("(A) RECALL on pre-built real injected-mistake fixtures")
print("=" * 78)

manifest = json.load(open(INJECTED_DIR / "manifest.json"))
recall_results = []
for case in manifest:
    pid = case["piece"]
    instrument = case["instrument"]
    true_measure = case["measure"]
    wav_bytes = Path(case["wav_path"]).read_bytes()

    score, ground_truth, _, bpm = load_piece(pid)
    if not calibrate_assumptions(score, ground_truth, bpm, pid):
        print(f"case {case['case']} ({pid}): calibration failed, skipped")
        continue

    events = w.run_pitch_tracking(wav_bytes, instrument=instrument)

    aligned_dtw = w.dtw_align_to_score(events, score, start_measure=1, beats_per_measure=bpm)
    flags_dtw = w.find_wrong_note_candidates(aligned_dtw, score, instrument=instrument) if aligned_dtw else []
    recall_dtw = true_measure in flag_measures(flags_dtw)

    aligned_verified = verified_align(events, ground_truth, bpm)
    flags_verified = w.find_wrong_note_candidates(aligned_verified, score, instrument=instrument)
    recall_verified = true_measure in flag_measures(flags_verified)

    recall_results.append({
        "case": case["case"], "piece": pid, "instrument": instrument,
        "true_measure": true_measure,
        "recall_dtw": recall_dtw, "recall_verified": recall_verified,
        "n_flags_dtw": len(flags_dtw), "n_flags_verified": len(flags_verified),
    })
    print(f"case {case['case']} ({pid}, {instrument}, measure {true_measure}): "
          f"recall_DTW={recall_dtw} recall_VERIFIED={recall_verified} "
          f"n_flags_dtw={len(flags_dtw)} n_flags_verified={len(flags_verified)}")

n = len(recall_results)
n_recall_dtw = sum(r["recall_dtw"] for r in recall_results)
n_recall_verified = sum(r["recall_verified"] for r in recall_results)
print(f"\nRECALL summary: DTW {n_recall_dtw}/{n}, VERIFIED alignment {n_recall_verified}/{n}")

# ---------------------------------------------------------------------------
# (B) False positives on unmodified audio, full 18-piece set
# ---------------------------------------------------------------------------
print("\n" + "=" * 78)
print("(B) FALSE POSITIVES on real unmodified audio, 18-piece held-out set")
print("=" * 78)

fp_results = []
pieces_flagged_dtw = pieces_flagged_verified = 0
total_flags_dtw = total_flags_verified = 0
for pid in HELD_OUT_18:
    score, ground_truth, wav_bytes, bpm = load_piece(pid)
    instrument = ROWS[pid]["instrument"]
    if not calibrate_assumptions(score, ground_truth, bpm, pid):
        continue

    events = w.run_pitch_tracking(wav_bytes, instrument=instrument)

    aligned_dtw = w.dtw_align_to_score(events, score, start_measure=1, beats_per_measure=bpm)
    flags_dtw = w.find_wrong_note_candidates(aligned_dtw, score, instrument=instrument) if aligned_dtw else []

    aligned_verified = verified_align(events, ground_truth, bpm)
    flags_verified = w.find_wrong_note_candidates(aligned_verified, score, instrument=instrument)

    if flags_dtw:
        pieces_flagged_dtw += 1
        total_flags_dtw += len(flags_dtw)
    if flags_verified:
        pieces_flagged_verified += 1
        total_flags_verified += len(flags_verified)

    fp_results.append({"piece": pid, "fp_dtw": len(flags_dtw), "fp_verified": len(flags_verified)})
    print(f"{pid} ({instrument}): FP_DTW={len(flags_dtw)} FP_VERIFIED={len(flags_verified)}")

print(f"\nFP summary: DTW {pieces_flagged_dtw}/{len(fp_results)} pieces flagged, "
      f"{total_flags_dtw} total flags; "
      f"VERIFIED alignment {pieces_flagged_verified}/{len(fp_results)} pieces flagged, "
      f"{total_flags_verified} total flags")

print("\n" + "=" * 78)
print("FINAL SUMMARY")
print(f"  Recall  (DTW alignment):      {n_recall_dtw}/{n}")
print(f"  Recall  (verified alignment): {n_recall_verified}/{n}")
print(f"  FP      (DTW alignment):      {pieces_flagged_dtw}/{len(fp_results)} pieces, {total_flags_dtw} flags")
print(f"  FP      (verified alignment): {pieces_flagged_verified}/{len(fp_results)} pieces, {total_flags_verified} flags")
print("=" * 78)
