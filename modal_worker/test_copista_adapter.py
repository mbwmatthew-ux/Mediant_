"""
Ground-truth tests for modal_worker/copista_adapter.py and worker.py's
score_pages_with_copista — the EXPERIMENTAL copista-28m/copisteria
alternate score-reading engine (see "MEDIANT — Integrate Copista into the
Existing Pipeline").

Run:  python3 modal_worker/test_copista_adapter.py

Does NOT load the real copista-28m model/isolated venv (that only exists
inside a real Modal build — see the comparison round's report and
copista_adapter.py's own docstring for where it was validated). Tests here
cover the pure-Python logic this module and its worker.py integration own:
the venv-missing fail-closed path, per-page MusicXML→canonical-shape
conversion via the REAL parse_musicxml (reused, not reimplemented),
cross-page renumbering, source-field override, and partial/total-failure
error shapes — driven by monkeypatching copista_adapter.run_copista_page
rather than running real inference, same approach
test_page_omr_adapter.py takes for the page-omr engine.

Only `modal` is stubbed (worker.py's one true top-level import beyond the
stdlib — everything else worker.py needs, including music21, is imported
lazily inside functions). music21 itself is left as the REAL package
(unlike test_analysis.py's heavier stub block, which stubs it
unconditionally for its own unrelated reasons) — score_pages_with_copista
exists specifically to reuse parse_musicxml's real MusicXML parsing, so a
mocked music21 would make these tests assert nothing real.
"""
import sys
import os
import types
from unittest.mock import MagicMock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

sys.modules.setdefault("modal", MagicMock())

import importlib.util  # noqa: E402
_spec = importlib.util.spec_from_file_location(
    "worker", os.path.join(os.path.dirname(os.path.abspath(__file__)), "worker.py"))
w = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(w)

import copista_adapter as ca  # noqa: E402

RESULTS = []


def check(desc, condition, detail=""):
    RESULTS.append((desc, bool(condition), detail))
    status = "PASS" if condition else "FAIL"
    print(f"  {status}  {desc}" + (f"   {detail}" if detail and not condition else ""))


def _musicxml_bytes(pitches, key_sharps=0, time_sig="4/4"):
    """Builds a real, valid MusicXML document (via music21) with one
    measure containing one quarter note per pitch — a real fixture, not a
    hand-rolled string, so parse_musicxml exercises its actual parsing
    logic (key/time-signature extraction, note/pitch extraction) rather
    than a shape this test merely assumes."""
    import music21 as m21
    import tempfile

    s = m21.stream.Score()
    p = m21.stream.Part()
    m = m21.stream.Measure(number=1)
    m.insert(0, m21.meter.TimeSignature(time_sig))
    m.insert(0, m21.key.KeySignature(key_sharps))
    for pitch in pitches:
        m.append(m21.note.Note(pitch, quarterLength=1.0))
    p.append(m)
    s.append(p)
    with tempfile.NamedTemporaryFile(suffix=".musicxml", delete=False) as f:
        path = f.name
    s.write("musicxml", fp=path)
    with open(path, "rb") as f:
        data = f.read()
    os.unlink(path)
    return data


def _musicxml_bytes_multi_measure(measures_pitches, key_sharps=0, time_sigs=None):
    """Like _musicxml_bytes but for several measures, each a list of pitches
    (one quarter note per pitch). ``time_sigs``: optional {measure_index
    (0-based): "N/D"} to insert a real mid-piece meter change — used to
    prove the overflow check reads the signature IN EFFECT for each
    measure, not just the piece's opening one."""
    import music21 as m21
    import tempfile

    time_sigs = time_sigs or {0: "4/4"}
    s = m21.stream.Score()
    p = m21.stream.Part()
    for i, pitches in enumerate(measures_pitches):
        m = m21.stream.Measure(number=i + 1)
        if i in time_sigs:
            m.insert(0, m21.meter.TimeSignature(time_sigs[i]))
        if i == 0:
            m.insert(0, m21.key.KeySignature(key_sharps))
        for pitch in pitches:
            m.append(m21.note.Note(pitch, quarterLength=1.0))
        p.append(m)
    s.append(p)
    with tempfile.NamedTemporaryFile(suffix=".musicxml", delete=False) as f:
        path = f.name
    s.write("musicxml", fp=path)
    with open(path, "rb") as f:
        data = f.read()
    os.unlink(path)
    return data


