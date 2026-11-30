"""
Task 2 feasibility experiment ("MEDIANT -- Audio Recovery: Measurement
Fix + New Architecture Feasibility", 2026-10-31): chroma/CQT-based
continuous-feature score-to-audio alignment, as a genuinely different
formulation vs the production pitch-SEQUENCE DTW (dtw_align_to_score),
which depends on CREPE's discrete event extraction.

NOT wired into the production pipeline. A standalone experiment script,
same category as validate_alignment_against_musicnet.py /
inject_audio_mistakes.py -- needs the same isolated real-audio-stack
venv, not part of the Modal image.

Builds a synthetic chroma "template" from the symbolic score (one frame
per FRAME_HOP_SEC, pitch-class energy from whichever note is sounding,
at a nominal average tempo derived from the real audio's duration), and
extracts real chroma_cqt from the real MusicNet audio. The two are
aligned with librosa.sequence.dtw (continuous DTW over feature
matrices, not over discrete note events -- CREPE's pitch/onset
extraction is bypassed entirely). Each ground-truth note's own onset is
then looked up through the resulting warping path to get a predicted
measure, scored with the exact same classify_alignment() the production
validator (validate_alignment_against_musicnet.py) uses, for a direct
apples-to-apples comparison.

Instrument transposition (written vs sounding pitch) is applied via
transpose_for_instrument(), the same production helper
find_wrong_note_candidates uses, even though every test piece here
(Violin/Cello) is non-transposing -- for correctness and so this script
generalizes to transposing instruments.

Measured result (2026-10-31, real audio, real MusicNet data):
current pipeline (CREPE events + dtw_align_to_score) vs this approach,
measure-localization accuracy, same 5 pieces:

  piece  instrument  current   chroma-DTW
  2220   Cello        0.4%      66.8%
  2242   Violin       49.8%     78.3%
  2296   Cello        2.0%      80.1%
  2293   Cello        82.5%     88.7%
  2295   Cello        83.2%     85.3%

2220/2242/2296 are the three pieces where the prior sprint's diagnostic
(real CREPE events vs MusicNet's own ground-truth events, both fed
through the UNCHANGED dtw_align_to_score) found the current DTW
algorithm itself defective independent of input quality (7.4%/6.8%/9.0%
even with perfect events). This experiment shows those same three
pieces align dramatically better under a continuous-feature formulation
-- strong evidence the defect is in the discrete pitch-SEQUENCE DTW
formulation itself, not fixable by improving CREPE's event extraction.
2293/2295 (where the current approach already does reasonably) show a
small additional gain, not a regression.

Also notable: this approach's "unmatched" rate (no measure assigned to
a real ground-truth note at all) is near-zero on 4/5 pieces, vs the
current approach's 2.3%-41.5% -- every audio frame gets SOME alignment
by construction, so every ground-truth note gets a prediction, right or
wrong. The current discrete-event approach can simply fail to produce
any aligned event near a given ground-truth note at all; this one can't.

What this does NOT demonstrate (see the owning directive's own
constraint: "do not confuse improved alignment with demonstrated
mistake-detection accuracy"): whether find_wrong_note_candidates (or an
equivalent) can be adapted to consume this chroma-DTW's continuous
alignment output and produce reliable wrong-note flags. That is a
separate, unbuilt, unverified step -- this script only tests the
ALIGNMENT stage.

UPDATE (2026-11-30, "MEDIANT -- P0: Fix Performance Mistake Detection"):
the tempo-adaptive frame hop proposed as the fix for the two frozen-set
regressions below (2244, 2289 -- both unusually fast pieces) was
implemented (adaptive_frame_hop_sec) and validated against the real
frozen set. RESULT: NO-GO, hypothesis falsified. On the actual
regressed pieces, accuracy was statistically unchanged under the finer,
correctly-applied hop (2244: 47.1%->46.7%; 2289: 85.4%->84.3%) -- not a
resolution/quantization problem. The dominant failure mode on 2244
stayed "off_by_one" for ~53% of notes in both the fixed-hop and
adaptive-hop runs (855/1619 vs 861/1619) -- a near-constant one-measure
offset, not scattered noise, which is the signature of this prototype's
SINGLE nominal average-tempo template (render_template's one
sec_per_beat for the whole piece) not matching a fast piece's real,
locally-varying tempo -- a different and larger problem than frame
resolution, out of scope for this directive's "do not begin another
sequence of speculative DTW adjustments." The hybrid (C) also
introduced 6 NEW false positives on 2244 that did not exist under
production (FP_A=0 -> FP_C=6), under both the fixed and adaptive hop --
a regression, not a wash, on exactly the targeted piece. Across the
full 18-piece held-out set, the hybrid's false-positive rate was
directionally better in aggregate (8/18 pieces, 34 flags vs production's
10/18, 38) but not uniformly -- 3 pieces improved (2220, 2222, 2295),
3 got worse (2204, 2241, 2293, plus 2244 above), the rest unchanged.
Conclusion: adaptive_frame_hop_sec is correct, tested, harmless
infrastructure (kept, with regression tests in
test_chroma_alignment_experiment.py), but it does not fix the
identified regression and is not sufficient grounds to pursue wiring
chroma/CQT into production. See agent_workspace/AGENT_TASKS.md for the
full before/after numbers.

Usage:
    python chroma_alignment_experiment.py
(piece IDs/instruments are hardcoded in PIECES below; data expected at
/Users/matthewwu/.cache/mediant_validation/data/{midis,audio,labels}/)
"""
import sys
import time
from pathlib import Path

