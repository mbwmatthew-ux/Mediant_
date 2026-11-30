"""
Ground-truth tests for modal_worker/chroma_alignment_experiment.py's
tempo-adaptive frame hop (see "MEDIANT — P0: Fix Performance Mistake
Detection", 2026-11-30).

Run:  python3 modal_worker/test_chroma_alignment_experiment.py
(requires the isolated real-audio-stack venv — same as
chroma_alignment_experiment.py itself; librosa/numpy/worker.py are not
part of the standard pytest suite's environment.)

Covers only the pure parameter logic (adaptive_frame_hop_sec) and
render_template's frame_hop_sec threading — not a re-run of the real
MusicNet validation, which lives in p0_frozen_validation.py and is not
something a unit test should be re-executing on every run.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import chroma_alignment_experiment as chroma  # noqa: E402

RESULTS = []


def check(desc, condition, detail=""):
    RESULTS.append((desc, bool(condition), detail))
    status = "PASS" if condition else "FAIL"
    print(f"  {status}  {desc}" + (f"   {detail}" if detail and not condition else ""))


def test_slow_pieces_keep_the_original_fixed_hop_unchanged():
    # 2204 (0.9595) and 2218 (1.0242) sec_per_beat from the real frozen
    # set -- both already aligned well under the old fixed 0.10s hop, so
    # the adaptive formula must not touch them (no regression risk
    # reintroduced for pieces that were never broken).
    check("sec_per_beat=0.96 (2204-like) keeps the 0.10s ceiling",
          chroma.adaptive_frame_hop_sec(0.9595) == chroma.FRAME_HOP_SEC)
    check("sec_per_beat=1.02 (2218-like) keeps the 0.10s ceiling",
          chroma.adaptive_frame_hop_sec(1.0242) == chroma.FRAME_HOP_SEC)


def test_fast_pieces_get_a_finer_hop():
    # 2244 (0.2616) and 2289 (0.4193) sec_per_beat -- the two pieces that
    # regressed under the fixed hop. Both must get a finer-than-default
    # hop under the fix.
    hop_2244 = chroma.adaptive_frame_hop_sec(0.2616)
    hop_2289 = chroma.adaptive_frame_hop_sec(0.4193)
    check("sec_per_beat=0.26 (2244-like) gets a hop finer than the old fixed 0.10s",
          hop_2244 < chroma.FRAME_HOP_SEC, detail=f"got {hop_2244}")
    check("sec_per_beat=0.42 (2289-like) gets a hop finer than the old fixed 0.10s",
          hop_2289 < chroma.FRAME_HOP_SEC, detail=f"got {hop_2289}")
    check("the faster piece (2244) gets an equal-or-finer hop than the slower one (2289)",
          hop_2244 <= hop_2289)


def test_hop_never_goes_below_the_floor_on_an_extremely_fast_piece():
    # A pathologically fast nominal tempo (e.g. a mis-measured sec_per_beat
    # near zero) must not drive the hop toward zero -- MIN_FRAME_HOP_SEC
    # bounds compute/memory regardless of input.
    hop = chroma.adaptive_frame_hop_sec(0.01)
    check("an extremely small sec_per_beat is floored at MIN_FRAME_HOP_SEC",
          hop == chroma.MIN_FRAME_HOP_SEC, detail=f"got {hop}")


def test_render_template_actually_uses_the_passed_frame_hop_sec():
    # One note, one beat long, at a tempo of 1 sec/beat. With hop=0.5s the
    # note should span 2 frames; with hop=0.1s it should span ~10 -- if
    # frame_hop_sec weren't threaded through (e.g. silently falling back to
    # the module-level default), both calls would return the same frame
    # count regardless of the hop requested.
    score_events = [(0.0, 1.0, 0, 1)]  # onset_beat, dur_beats, pitch_class, measure
    template_coarse, _ = chroma.render_template(score_events, total_beats=1.0,
                                                 sec_per_beat=1.0, frame_hop_sec=0.5)
    template_fine, _ = chroma.render_template(score_events, total_beats=1.0,
                                                sec_per_beat=1.0, frame_hop_sec=0.1)
    check("a finer frame_hop_sec produces more frames for the same audio duration",
          template_fine.shape[1] > template_coarse.shape[1],
          detail=f"coarse={template_coarse.shape[1]} fine={template_fine.shape[1]}")


def main():
    print("=" * 70)
    print("chroma_alignment_experiment — tempo-adaptive frame hop tests")
    print("=" * 70)
    for t in (
        test_slow_pieces_keep_the_original_fixed_hop_unchanged,
        test_fast_pieces_get_a_finer_hop,
        test_hop_never_goes_below_the_floor_on_an_extremely_fast_piece,
        test_render_template_actually_uses_the_passed_frame_hop_sec,
    ):
        try:
            t()
        except Exception as e:  # noqa: BLE001
            import traceback
            RESULTS.append((t.__name__, False, f"{type(e).__name__}: {e}"))
            print(f"  ERROR {t.__name__}: {type(e).__name__}: {e}")
            traceback.print_exc()
    passed = sum(1 for _, ok, _ in RESULTS if ok)
    print("\n" + "=" * 70)
    print(f"{passed}/{len(RESULTS)} checks passed")
    failed = [(n, d) for n, ok, d in RESULTS if not ok]
    for n, d in failed:
        print(f"  FAILED: {n}  {d}")
    print("=" * 70)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