def _seq_notes(durations):
    """Sequential (non-overlapping) notes: each starts where the last one
    ended — the real shape of ordinary melodic content AND of a genuine
    barline-merge (the next real measure's notes appended after this one's,
    not simultaneous with it)."""
    notes = []
    offset = 0.0
    for d in durations:
        notes.append({"offset": offset, "duration_beats": d})
        offset += d
    return notes


def test_measure_overflows_time_signature_catches_real_confirmed_merges():
    print("\n[6] _measure_overflows_time_signature: unit tests against the ACTUAL "
          "confirmed merge shapes from the real cello and trumpet fixtures in "
          "\"MEDIANT -- Fix Copista's Measure-Boundary Errors\" (two real measures' "
          "worth of notes landing in one MusicXML <measure>), plus the cases it "
          "must deliberately NOT flag — including the simultaneous-voices audit "
          "from \"MEDIANT -- Improve Copista's Measure Recognition\".")
    overflowing_4_4 = {"time_signature": "4/4", "notes": _seq_notes([1.0] * 9)}  # 9 sequential beats in 4/4
    check("9 sequential beats in a 4/4 measure is flagged (real cello-shape merge)",
          w._measure_overflows_time_signature(overflowing_4_4) is True)

    overflowing_3_4 = {"time_signature": "3/4", "notes": _seq_notes([3.0, 3.0])}  # 6 sequential beats in 3/4
    check("6 sequential beats in a 3/4 measure is flagged (real trumpet-shape merge)",
          w._measure_overflows_time_signature(overflowing_3_4) is True)

    normal_4_4 = {"time_signature": "4/4", "notes": _seq_notes([1.0] * 4)}
    check("exactly 4 sequential beats in a 4/4 measure is NOT flagged",
          w._measure_overflows_time_signature(normal_4_4) is False)

    pickup = {"time_signature": "4/4", "notes": _seq_notes([1.0])}
    check("a short pickup/anacrusis measure (1 beat in 4/4) is NOT flagged — "
          "the check is one-sided, short is never a defect",
          w._measure_overflows_time_signature(pickup) is False)

    no_ts = {"time_signature": None, "notes": _seq_notes([99.0])}
    check("a measure with no parseable time signature is NOT flagged — nothing to check against",
          w._measure_overflows_time_signature(no_ts) is False)

    legit_6_8 = {"time_signature": "6/8", "notes": _seq_notes([0.5] * 6)}  # 3.0 beats = 6/8's real capacity
    check("a full, correctly-notated 6/8 measure is NOT flagged",
          w._measure_overflows_time_signature(legit_6_8) is False)

    # Simultaneous-voices audit (requested in "MEDIANT -- Improve Copista's
    # Measure Recognition"): a plain sum of durations would double- or
    # triple-count simultaneous content and false-flag it as a merge. A
    # span measurement (latest end minus earliest start) must not.
    three_note_chord = {"time_signature": "4/4",
                         "notes": [{"offset": 0.0, "duration_beats": 4.0},
                                   {"offset": 0.0, "duration_beats": 4.0},
                                   {"offset": 0.0, "duration_beats": 4.0}]}
    check("a 3-note chord sustained the full measure is NOT flagged "
          "(same offset, same span — not 3x the duration)",
          w._measure_overflows_time_signature(three_note_chord) is False)

    two_full_measure_voices = {
        "time_signature": "4/4",
        "notes": _seq_notes([1.0, 1.0, 1.0, 1.0]) + _seq_notes([2.0, 2.0])}
    check("two independent voices each spanning one full 4/4 measure is NOT "
          "flagged (overlapping time, not sequential — a naive sum would "
          "see 8 beats and wrongly call it a merge)",
          w._measure_overflows_time_signature(two_full_measure_voices) is False)

    second_voice_runs_long = {
        "time_signature": "4/4",
        "notes": _seq_notes([1.0, 1.0, 1.0, 1.0]) +
                 [{"offset": 0.0, "duration_beats": 9.0}]}
    check("a voice that ITSELF spans 9 beats in a 4/4 measure is still "
          "flagged even alongside a normal 4-beat voice — the span is the "
          "longest-reaching content, not an average",
          w._measure_overflows_time_signature(second_voice_runs_long) is True)


