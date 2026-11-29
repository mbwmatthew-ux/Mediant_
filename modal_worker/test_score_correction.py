"""
Tests for worker.py's score-correction endpoint (_validate_correction_measures,
_render_score_correction) — see "MEDIANT — Make Sheet-Music Corrections
Possible". Pure-Python, offline: no Modal, no network, no paid inference.

Includes three tests that directly replay this session's own documented
recognition failures (Home Alone's undercounted multimeasure rest, the
cello's merged measure, the trumpet's merged tied-F5 measure) as EXPLICIT
user-submitted corrections, proving the correction path can actually
repair them when a user supplies the real values by hand — never by
having the endpoint guess or fill in anything itself.

Run:  python3 modal_worker/test_score_correction.py
"""
import sys
import os
from unittest.mock import MagicMock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

sys.modules.setdefault("modal", MagicMock())

import importlib.util  # noqa: E402
_spec = importlib.util.spec_from_file_location(
    "worker", os.path.join(os.path.dirname(os.path.abspath(__file__)), "worker.py"))
w = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(w)

RESULTS = []


def check(desc, condition, detail=""):
    RESULTS.append((desc, bool(condition), detail))
    status = "PASS" if condition else "FAIL"
    print(f"  {status}  {desc}" + (f"   {detail}" if detail and not condition else ""))


def _note(pitch=None, duration_beats=1.0, is_rest=False):
    return {"pitch": pitch, "duration_beats": duration_beats, "is_rest": is_rest}


def test_validate_rejects_malformed_shapes():
    check("rejects non-list measures", w._validate_correction_measures("not a list") is not None)
    check("rejects empty list", w._validate_correction_measures([]) is not None)
    check("rejects a measure without a positive int number",
          w._validate_correction_measures([{"number": 0, "notes": []}]) is not None)
    check("rejects a measure whose notes isn't a list",
          w._validate_correction_measures([{"number": 1, "notes": "nope"}]) is not None)
    check("rejects a note with non-numeric duration",
          w._validate_correction_measures(
              [{"number": 1, "notes": [{"pitch": "C4", "duration_beats": "four"}]}]) is not None)
    check("rejects a note with zero duration",
          w._validate_correction_measures(
              [{"number": 1, "notes": [{"pitch": "C4", "duration_beats": 0}]}]) is not None)
    check("rejects a note with an absurd duration past the cap",
          w._validate_correction_measures(
              [{"number": 1, "notes": [{"pitch": "C4", "duration_beats": 999}]}]) is not None)
    check("rejects a non-rest note with no pitch (never silently treated as a rest)",
          w._validate_correction_measures(
              [{"number": 1, "notes": [{"duration_beats": 1.0, "is_rest": False}]}]) is not None)
    check("too many measures is rejected",
          w._validate_correction_measures(
              [{"number": i, "notes": []} for i in range(1, w._MAX_CORRECTION_MEASURES + 2)]) is not None)


def test_validate_accepts_well_formed_correction():
    measures = [
        {"number": 1, "notes": [_note("C4", 1.0), _note(None, 1.0, is_rest=True)]},
        {"number": 2, "notes": [_note("D4", 2.0)]},
    ]
    check("a well-formed correction passes validation",
          w._validate_correction_measures(measures) is None)


def test_render_score_correction_rejects_invalid_pitch_without_fabricating():
    """An unparseable pitch must come back as an error, not a silently
    substituted/guessed note — the endpoint never fabricates content."""
    measures = [{"number": 1, "notes": [_note("Z9", 1.0)]}]
    result = w._render_score_correction({"measures": measures})
    check("an unparseable pitch name is refused, not silently fixed",
          "error" in result and "musicxml" not in result)


