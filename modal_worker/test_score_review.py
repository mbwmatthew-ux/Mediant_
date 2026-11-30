#!/usr/bin/env python3
"""
MEDIANT -- Implement Score Verification Before Grading, Task 4 focused tests.

Covers (numbering matches the directive's Task 4 list):
  1. Accurate recognition -> pending review, renderable preview.
  2/3/5. The review-gate DECISION itself (approved/pending/rejected,
     engine-version invalidation) lives in TypeScript
     (_shared/score-review-gate.ts) and is verified there -- see
     score-review-gate.test.ts (real source of truth, Deno) and this
     session's scratchpad Node-equivalent harness (Deno isn't installed
     locally; same workaround this project already used for
     worker-routing.test.ts). Not duplicated here.
  4. "Verify once per unchanged cached score" falls out of score_cache's
     own existing content-hash key -- no new mechanism to test at the
     worker level.
  6. MusicXML/MXL bypasses OMR review (deterministic parse, auto-approved).
  7. A failed/unrenderable read never produces a preview to rubber-stamp.
  8. The new endpoint reuses the EXISTING PaidCallBudget cost guard (not
     an unguarded call) -- V1 grading/coaching/cost-guard/proxy-auth
     regressions are covered by re-running the full existing suites
     (test_analysis.py, test_cost_control.py, test_coverage_localization.py,
     test_proxy_auth_wiring.py) alongside this file, not duplicated here.

Needs REAL music21 (score_dict_to_musicxml's whole job) -- run with
/private/tmp/urmp_venv/bin/python3, same as test_coverage_localization.py.
No paid inference, no real network calls.

Run: /private/tmp/urmp_venv/bin/python3 modal_worker/test_score_review.py
"""
import sys, os, types, json, re
from unittest.mock import MagicMock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
for _n in ["modal", "torch", "torchcrepe", "librosa", "soundfile",
           "requests", "scipy", "scipy.signal", "pretty_midi", "mido", "httpx"]:
    sys.modules.setdefault(_n, MagicMock())
import numpy as np                                     # noqa: E402
sys.modules["numpy"] = np

# Fake page_omr_adapter -- torch isn't installed in this venv, and the real
# module's own top-level imports need it. The lazy `from page_omr_adapter
# import score_pages_with_page_omr` inside read_score_notes_for_review only
# needs this one function to exist; its real behavior is validated
# elsewhere (test_coverage_localization.py's kern_to_measures tests, this
# project's PAGE_OMR_*.md benchmark rounds) -- not re-tested here.
PAGE_OMR_CALLS = {"count": 0}
_page_omr_mod = types.ModuleType("page_omr_adapter")


def _fake_score_pages_with_page_omr(pages, start_measure):
    PAGE_OMR_CALLS["count"] += 1
    return {"source": "page_omr", "time_signature": None, "measures": [
        {"number": start_measure, "notes": [{"pitch": "D4", "is_rest": False, "beat": 1.0, "duration_beats": 1.0}]},
    ]}


_page_omr_mod.score_pages_with_page_omr = _fake_score_pages_with_page_omr
sys.modules["page_omr_adapter"] = _page_omr_mod


class _FakeMessages:
    def create(self, **kw):
        return types.SimpleNamespace(content=[types.SimpleNamespace(text="{}")])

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


# ── Fake GET client for score-page download (same pattern test_cost_control.py
# already uses for read_score_notes_for_reference_audio's identical GET usage). ──
class _FakeGetResponse:
    def __init__(self, content=b"fake-score-page-bytes", content_type="image/jpeg"):
        self.content = content
        self.headers = {"content-type": content_type}

    def raise_for_status(self):
        pass


class _FakeGetClient:
    def __init__(self, **kw): pass
    def __enter__(self): return self
    def __exit__(self, *a): return False
    def get(self, url, **kw): return _FakeGetResponse()


class _FailingGetClient:
    def __init__(self, **kw): pass
    def __enter__(self): return self
    def __exit__(self, *a): return False
    def get(self, url, **kw): raise RuntimeError("network down")


# ═══ score_dict_to_musicxml: direct fail-safe + real-render checks ═══

check("empty score (no measures) -> None, fails safe",
      "None", w.score_dict_to_musicxml({"measures": []}) is None)

