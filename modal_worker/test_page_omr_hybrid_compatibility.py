#!/usr/bin/env python3
"""
Task 2 verification: does page_omr_adapter's canonical score output work
UNCHANGED through the real V1 hybrid pipeline (DTW alignment, Claude
coaching, score_practice_analysis) -- the audio analysis, coaching, and
frontend contract this task must not touch?

Does NOT load the real page-omr model (same approach as
test_page_omr_adapter.py: monkeypatch run_inference/deskew_image/
_ensure_model_loaded, exercise the real kern-to-canonical-measure
conversion). Does NOT make any paid Claude/Gemini call (worker.py's
anthropic import is faked, same pattern as diagnose_coverage.py).

Run: python3 modal_worker/test_page_omr_hybrid_compatibility.py
"""
import sys, os, types, json, re
from unittest.mock import MagicMock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
# NOT music21 -- page_omr_adapter's kern-to-canonical-measure conversion
# needs the REAL library (humdrum parsing); mocking it here (as
# diagnose_coverage.py does, since IT never touches page_omr_adapter)
# silently produces zero measures instead of raising, which looks like a
# page-omr bug and is actually a test-harness mistake.
for _n in ["modal", "torch", "torchcrepe", "librosa", "soundfile",
           "requests", "scipy", "scipy.signal", "pretty_midi", "mido", "httpx"]:
    sys.modules.setdefault(_n, MagicMock())
import numpy as np                                     # noqa: E402
sys.modules["numpy"] = np


class _FakeMessages:
    def create(self, **kw):
        prompt = kw["messages"][0]["content"]
        idxs = [int(x) for x in re.findall(r'^\[(\d+)\] ', prompt, re.M)]
        return types.SimpleNamespace(content=[types.SimpleNamespace(
            text=json.dumps({"coaching": [
                {"i": i, "title": f"T{i}", "body": "A. B."} for i in idxs]}))])

    def count_tokens(self, **kw):
        return types.SimpleNamespace(input_tokens=1200)


class _FakeAnthropic:
    def __init__(self, **kw): self.messages = _FakeMessages()


_anth = types.ModuleType("anthropic"); _anth.Anthropic = _FakeAnthropic
sys.modules["anthropic"] = _anth

import importlib.util                                  # noqa: E402
_spec = importlib.util.spec_from_file_location(
    "worker", os.path.join(os.path.dirname(os.path.abspath(__file__)), "worker.py"))
w = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(w)

import page_omr_adapter as poa                          # noqa: E402
import score_practice_analysis as spa                    # noqa: E402

ROWS = []


def check(name, expect, ok, detail=""):
    ROWS.append((name, expect, ok, detail))


# The exact proven page-omr kern fixture from test_page_omr_adapter.py
# (that file's own docstring: captured from the real model against a real
# rendered page with known ground truth -- not a hand-crafted guess at
# Humdrum syntax, which is why this test reuses it verbatim rather than
# inventing a new one).
_KERN = """**kern
*staff1
*clefG2
*k[]
*M4/4
=
4c
4e
4g
4cc
=
4b
4g
4e
4c
*-
"""

orig_ensure = poa._ensure_model_loaded
orig_decode = poa._bytes_to_image
orig_deskew = poa.deskew_image
orig_infer  = poa.run_inference
orig_ratio  = poa.collapse_ratio
try:
    poa._ensure_model_loaded = lambda: None
    poa._bytes_to_image = lambda b, m: object()
    poa.deskew_image = lambda img: (img, 0.0)
    poa.collapse_ratio = lambda raw: 0.0
    poa.run_inference = lambda img: (_KERN, 1.0)
    score = poa.score_pages_with_page_omr([(b"page1", "image/png")], start_measure=1)
finally:
    poa._ensure_model_loaded = orig_ensure
    poa._bytes_to_image = orig_decode
    poa.deskew_image = orig_deskew
    poa.run_inference = orig_infer
    poa.collapse_ratio = orig_ratio

check("page_omr produced a real canonical score with no top-level error",
      "no error", "error" not in score and bool(score.get("measures")), str(score)[:300])
check("page_omr's source tag is 'page_omr' (the shape worker.py's "
      "score_cache_matches_engine keys on)", "source=page_omr",
      score.get("source") == "page_omr", str(score.get("source")))