import librosa
import numpy as np

sys.path.insert(0, str(Path(__file__).parent))
import worker as w  # noqa: E402
from validate_alignment_against_musicnet import (  # noqa: E402
    midi_score_to_dict, load_ground_truth, calibrate_assumptions,
    classify_alignment, pct,
)

DATA_DIR = Path("/Users/matthewwu/.cache/mediant_validation/data")
# "MEDIANT -- P0: Fix Performance Mistake Detection" (2026-11-30): the
# frozen-set validation found a real regression on the two fastest pieces
# tested (2244 sec_per_beat=0.26, 2289 sec_per_beat=0.42) under the FIXED
# 0.10s hop below -- root-caused as the hop being too coarse to resolve
# that piece's actual note density, not a flaw in the chroma/CQT approach
# itself. FRAME_HOP_SEC is kept as the default/ceiling for slower pieces
# (unchanged behavior there -- no regression risk reintroduced), and
# adaptive_frame_hop_sec() below scales it down for faster ones. 1/8 beat
# resolves down to a 32nd-note subdivision; MIN_FRAME_HOP_SEC bounds how
# fine it goes on an extremely fast piece, so compute/memory stays bounded.
FRAME_HOP_SEC = 0.10
MIN_FRAME_HOP_SEC = 0.02
N_CHROMA = 12
MUSICNET_SR = 44100


def adaptive_frame_hop_sec(sec_per_beat: float) -> float:
    """Tempo-adaptive chroma frame hop: fine enough to resolve this piece's
    actual beat duration, never coarser than FRAME_HOP_SEC (today's fixed
    value, which already works for slower pieces), never finer than
    MIN_FRAME_HOP_SEC."""
    return max(MIN_FRAME_HOP_SEC, min(FRAME_HOP_SEC, sec_per_beat / 8))

PIECES = {
    "2220": "Cello",   # current pipeline fails even with perfect ground-truth events
    "2242": "Violin",  # current pipeline fails even with perfect ground-truth events
    "2296": "Cello",   # current pipeline fails even with perfect ground-truth events
    "2293": "Cello",   # current pipeline already works reasonably -- regression check
    "2295": "Cello",   # current pipeline already works reasonably -- regression check
}


def build_score_events(score: dict, beats_per_measure: int, transpose_semitones: int):
    """Flatten score into (onset_beat, duration_beats, pitch_class, measure)
    tuples, in beat units, SOUNDING pitch (transposition applied)."""
    events = []
    cur_beat_base = 0.0
    for m in score["measures"]:
        for n in m.get("notes", []):
            if n.get("is_rest") or not n.get("pitch"):
                continue
            midi = w.midi_from_name(n["pitch"])
            if midi is None:
                continue
            sounding_pc = (midi + transpose_semitones) % 12
            onset_beat = cur_beat_base + (n.get("beat", 1.0) - 1.0)
            dur_beats = max(n.get("duration_beats", 1.0), 0.1)
            events.append((onset_beat, dur_beats, sounding_pc, m["number"]))
        cur_beat_base += beats_per_measure
    events.sort(key=lambda e: e[0])
    return events


