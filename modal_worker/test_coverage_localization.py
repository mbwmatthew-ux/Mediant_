#!/usr/bin/env python3
"""
MEDIANT -- P0 Score Coverage and Localization Correction, Task 4 focused tests.

Verifies:
  1. 1/24 measure coverage cannot result in confident exact localization.
  2. Previously reliable alignment remains unaffected.
  3. Rejected timelines do not silently regain confidence through fallback.
  4. Meter changes are preserved when present in the raw source.
  5. Incomplete recognition cannot produce unsupported score-specific claims.
  6. V1 flags, V2 suggestions, Ask Coach, and the existing cost guard are
     untouched by this change (verified by re-running the full existing
     suites alongside this file, not duplicated here).

No paid inference, no network calls. Run with a Python that has music21
installed (e.g. /private/tmp/urmp_venv/bin/python3) for the kern test;
everything else needs only worker.py's own light local mocks.

Run: python3 modal_worker/test_coverage_localization.py
"""
import sys, os, types, json, re
from unittest.mock import MagicMock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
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

ROWS = []


def check(name, expect, ok, detail=""):
    ROWS.append((name, expect, ok, detail))


# ── Shared fixture: a 24-measure window, every measure playable (1 pitched
# note each), mirroring the real "Home Alone" fixture's m.9-32 window where
# page-omr under-read the passage and DTW matched only 1 of 24 measures. ──
START, END = 9, 32
SCORE_24 = {"measures": [
    {"number": m, "notes": [{"pitch": "C4", "beat": 1.0, "duration_beats": 1.0}]}
    for m in range(START, END + 1)
]}


def _ranges(covered_measures: list[int], span_sec: float = 1.0) -> list[dict]:
    return [{"measure": m, "start": i * span_sec, "end": (i + 1) * span_sec}
            for i, m in enumerate(covered_measures)]


# ── 1. 1/24 coverage cannot result in confident exact localization ────────
sparse_ranges = _ranges([20])  # only ONE of the 24 measures has any data
gaps = w._find_coverage_gaps(SCORE_24, sparse_ranges, START, END)
check("1/24 coverage: every playable measure in the window is flagged uncertain",
      "24 measures", gaps == list(range(START, END + 1)), f"got {len(gaps)} measures")

# ── 2. Previously reliable alignment remains unaffected ────────────────────
dense_ranges = _ranges(list(range(START, END + 1)))  # all 24 covered
gaps_dense = w._find_coverage_gaps(SCORE_24, dense_ranges, START, END)
check("full coverage: no coverage-gap measures flagged",
      "[]", gaps_dense == [], f"got {gaps_dense}")

mostly_dense_ranges = _ranges(list(range(START, START + 20)))  # 20/24 ≈ 83%
gaps_mostly = w._find_coverage_gaps(SCORE_24, mostly_dense_ranges, START, END)
check("83% coverage (above the 50% floor): no coverage-gap measures flagged",
      "[]", gaps_mostly == [], f"got {gaps_mostly}")

# ── Orthogonality: a single anomalously-long measure among otherwise
# well-covered neighbours is _find_alignment_anomalies's job, not this one's.
anomaly_ranges = _ranges(list(range(START, START + 8)))
anomaly_ranges[3]["end"] = anomaly_ranges[3]["start"] + 50.0  # one wild span
anomalous = w._find_alignment_anomalies(anomaly_ranges, 120.0, 4)
gaps_on_anomaly = w._find_coverage_gaps(SCORE_24, anomaly_ranges, START, START + 7)
check("span-anomaly case still caught by the pre-existing anomaly check",
      "non-empty", len(anomalous) > 0, f"anomalous={anomalous}")
check("span-anomaly case (8/8 covered) is NOT a coverage gap -- the two checks are independent",
      "[]", gaps_on_anomaly == [], f"got {gaps_on_anomaly}")

# ── assess_quality wires both into one unreliable_measures list + a
# distinct, honest caveat message for the coverage case. ──
raw_events = [{"time_sec": float(i)} for i in range(10)]
aligned = [{"measure": 20, "time_sec": float(i)} for i in range(10)]
quality = w.assess_quality(
    SCORE_24, raw_events, aligned, sparse_ranges,
    pages_read=1, pages_total=1, tempo_bpm=120.0, beats_per_measure=4,
    start_measure=START, end_measure=END,
)
cov = quality["coverage"]
check("assess_quality: unreliable_measures covers the whole sparse window",
      "24 measures", sorted(cov["unreliable_measures"]) == list(range(START, END + 1)),
      f"got {len(cov['unreliable_measures'])}")
check("assess_quality: caveat text names the coverage gap, not a false 'implausible span' claim",
      "coverage caveat present",
      any("independently confirmed" in c for c in cov["caveats"]), str(cov["caveats"]))

# ── Backward compatibility: omitting start_measure/end_measure (as every
# pre-existing caller in test_analysis.py does) must behave exactly as
# before -- no coverage-gap measures, since there's no window to judge. ──
quality_no_window = w.assess_quality(
    SCORE_24, raw_events, aligned, sparse_ranges,
    pages_read=1, pages_total=1, tempo_bpm=120.0, beats_per_measure=4,
)
check("omitting start_measure/end_measure preserves old behavior (no new false positives)",
      "[]", quality_no_window["coverage"]["unreliable_measures"] == [],
      f"got {quality_no_window['coverage']['unreliable_measures']}")