def test_render_score_correction_renders_a_well_formed_edit():
    measures = [
        {"number": 1, "notes": [_note("C4", 2.0), _note("E4", 2.0)]},
        {"number": 2, "notes": [_note(None, 4.0, is_rest=True)]},
    ]
    result = w._render_score_correction({"measures": measures})
    check("a well-formed 2-measure correction renders successfully",
          "musicxml" in result and result.get("measure_count") == 2, detail=str(result.get("error")))
    check("the rendered MusicXML actually contains both measure numbers",
          'number="1"' in result["musicxml"] and 'number="2"' in result["musicxml"])


def test_render_score_correction_repairs_home_alone_omitted_rest():
    """Replays this session's own documented Home Alone finding (see
    copista_adapter.py's module docstring): the engine's raw MusicXML
    represented a real printed 8-measure rest using only 2 <measure>
    elements, with no metadata anywhere to recover the true count — a
    genuine, unfixable-by-inference gap. A user who can see the real
    printed page, however, knows the true count and can submit it
    directly; this proves that explicit correction repairs exactly the
    class of error no automatic heuristic could."""
    measures = [{"number": n, "notes": [_note(None, 2.0, is_rest=True)]} for n in range(9, 17)]
    result = w._render_score_correction({"measures": measures})
    check("the real 8-measure rest (user-supplied, not inferred) renders as 8 measures",
          result.get("measure_count") == 8, detail=str(result.get("error")))


def test_render_score_correction_repairs_cello_merged_measure():
    """Replays the cello fixture's confirmed merge (measure 12 in the raw
    read summed ~9 beats of 4/4 material — several real measures fused
    into one). A user correction splits it back into the real measures
    with the actual recognized pitches (from this session's verified
    cello_system_crops results), each a clean 4.00-beat 4/4 measure."""
    real_measure_12 = [
        "D3", "C#4", "B3", "C#4", "D4", "B3", "A3", "G#3",
        "F#3", "C#4", "B3", "B3", "C#4", "A3", "G#3", "F#3",
    ]
    real_measure_13 = [
        "C#3", "D4", "B3", "C#4", "D4", "B3", "A3", "G#3",
        "E3", "A3", "B3", "C#4", "D4", "B3", "A3", "G#3",
    ]
    measures = [
        {"number": 12, "notes": [_note(p, 0.25) for p in real_measure_12]},
        {"number": 13, "notes": [_note(p, 0.25) for p in real_measure_13]},
    ]
    result = w._render_score_correction({"measures": measures})
    check("the cello's merged measure 12 is repaired into two clean measures",
          result.get("measure_count") == 2, detail=str(result.get("error")))


def test_render_score_correction_repairs_trumpet_merged_tied_f5():
    """Replays the trumpet fixture's confirmed merge (the tied-F5 figure
    is at least 4 real 3/4 measures, independently re-confirmed against
    the photo — see copista_adapter.py's module docstring — but the
    engine's raw read fused the first two into one 6-beat measure). A
    user correction submits the real 4 separate measures directly."""
    measures = [{"number": n, "notes": [_note("F5", 3.0)]} for n in range(1, 5)]
    result = w._render_score_correction({"measures": measures})
    check("the trumpet's merged tied-F5 region is repaired into 4 clean measures",
          result.get("measure_count") == 4, detail=str(result.get("error")))


if __name__ == "__main__":
    test_validate_rejects_malformed_shapes()
    test_validate_accepts_well_formed_correction()
    test_render_score_correction_rejects_invalid_pitch_without_fabricating()
    test_render_score_correction_renders_a_well_formed_edit()
    test_render_score_correction_repairs_home_alone_omitted_rest()
    test_render_score_correction_repairs_cello_merged_measure()
    test_render_score_correction_repairs_trumpet_merged_tied_f5()

    print("\n" + "=" * 70)
    passed = sum(1 for _, ok, _ in RESULTS if ok)
    print(f"{passed}/{len(RESULTS)} checks passed")
    for desc, ok, detail in RESULTS:
        if not ok:
            print(f"  FAILED: {desc}  {detail}")
    print("=" * 70)
    sys.exit(0 if passed == len(RESULTS) else 1)