check("all-empty measures (no note content at all) -> None, fails safe",
      "None", w.score_dict_to_musicxml({"measures": [
          {"number": 1, "notes": []}, {"number": 2, "notes": []}]}) is None)

check("malformed pitch string -> None, fails safe (does not raise)",
      "None", w.score_dict_to_musicxml({"measures": [{"number": 1, "notes": [
          {"pitch": "NOTANOTE", "is_rest": False, "beat": 0, "duration_beats": 1.0}]}]}) is None)

REAL_SCORE = {"measures": [
    {"number": 1, "notes": [
        {"pitch": "C4", "is_rest": False, "beat": 1.0, "duration_beats": 1.0},
        {"pitch": "E4", "is_rest": False, "beat": 2.0, "duration_beats": 1.0}]},
    {"number": 2, "notes": [
        {"pitch": None, "is_rest": True, "beat": 1.0, "duration_beats": 2.0}]},
]}
real_xml = w.score_dict_to_musicxml(REAL_SCORE)
check("a well-formed score renders to a real, non-empty MusicXML string",
      "non-empty str", isinstance(real_xml, str) and len(real_xml) > 200, str(type(real_xml)))
check("...and it's real MusicXML, not a stub", "<score-partwise", "<score-partwise" in (real_xml or ""))
check("...carries the recognized pitch content (C4 -> step C octave 4)",
      "step>C< and octave>4<", bool(re.search(r"<step>C</step>", real_xml or "")) and bool(re.search(r"<octave>4</octave>", real_xml or "")))
check("...renders the rest measure too", "<rest", "<rest" in (real_xml or ""))


# ═══ _preview_score: end-to-end dispatch + review-decision logic ═══

_orig_client = sys.modules["httpx"].Client
_orig_sniff = w.sniff_score_kind
_orig_parse_doc = w.parse_score_document
_orig_read_review = w.read_score_notes_for_review

try:
    # [6] MusicXML/MXL bypass: deterministic parse, auto-approved, but the
    # endpoint still returns a real renderable preview (not labeled
    # error-free -- that's the frontend's job via bypassReason).
    sys.modules["httpx"].Client = _FakeGetClient
    w.sniff_score_kind = lambda *a, **kw: "xml"
    w.parse_score_document = lambda *a, **kw: {**REAL_SCORE, "source": "music21"}
    resp = w._preview_score({"score_urls": ["http://fake/page1"], "instrument": "violin"})
    check("[6] MusicXML/MXL: review_status is auto-'approved' (bypass)",
          "approved", resp["review_status"] == "approved", str(resp.get("review_status")))
    check("[6] MusicXML/MXL: bypass_reason explains WHY, so the frontend can label it "
          "'not guaranteed error-free' rather than a verified badge",
          "musicxml_mxl", resp["bypass_reason"] == "musicxml_mxl", str(resp.get("bypass_reason")))
    check("[6] MusicXML/MXL: still renderable (real preview shown, just not gated on a human decision)",
          "renderable=True", resp["renderable"] is True)
    check("[6] MusicXML/MXL: engine_source reported as 'music21'",
          "music21", resp["engine_source"] == "music21", str(resp.get("engine_source")))
finally:
    w.parse_score_document = _orig_parse_doc

