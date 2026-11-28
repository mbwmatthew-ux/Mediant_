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

    print("\n" + "=" * 70)
    passed = sum(1 for _, ok, _ in RESULTS if ok)
    print(f"{passed}/{len(RESULTS)} checks passed")
    for desc, ok, detail in RESULTS:
        if not ok:
            print(f"  FAILED: {desc}  {detail}")
    print("=" * 70)
    sys.exit(0 if passed == len(RESULTS) else 1)