# ── Build a synthetic performance for this EXACT page_omr-sourced score ──
START, BPM_M, SPB = 1, 4, 0.5
evs = []
for m in score["measures"]:
    for n in m["notes"]:
        if n.get("is_rest"):
            continue
        ab = (m["number"] - START) * BPM_M + (n["beat"] - 1.0)
        t = ab * SPB
        evs.append({
            "time_sec": t, "end_sec": t + SPB, "sound_end": t + SPB,
            "held_sec": SPB, "pitches": [n["pitch"]],
            "midi": w.midi_from_name(n["pitch"]), "midi_raw": w.midi_from_name(n["pitch"]),
            "pitch_hz": 440.0, "cents_offset": 0, "cents_spread": 6,
            "confidence": 92, "loudness": "medium",
        })
# One deliberate intonation issue so compare_and_coach_claude has
# something real to turn into a flag, exactly like diagnose_coverage.py's
# own fixtures do for the Claude-vision path.
for e in evs[:2]:
    e["cents_offset"] = -34

END = max(m["number"] for m in score["measures"])
aligned = w.dtw_align_to_score(evs, score, START, BPM_M, end_measure=END)
check("DTW alignment (audio analysis) runs unchanged on a page_omr-sourced score",
      "some aligned events", len(aligned) > 0, f"aligned={len(aligned)}")

acc = {}
for ev in aligned:
    r = acc.setdefault(ev["measure"], {"start": ev["time_sec"], "end": ev["time_sec"]})
    r["start"] = min(r["start"], ev["time_sec"]); r["end"] = max(r["end"], ev["time_sec"])
items = sorted(acc.items())
ranges = [{"measure": m, "start": r["start"],
           "end": (items[i + 1][1]["start"] if i + 1 < len(items) else r["end"] + SPB)}
          for i, (m, r) in enumerate(items)]

EMPTY_GEMINI = {k: [] for k in (
    "rhythm_issues", "intonation_issues", "wrong_notes_cracks", "dynamics_issues",
    "tone_issues", "posture_issues", "technique_issues")}
flags = w.compare_and_coach_claude(
    score=score, aligned=aligned, alignment_ranges=ranges, tempo={"bpm": 120},
    piece_title="PageOMR Compatibility", composer="X", instrument="clarinet",
    gemini_assessment=dict(EMPTY_GEMINI), anthropic_api_key="fake-key",
    beats_per_measure=BPM_M, start_measure=START, end_measure=END,
    dtw_verified=True)
check("coaching (Claude flags/feedback) produces real output, unchanged contract, "
      "on a page_omr-sourced score", "some flags", len(flags) > 0, f"flags={len(flags)}")
if flags:
    f0 = flags[0]
    check("a produced flag has the exact same shape the frontend/DB contract expects",
          "has measure/title/body/confidence",
          all(k in f0 for k in ("measure", "title", "body", "confidence", "location_uncertain")),
          str(f0))

# ── score_practice_analysis: the OTHER half of the hybrid, same contract ──
insights = spa.analyze_score_for_practice(score)
check("analyze_score_for_practice runs unchanged on a page_omr-sourced score, "
      "no exception, no module-not-found (this task's own earlier hotfix)",
      "status=available", insights.get("status") == "available", str(insights))
check("insights carry the expected shape (status/targets/scope), same contract "
      "as the Claude-vision-sourced path", "has targets+scope",
      "targets" in insights and "scope" in insights, str(insights))

# ── report ──
width = max(len(r[0]) for r in ROWS) + 2
print("\n" + "=" * (width + 40))
print("PAGE-OMR / V1 HYBRID COMPATIBILITY".ljust(width) + "EXPECTED".ljust(20) + "RESULT")
print("=" * (width + 40))
bad = 0
for name, exp, ok, detail in ROWS:
    mark = "ok  " if ok else "MISS"
    if not ok:
        bad += 1
    print(f"{name.ljust(width)}{str(exp).ljust(20)}{mark}  {detail}")
print("=" * (width + 40))
print(f"{len(ROWS) - bad}/{len(ROWS)} checks passed")
sys.exit(1 if bad else 0)