# ── 3 & 5. End-to-end: sparse-coverage measures get location_uncertain=True
# and reduced confidence in the ACTUAL flags compare_and_coach_claude
# produces -- not just in the intermediate quality dict -- and this holds
# even though compare_and_coach_claude's own _timeline() will have silently
# built an even-distribution fallback for this exact data (rejected tiers
# must not quietly regain confidence through that fallback). ──
EMPTY_GEMINI = {k: [] for k in (
    "rhythm_issues", "intonation_issues", "wrong_notes_cracks", "dynamics_issues",
    "tone_issues", "posture_issues", "technique_issues")}
# A real, concrete issue for compare_and_coach_claude to turn into a flag --
# without this, the fixture has nothing flaggable from CREPE OR Gemini and
# "0 flags" would be a fixture artifact, not evidence either way.
GEMINI_WITH_ISSUE = {**EMPTY_GEMINI, "posture_issues": [
    {"measure": 20, "time": "0:05", "description": "shoulders tense"}]}
flags = w.compare_and_coach_claude(
    score=SCORE_24, aligned=aligned, alignment_ranges=sparse_ranges,
    tempo={"bpm": 120}, piece_title="Coverage Test", composer="X", instrument="clarinet",
    gemini_assessment=dict(GEMINI_WITH_ISSUE), anthropic_api_key="fake-key",
    beats_per_measure=4, start_measure=START, end_measure=END,
    dtw_verified=True, unreliable_measures=cov["unreliable_measures"],
)
check("compare_and_coach_claude produced flags despite sparse coverage (observations preserved)",
      "some flags", len(flags) > 0, f"flags={len(flags)}")
if flags:
    all_uncertain = all(f.get("location_uncertain") is True for f in flags)
    all_reduced_conf = all(f.get("confidence", 100) <= 60 for f in flags)
    check("every flag in the sparse window is marked location_uncertain",
          "True for all", all_uncertain, str([f.get("location_uncertain") for f in flags]))
    check("every flag in the sparse window carries reduced confidence (<=60), not full confidence",
          "<=60 for all", all_reduced_conf, str([f.get("confidence") for f in flags]))

# Control: the SAME call shape, but with full coverage, should NOT hedge --
# proving the hedge is driven by the coverage data, not by this code path
# unconditionally hedging everything.
flags_good = w.compare_and_coach_claude(
    score=SCORE_24, aligned=aligned, alignment_ranges=sparse_ranges,
    tempo={"bpm": 120}, piece_title="Coverage Control", composer="X", instrument="clarinet",
    gemini_assessment=dict(GEMINI_WITH_ISSUE), anthropic_api_key="fake-key",
    beats_per_measure=4, start_measure=START, end_measure=END,
    dtw_verified=True, unreliable_measures=[],  # as if assess_quality found full coverage
)
if flags_good:
    none_uncertain = all(f.get("location_uncertain") is False for f in flags_good)
    check("control (unreliable_measures=[]): flags are NOT hedged -- confirms the hedge is data-driven",
          "False for all", none_uncertain, str([f.get("location_uncertain") for f in flags_good]))

# ── 4. Meter changes are preserved when present in the raw source ─────────
# Demonstrates kern_to_measures (page_omr_adapter's conversion layer) is NOT
# the source of the missing notes in the real fixture: given well-formed
# **kern with a genuine *M2/4 -> *M4/4 change, it produces one Measure per
# real barline with the correct note COUNT per measure (2 then 4), not a
# fixed assumption. The real fixture's raw kern output was never persisted
# (see Task 2 report) so this is the strongest available evidence: the
# conversion layer is innocent on equivalent well-formed input.
try:
    import page_omr_adapter as poa
    METER_CHANGE_KERN = (
        "**kern\n*staff1\n*clefG2\n*k[]\n*M2/4\n=1\n4c\n4e\n=2\n4g\n4cc\n"
        "*M4/4\n=3\n4c\n4e\n4g\n4cc\n=4\n4b\n4g\n4e\n4c\n*-\n"
    )
    measures, err = poa.kern_to_measures(METER_CHANGE_KERN)
    check("kern_to_measures: no parse error on a genuine meter change",
          "no error", err is None, str(err))
    check("kern_to_measures: produces one Measure per real barline (4), not fewer",
          "4 measures", len(measures) == 4, f"got {len(measures)}")
    if len(measures) == 4:
        counts = [len(m["notes"]) for m in measures]
        check("kern_to_measures: note count reflects the ACTUAL meter per measure (2,2,4,4), "
              "not a fixed assumption carried over from before the change",
              "[2, 2, 4, 4]", counts == [2, 2, 4, 4], f"got {counts}")
except ModuleNotFoundError as e:
    check("kern_to_measures meter-change test", "music21 available",
          False, f"SKIPPED -- {e}. Run with /private/tmp/urmp_venv/bin/python3")

# ── report ──
width = max(len(r[0]) for r in ROWS) + 2
print("\n" + "=" * (width + 40))
print("COVERAGE & LOCALIZATION CORRECTION".ljust(width) + "EXPECTED".ljust(20) + "RESULT")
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