def render_template(score_events, total_beats: float, sec_per_beat: float,
                     frame_hop_sec: float = FRAME_HOP_SEC):
    """One chroma column per frame_hop_sec across the score's nominal
    render timeline (average tempo). Returns (template[12,T], measure_per_frame[T])."""
    total_sec = total_beats * sec_per_beat
    n_frames = max(int(total_sec / frame_hop_sec) + 1, 1)
    template = np.zeros((N_CHROMA, n_frames), dtype=np.float64)
    measure_per_frame: list[int | None] = [None] * n_frames

    for onset_beat, dur_beats, pc, measure_num in score_events:
        onset_sec = onset_beat * sec_per_beat
        end_sec = (onset_beat + dur_beats) * sec_per_beat
        f0 = int(onset_sec / frame_hop_sec)
        f1 = min(int(end_sec / frame_hop_sec) + 1, n_frames)
        for f in range(max(f0, 0), f1):
            template[pc, f] = 1.0
            measure_per_frame[f] = measure_num

    # Rests/gaps: carry the previous measure forward (a real ground-truth
    # onset can still land here via the warping path) and give silence a
    # small uniform floor rather than a literal zero column, which is
    # degenerate for a euclidean-distance DTW.
    last_measure = None
    for f in range(n_frames):
        if template[:, f].sum() == 0:
            template[:, f] = 0.05
        if measure_per_frame[f] is not None:
            last_measure = measure_per_frame[f]
        else:
            measure_per_frame[f] = last_measure
    return template, measure_per_frame


def run_one_piece(piece_id: str, instrument: str) -> dict:
    midi_path = DATA_DIR / "midis" / f"{piece_id}.mid"
    wav_path = DATA_DIR / "audio" / f"{piece_id}.wav"
    label_path = DATA_DIR / "labels" / f"{piece_id}.csv"

    score = midi_score_to_dict(midi_path)
    beats_per_measure = w.beats_per_measure_from_time_sig(score["time_signature"])
    ground_truth = load_ground_truth(label_path)
    if not calibrate_assumptions(score, ground_truth, beats_per_measure, piece_id):
        return {"piece": piece_id, "error": "calibration failed"}

    transpose = w.transpose_for_instrument(instrument) or 0
    score_events = build_score_events(score, beats_per_measure, transpose)
    if not score_events:
        return {"piece": piece_id, "error": "no pitched notes in score"}

    y, sr = librosa.load(str(wav_path), sr=MUSICNET_SR, mono=True)
    audio_duration_sec = len(y) / sr

    last_onset_beat, last_dur, _, _ = score_events[-1]
    total_beats = last_onset_beat + last_dur
    sec_per_beat = audio_duration_sec / total_beats  # nominal, piece-average tempo
    frame_hop_sec = adaptive_frame_hop_sec(sec_per_beat)

    template, measure_per_frame = render_template(score_events, total_beats, sec_per_beat, frame_hop_sec)

    hop_length = int(round(sr * frame_hop_sec))
    audio_chroma = librosa.feature.chroma_cqt(y=y, sr=sr, hop_length=hop_length)
    audio_n_frames = audio_chroma.shape[1]

    t0 = time.time()
    D, wp = librosa.sequence.dtw(X=template, Y=audio_chroma, metric="euclidean")
    dtw_elapsed = time.time() - t0

    wp_sorted = wp[::-1]  # librosa returns end -> start
    audio_to_template: dict[int, int] = {}
    for t_idx, a_idx in wp_sorted:
        audio_to_template.setdefault(a_idx, t_idx)

    outcomes = []
    for g in ground_truth:
        true_measure = int(g["start_beat"] // beats_per_measure) + 1
        a_idx = max(0, min(int(g["onset_sec"] / frame_hop_sec), audio_n_frames - 1))
        t_idx = audio_to_template.get(a_idx)
        if t_idx is None:
            nearest = min(audio_to_template.keys(), key=lambda k: abs(k - a_idx))
            t_idx = audio_to_template[nearest]
        predicted_measure = measure_per_frame[min(t_idx, len(measure_per_frame) - 1)]
        outcomes.append(classify_alignment(predicted_measure, true_measure))

    counts = {k: outcomes.count(k) for k in ("correct", "off_by_one", "wrong", "unmatched")}
    return {
        "piece": piece_id, "instrument": instrument, "n_notes": len(outcomes),
        "counts": counts, "correct_pct": pct(counts, "correct"),
        "dtw_elapsed_sec": dtw_elapsed, "sec_per_beat": sec_per_beat,
        "frame_hop_sec": frame_hop_sec,
    }


if __name__ == "__main__":
    for piece_id, instrument in PIECES.items():
        t0 = time.time()
        try:
            r = run_one_piece(piece_id, instrument)
        except Exception as e:
            r = {"piece": piece_id, "error": f"{type(e).__name__}: {e}"}
        r["wall_sec"] = time.time() - t0
        print(r)