try:
    # [1] Accurate recognition via Claude vision: pending -- a human decision
    # is required, same as any other visual read. read_score_notes_for_review
    # itself is fully mocked here (engine selection is exercised separately,
    # below, against the real function), so this scenario's label describes
    # the mocked "source" it returns, not which engine the env var selects.
    sys.modules["httpx"].Client = _FakeGetClient
    w.sniff_score_kind = lambda *a, **kw: "visual"
    os.environ.pop("MEDIANT_SCORE_ENGINE", None)
    captured_budget = {}

    def _fake_review_reader(pages, start_measure, instrument, anthropic_api_key, budget=None):
        captured_budget["budget"] = budget
        return {**REAL_SCORE, "source": "claude_vision"}

    w.read_score_notes_for_review = _fake_review_reader
    resp = w._preview_score({"score_urls": ["http://fake/page1"], "instrument": "clarinet",
                              "anthropic_api_key": "fake-key"})
    check("[1] accurate visual recognition -> review_status='pending' (needs a human decision)",
          "pending", resp["review_status"] == "pending", str(resp.get("review_status")))
    check("[1] ...renderable preview is produced", "renderable=True", resp["renderable"] is True)
    check("[1] ...engine_source reflects the real read ('claude_vision')",
          "claude_vision", resp["engine_source"] == "claude_vision", str(resp.get("engine_source")))
    check("[8] the new endpoint reuses the EXISTING PaidCallBudget cost guard -- "
          "not an unguarded call (budget=None would mean 'no tracking at all')",
          "a real PaidCallBudget instance", isinstance(captured_budget.get("budget"), w.PaidCallBudget),
          str(type(captured_budget.get("budget"))))

    # Page-omr engine selection, via the one level below _preview_score
    # (read_score_notes_for_review itself) so this test doesn't depend on
    # a real torch install to exercise page_omr_adapter.
    w.read_score_notes_for_review = _orig_read_review
    os.environ["MEDIANT_SCORE_ENGINE"] = "page_omr"
    before = PAGE_OMR_CALLS["count"]
    result = w.read_score_notes_for_review([(b"fake-bytes", "image/jpeg")], 1, "violin", "fake-key")
    check("page_omr engine selection: MEDIANT_SCORE_ENGINE=page_omr routes to page-omr, not Claude",
          "page_omr", result.get("source") == "page_omr", str(result.get("source")))
    check("...and the page-omr adapter was actually invoked (not skipped)",
          "1 new call", PAGE_OMR_CALLS["count"] == before + 1,
          f"before={before} after={PAGE_OMR_CALLS['count']}")

    # Default (unset) engine selection -- "MEDIANT -- P0: Make First-Time
    # Sheet-Music Analysis Affordable" (2026-11-29): unset MEDIANT_SCORE_ENGINE
    # now means copista, not Claude vision. Faking score_pages_with_copista
    # directly (not copista_adapter.run_copista_page) since the real
    # copisteria CLI isn't installed in this test venv, same reasoning as
    # the page_omr fake above but one level deeper (score_pages_with_copista
    # itself lives in worker.py, not copista_adapter.py).
    os.environ.pop("MEDIANT_SCORE_ENGINE", None)
    COPISTA_CALLS = {"count": 0}
    _orig_score_pages_with_copista = w.score_pages_with_copista

    def _fake_score_pages_with_copista(pages, start_measure, instrument=""):
        COPISTA_CALLS["count"] += 1
        return {"source": "copista", "time_signature": None, "measures": [
            {"number": start_measure, "notes": [{"pitch": "E4", "is_rest": False, "beat": 1.0, "duration_beats": 1.0}]},
        ]}

    w.score_pages_with_copista = _fake_score_pages_with_copista
    try:
        result = w.read_score_notes_for_review([(b"fake-bytes", "image/jpeg")], 1, "cello", "fake-key")
        check("default engine selection: unset MEDIANT_SCORE_ENGINE now routes to copista, not Claude",
              "copista", result.get("source") == "copista", str(result.get("source")))
        check("...and the copista adapter was actually invoked (not skipped)",
              "1 new call", COPISTA_CALLS["count"] == 1, f"count={COPISTA_CALLS['count']}")
    finally:
        w.score_pages_with_copista = _orig_score_pages_with_copista

    # Explicit escape hatch back to Claude vision.
    os.environ["MEDIANT_SCORE_ENGINE"] = "claude_vision"
    captured_claude_call = {"count": 0}

    def _fake_read_score_notes_claude(*a, **kw):
        captured_claude_call["count"] += 1
        return {**REAL_SCORE, "source": "claude_vision"}

    _orig_read_score_notes_claude = w.read_score_notes_claude
    w.read_score_notes_claude = _fake_read_score_notes_claude
    try:
        result = w.read_score_notes_for_review([(b"fake-bytes", "image/jpeg")], 1, "cello", "fake-key")
        check("explicit escape hatch: MEDIANT_SCORE_ENGINE=claude_vision routes to Claude, not copista",
              "claude_vision", result.get("source") == "claude_vision", str(result.get("source")))
        check("...and read_score_notes_claude was actually invoked (not skipped)",
              "1 new call", captured_claude_call["count"] == 1, f"count={captured_claude_call['count']}")
    finally:
        w.read_score_notes_claude = _orig_read_score_notes_claude
finally:
    os.environ.pop("MEDIANT_SCORE_ENGINE", None)
    w.read_score_notes_for_review = _orig_read_review