def test_score_pages_with_copista_accepts_real_mid_piece_meter_change():
    print("\n[7] score_pages_with_copista: a page with a REAL mid-piece time "
          "signature change (confirmed on the actual Home Alone fixture — see "
          "copista_adapter.py's docstring) must be accepted, not flagged as a "
          "merge, because the overflow check reads the signature in effect for "
          "each measure rather than assuming the piece's opening one throughout.")
    xml = _musicxml_bytes_multi_measure(
        [["C4", "D4"], ["E4", "F4", "G4", "A4"]],
        time_sigs={0: "2/4", 1: "4/4"})
    ca.run_copista_page = lambda page_bytes, mime: (xml, None)

    res = w.score_pages_with_copista([(b"page", "image/png")], start_measure=1)
    check("no error — the real meter change is not mistaken for a merge",
          not res.get("error"), res.get("error"))
    check("both measures present", len(res.get("measures", [])) == 2, res.get("measures"))


def test_score_pages_with_copista_rejects_a_merged_measure():
    print("\n[8] score_pages_with_copista: a page whose MusicXML contains an "
          "impossible measure (two real measures' worth of notes merged into "
          "one <measure>, copista's confirmed barline-detection failure) must "
          "be treated as a failed read — never silently passed through to "
          "DTW grading as if it were ordinary content.")
    # 8 quarter notes (exactly 2x capacity, matching the real confirmed
    # trumpet merge's ratio) in a single declared-4/4 measure: two real
    # measures' worth of material landing in one <measure>.
    xml = _musicxml_bytes_multi_measure(
        [["C4", "D4", "E4", "F4", "G4", "A4", "B4", "C5"]],
        time_sigs={0: "4/4"})
    ca.run_copista_page = lambda page_bytes, mime: (xml, None)

    res = w.score_pages_with_copista([(b"page", "image/png")], start_measure=1)
    check("the page is treated as failed, not silently accepted",
          res.get("measures") == [], res.get("measures"))
    check("error names the real reason (exceeds time signature capacity)",
          "exceed" in (res.get("error") or ""), res.get("error"))
    check("source is NOT set — a rejected page is never attributed to copista",
          "source" not in res)


def test_run_copista_page_fails_closed_when_venv_missing():
    print("\n[1] run_copista_page: when the isolated copista venv doesn't exist "
          "(the normal case for any image NOT built with MEDIANT_BUILD_SCORE_ENGINE "
          "set — i.e. every default production image), it fails closed with a "
          "clear error rather than crashing or silently falling through to "
          "another engine's output.")
    musicxml, err = ca.run_copista_page(b"not a real image", "image/png")
    check("returns None for musicxml", musicxml is None)
    check("returns a non-empty error message", bool(err))
    check("error names the missing venv path", ca._COPISTERIA_PYTHON in (err or ""))


def test_score_pages_with_copista_single_page():
    print("\n[2] score_pages_with_copista: a single successful page is parsed "
          "via the REAL parse_musicxml, renumbered from start_measure, and "
          "its source is overridden to 'copista' (parse_musicxml itself "
          "always sets 'music21', which would be wrong here and would also "
          "collide with score_cache_matches_engine's/is_vision_sourced_score's "
          "own source checks).")
    xml = _musicxml_bytes(["C4", "D4", "E4"], key_sharps=2, time_sig="3/4")
    ca.run_copista_page = lambda page_bytes, mime: (xml, None)

    res = w.score_pages_with_copista([(b"fake-page-bytes", "image/png")], start_measure=5)
    check("no error", not res.get("error"), res.get("error"))
    check("source is 'copista', not parse_musicxml's default 'music21'",
          res.get("source") == "copista", res.get("source"))
    check("exactly one measure", len(res.get("measures", [])) == 1, len(res.get("measures", [])))
    check("measure renumbered to start_measure (5), not the page's own internal number (1)",
          res["measures"][0]["number"] == 5, res["measures"][0].get("number"))
    check("time_signature extracted via the real parse_musicxml",
          res.get("time_signature") == "3/4", res.get("time_signature"))
    check("three real notes present, correct pitches",
          [n["pitch"] for n in res["measures"][0]["notes"]] == ["C4", "D4", "E4"],
          [n["pitch"] for n in res["measures"][0]["notes"]])