try:
    # [7] Failed/incomplete read -> rejected, no misleading preview ever shown.
    sys.modules["httpx"].Client = _FakeGetClient
    w.sniff_score_kind = lambda *a, **kw: "visual"
    w.read_score_notes_for_review = lambda *a, **kw: {"measures": [], "error": "could not read the page"}
    resp = w._preview_score({"score_urls": ["http://fake/page1"], "instrument": "flute",
                              "anthropic_api_key": "fake-key"})
    check("[7] failed OMR read -> review_status='rejected' (auto, nothing for a human to confirm)",
          "rejected", resp["review_status"] == "rejected", str(resp.get("review_status")))
    check("[7] ...renderable=False -- never shows a preview for a failed read",
          "renderable=False", resp["renderable"] is False)
    check("[7] ...musicxml is None -- nothing to rubber-stamp",
          "None", resp["musicxml"] is None)
    check("[7] ...the real error reaches the caller", "could not read the page",
          resp.get("error") == "could not read the page", str(resp.get("error")))

    # Also: a read that returns measures but produces NO renderable MusicXML
    # (score_dict_to_musicxml's own fail-safe firing downstream of a
    # genuinely malformed recognition) must reject too, not show a blank/
    # broken preview.
    w.read_score_notes_for_review = lambda *a, **kw: {
        "source": "claude_vision",
        "measures": [{"number": 1, "notes": [
            {"pitch": "NOTANOTE", "is_rest": False, "beat": 0, "duration_beats": 1.0}]}]}
    resp2 = w._preview_score({"score_urls": ["http://fake/page1"], "instrument": "flute",
                               "anthropic_api_key": "fake-key"})
    check("[7] measures present but unrenderable (malformed recognition) -> still rejected, "
          "not a half-broken preview", "rejected", resp2["review_status"] == "rejected",
          str(resp2.get("review_status")))

    # Task 3 ("MEDIANT -- Score Review: Final Predeployment Corrections"):
    # a timeout/unexpected exception from the read itself (not just an
    # honest {"error": ...} return) must also fail safe -- rejected, no
    # crash leaking an opaque 500, and critically NO retry (call count
    # stays at exactly 1).
    read_calls = {"count": 0}

    def _raising_reader(*a, **kw):
        read_calls["count"] += 1
        raise TimeoutError("vision call timed out")

    w.read_score_notes_for_review = _raising_reader
    resp3 = w._preview_score({"score_urls": ["http://fake/page1"], "instrument": "flute",
                               "anthropic_api_key": "fake-key"})
    check("[Task3] an exception from the read (e.g. a timeout) fails safe -> rejected, no crash",
          "rejected", resp3["review_status"] == "rejected", str(resp3.get("review_status")))
    check("[Task3] ...renderable=False", "False", resp3["renderable"] is False)
    check("[Task3] ...no automatic retry -- exactly one attempt", "1 call", read_calls["count"] == 1,
          f"calls={read_calls['count']}")
finally:
    w.read_score_notes_for_review = _orig_read_review

try:
    # Download failure (no pages at all) -> clean rejection, not a crash.
    sys.modules["httpx"].Client = _FailingGetClient
    resp = w._preview_score({"score_urls": ["http://fake/page1"], "instrument": "flute"})
    check("download failure -> review_status='rejected', no crash",
          "rejected", resp["review_status"] == "rejected", str(resp))
    check("download failure -> renderable=False", "False", resp["renderable"] is False)
finally:
    sys.modules["httpx"].Client = _orig_client
    w.sniff_score_kind = _orig_sniff

check("missing score_urls -> clean rejection, not a crash",
      "rejected", w._preview_score({})["review_status"] == "rejected")

# ── report ──
width = max(len(r[0]) for r in ROWS) + 2
print("\n" + "=" * (width + 40))
print("SCORE REVIEW".ljust(width) + "EXPECTED".ljust(20) + "RESULT")
print("=" * (width + 40))
bad = 0
for name, exp, ok, detail in ROWS:
    mark = "ok  " if ok else "MISS"
    if not ok:
        bad += 1
    print(f"{name}\n  {str(exp).ljust(width)} {mark}  {detail}")
print("=" * (width + 40))
print(f"{len(ROWS) - bad}/{len(ROWS)} checks passed")
sys.exit(1 if bad else 0)