def test_score_pages_with_copista_multi_page_renumbers_sequentially():
    print("\n[3] score_pages_with_copista: two pages, each copista reads in "
          "isolation (so each page's own MusicXML independently numbers its "
          "one measure '1') — must concatenate into continuously, "
          "sequentially renumbered measures starting from start_measure, "
          "exactly like score_pages_with_page_omr's own multi-page contract.")
    xml_a = _musicxml_bytes(["C4"])
    xml_b = _musicxml_bytes(["D4"])
    calls = iter([xml_a, xml_b])
    ca.run_copista_page = lambda page_bytes, mime: (next(calls), None)

    res = w.score_pages_with_copista(
        [(b"page-a", "image/png"), (b"page-b", "image/png")], start_measure=10)
    check("no error", not res.get("error"))
    check("two measures total", len(res["measures"]) == 2, len(res["measures"]))
    check("measures numbered 10, 11 (not 1, 1 from each page's own numbering)",
          [m["number"] for m in res["measures"]] == [10, 11],
          [m["number"] for m in res["measures"]])
    check("page field set correctly for each measure",
          [m.get("page") for m in res["measures"]] == [1, 2],
          [m.get("page") for m in res["measures"]])


def test_score_pages_with_copista_partial_failure():
    print("\n[4] score_pages_with_copista: one page fails, one succeeds — the "
          "good page's measures must survive (not discarded wholesale), the "
          "failure must be named by page number in partial_error/failed_pages, "
          "and nothing must silently substitute a different engine's output "
          "for the failed page.")
    xml_ok = _musicxml_bytes(["G4"])
    calls = iter([(None, "copista exited 1: some real failure"), (xml_ok, None)])
    ca.run_copista_page = lambda page_bytes, mime: next(calls)

    res = w.score_pages_with_copista(
        [(b"page-a", "image/png"), (b"page-b", "image/png")], start_measure=1)
    check("no top-level error (at least one page succeeded)", not res.get("error"))
    check("partial_error present and names page 1", "page 1" in (res.get("partial_error") or ""))
    check("failed_pages names page 1 specifically", res.get("failed_pages") == [1], res.get("failed_pages"))
    check("the surviving page's measure is kept, renumbered from start_measure",
          len(res["measures"]) == 1 and res["measures"][0]["number"] == 1,
          res.get("measures"))
    check("surviving measure's pitch is the real one from the succeeding page",
          res["measures"][0]["notes"][0]["pitch"] == "G4")


def test_score_pages_with_copista_total_failure():
    print("\n[5] score_pages_with_copista: every page fails — must return the "
          "same structured-error shape score_pages_with_page_omr uses "
          "('error' set, 'measures': [], 'failed_pages' populated), never "
          "raise, and never report success.")
    ca.run_copista_page = lambda page_bytes, mime: (None, "copista timed out after 180s")

    res = w.score_pages_with_copista([(b"page-a", "image/png")], start_measure=1)
    check("measures is empty", res.get("measures") == [])
    check("error is set and names the real failure", "timed out" in (res.get("error") or ""))
    check("failed_pages names page 1", res.get("failed_pages") == [1])
    check("source is NOT set on a total failure (matches score_pages_with_page_omr's "
          "own convention — a failed read is never attributed to the engine that "
          "failed to produce it)",
          "source" not in res)


if __name__ == "__main__":
    test_run_copista_page_fails_closed_when_venv_missing()
    test_score_pages_with_copista_single_page()
    test_score_pages_with_copista_multi_page_renumbers_sequentially()
    test_score_pages_with_copista_partial_failure()
    test_score_pages_with_copista_total_failure()
    test_measure_overflows_time_signature_catches_real_confirmed_merges()
    test_score_pages_with_copista_accepts_real_mid_piece_meter_change()
    test_score_pages_with_copista_rejects_a_merged_measure()

    print("\n" + "=" * 70)
    passed = sum(1 for _, ok, _ in RESULTS if ok)
    print(f"{passed}/{len(RESULTS)} checks passed")
    for desc, ok, detail in RESULTS:
        if not ok:
            print(f"  FAILED: {desc}  {detail}")
    print("=" * 70)
    sys.exit(0 if passed == len(RESULTS) else 1)
