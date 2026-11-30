#!/usr/bin/env python3
"""
Zero-cost verification for the P0 cost-control fix (2026-11-26) and its
same-day hardening pass (real token counting instead of padded estimates,
$0.25 as the enforced owner-test budget instead of the $3.50 default).

Reproduces the real incident's shape -- a batch of pending
resolve_measure_disagreement calls, each a real Claude call in production --
without ever making a network call, paid OR free: every reservation call
site now counts tokens via each provider's own count_tokens/:countTokens
endpoint BEFORE the real generation request, so this file fakes those
counting endpoints too (not just the generation ones) and asserts on call
counts to prove no network call of either kind escapes the budget gate.

Run: python3 modal_worker/test_cost_control.py
"""
import sys, os, types, json, re, threading
import json as json_module  # alias for use inside fake methods whose own kwarg is named `json`
from unittest.mock import MagicMock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
for _n in ["modal", "torch", "torchcrepe", "librosa", "soundfile", "music21",
           "requests", "scipy", "scipy.signal", "pretty_midi", "mido"]:
    sys.modules.setdefault(_n, MagicMock())
import numpy as np                                     # noqa: E402
sys.modules["numpy"] = np

# Fake Anthropic client: supports .messages.count_tokens (the new real-count
# reservation path), .messages.create (compare_and_coach_claude's coaching
# call) and .messages.stream (the score-batch / resolution calls). Counting
# and generation are tracked separately so a test can assert "a count
# happened but the real call did not" -- exactly the fail-closed and
# budget-exhausted paths this file exists to verify.
CALL_COUNT = {"create": 0, "stream": 0, "count_tokens": 0}
STREAM_USAGE = {"input_tokens": 1000, "output_tokens": 500}  # fixed per fake call
COUNT_TOKENS_CONFIG = {"input_tokens": 1200, "should_fail": False}
CREATE_RESPONSE_CONFIG = {"truncate_after_entries": None, "output_tokens": 500}
LAST_CREATE_MODEL = {"model": None}  # records which model .create() was actually called with


class _FakeTokenCount:
    def __init__(self, input_tokens):
        self.input_tokens = input_tokens


class _FakeUsage:
    def __init__(self, input_tokens, output_tokens):
        self.input_tokens = input_tokens
        self.output_tokens = output_tokens


class _FakeBlock:
    def __init__(self, text):
        self.type = "text"
        self.text = text


class _FakeMessage:
    def __init__(self, text, usage, model="claude-sonnet-5", stop_reason="end_turn"):
        self.content = [_FakeBlock(text)]
        self.usage = usage
        self.model = model
        self.stop_reason = stop_reason


class _FakeStream:
    def __init__(self, text, usage):
        self._msg = _FakeMessage(text, usage)

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def get_final_message(self):
        return self._msg


class _FakeMessages:
    def count_tokens(self, **kw):
        CALL_COUNT["count_tokens"] += 1
        if COUNT_TOKENS_CONFIG["should_fail"]:
            raise RuntimeError("simulated count_tokens failure")
        return _FakeTokenCount(COUNT_TOKENS_CONFIG["input_tokens"])

    def create(self, **kw):
        CALL_COUNT["create"] += 1
        LAST_CREATE_MODEL["model"] = kw.get("model")
        prompt = kw["messages"][0]["content"]
        idxs = [int(x) for x in re.findall(r'^\[(\d+)\] ', prompt, re.M)]
        full = json.dumps({"coaching": [{"i": i, "title": f"T{i}", "body": "A. B."} for i in idxs]})
        if CREATE_RESPONSE_CONFIG["truncate_after_entries"] is not None:
            # Simulate a real max_tokens cutoff: keep only the first N
            # complete coaching entries as a valid array, then truncate the
            # text mid-next-entry (an open "{" with no closing brace) --
            # exactly the shape repair_truncated_json is built to handle,
            # not a hand-picked "already valid" shortened string.
            n = CREATE_RESPONSE_CONFIG["truncate_after_entries"]
            kept = [{"i": i, "title": f"T{i}", "body": "A. B."} for i in idxs[:n]]
            text = '{"coaching": [' + ", ".join(json.dumps(k) for k in kept) + ', {"i": 999, "ti'
            return _FakeMessage(text, _FakeUsage(1000, CREATE_RESPONSE_CONFIG["output_tokens"]),
                                 stop_reason="max_tokens")
        return _FakeMessage(full, _FakeUsage(1000, 500))

    def stream(self, **kw):
        CALL_COUNT["stream"] += 1
        # resolve_measure_disagreement's prompt asks for matched_candidate;
        # _call_claude_score_batch asks for a full score object. Distinguish
        # by prompt content so both call sites get a parseable response.
        content = kw["messages"][0]["content"]
        text_part = next(p["text"] for p in content if isinstance(p, dict) and p.get("type") == "text")
        if "matched_candidate" in text_part:
            body = json.dumps({"matched_candidate": 1, "notes": []})
        else:
            body = json.dumps({"key_signature": None, "time_signature": "4/4",
                                "tempo_marking": None, "measures": []})
        return _FakeStream(body, _FakeUsage(**STREAM_USAGE))


class _FakeAnthropic:
    def __init__(self, **kw):
        self.messages = _FakeMessages()


_anth = types.ModuleType("anthropic"); _anth.Anthropic = _FakeAnthropic
sys.modules["anthropic"] = _anth

# Fake httpx: evaluate_with_gemini's reservation now hits Gemini's real
# :countTokens endpoint, and generation hits :generateContent -- both go
# through httpx.Client(...).post(url, json=...), distinguished by URL.
GEMINI_CALL_COUNT = {"count_tokens": 0, "generate": 0}
GEMINI_COUNT_CONFIG = {"total_tokens": 9000, "should_fail": False}


class _FakeHttpxResponse:
    def __init__(self, status_code, json_data, text=""):
        self.status_code = status_code
        self._json = json_data
        self.text = text
        self.is_success = 200 <= status_code < 300
        self.headers = {}

    def json(self):
        return self._json


class _FakeHttpxClient:
    def __init__(self, **kw):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def post(self, url, json=None, **kw):
        if ":countTokens" in url:
            GEMINI_CALL_COUNT["count_tokens"] += 1
            if GEMINI_COUNT_CONFIG["should_fail"]:
                return _FakeHttpxResponse(500, {}, text="simulated countTokens failure")
            return _FakeHttpxResponse(200, {"totalTokens": GEMINI_COUNT_CONFIG["total_tokens"]})
        if ":generateContent" in url:
            GEMINI_CALL_COUNT["generate"] += 1
            payload = json_module.dumps({
                "overall": "fine", "posture_issues": [], "technique_issues": [],
                "intonation_issues": [], "rhythm_issues": [], "wrong_notes_cracks": [],
                "dynamics_issues": [], "tone_issues": [],
            })
            return _FakeHttpxResponse(200, {
                "candidates": [{"content": {"parts": [{"text": payload}]}, "finishReason": "STOP"}],
                "usageMetadata": {"promptTokenCount": GEMINI_COUNT_CONFIG["total_tokens"],
                                   "candidatesTokenCount": 300},
            })
        raise RuntimeError(f"unexpected URL in fake httpx: {url}")


_httpx_mod = types.ModuleType("httpx"); _httpx_mod.Client = _FakeHttpxClient
sys.modules["httpx"] = _httpx_mod

import importlib.util                                  # noqa: E402
_spec = importlib.util.spec_from_file_location(
    "worker", os.path.join(os.path.dirname(os.path.abspath(__file__)), "worker.py"))
w = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(w)

ROWS = []


def check(name, expect, ok, detail=""):
    ROWS.append((name, expect, ok, detail))


# ── 1. PaidCallBudget: basic reserve/settle arithmetic ─────────────────────
b = w.PaidCallBudget(1.00)
check("fresh budget starts with its full max available", "remaining=1.00",
      b.remaining_usd() == 1.00, f"got {b.remaining_usd()}")
check("a reservation within budget succeeds", "True", b.try_reserve(0.40) is True)
check("remaining drops by exactly the reservation", "remaining=0.60",
      abs(b.remaining_usd() - 0.60) < 1e-9, f"got {b.remaining_usd()}")
check("a reservation exceeding what's left is refused", "False",
      b.try_reserve(0.70) is False)
check("a refused reservation changes nothing", "remaining=0.60",
      abs(b.remaining_usd() - 0.60) < 1e-9, f"got {b.remaining_usd()}")
b.settle(0.40, 0.25)  # actual cost less than reserved -- difference comes back
check("settling for less than reserved releases the difference", "remaining=0.75",
      abs(b.remaining_usd() - 0.75) < 1e-9, f"got {b.remaining_usd()}")
check("spent_usd tracks only real, settled spend, not reservations", "spent=0.25",
      abs(b.spent_usd() - 0.25) < 1e-9, f"got {b.spent_usd()}")
b2 = w.PaidCallBudget(1.00)
b2.try_reserve(0.10)
b2.settle(0.10, 0.30)  # actual cost MORE than reserved (worst case misjudged)
check("an overage past the reservation is still charged, not absorbed", "remaining=0.70",
      abs(b2.remaining_usd() - 0.70) < 1e-9, f"got {b2.remaining_usd()}")

# ── 2. Concurrency: requirement 3/4 -- parallel reservations cannot overspend ──
b3 = w.PaidCallBudget(1.00)
N_THREADS = 50
PER_RESERVE = 0.03   # 50 x 0.03 = 1.50 > budget -- some must fail
results = [None] * N_THREADS


def _worker(i):
    results[i] = b3.try_reserve(PER_RESERVE)


threads = [threading.Thread(target=_worker, args=(i,)) for i in range(N_THREADS)]
for t in threads:
    t.start()
for t in threads:
    t.join()
successes = sum(1 for r in results if r)
expected_max_successes = int(1.00 / PER_RESERVE)  # 33
check("concurrent over-subscription never lets total reservations exceed the budget",
      f"<= {expected_max_successes} successes",
      successes <= expected_max_successes,
      f"got {successes} successes (budget would need {successes * PER_RESERVE:.2f})")
check("the remaining budget after the race is never negative", ">= 0",
      b3.remaining_usd() >= -1e-9, f"got {b3.remaining_usd()}")
check("successful reservations account for exactly the observed remaining budget",
      "exact accounting", abs(b3.remaining_usd() - (1.00 - successes * PER_RESERVE)) < 1e-9,
      f"remaining={b3.remaining_usd()}, expected={1.00 - successes * PER_RESERVE}")

# ── 3. resolve_measure_disagreement: budget gate runs before any network call ──
CALL_COUNT["stream"] = 0
exhausted = w.PaidCallBudget(0.0)
res = w.resolve_measure_disagreement(
    b"fake-crop-bytes", [{"notes": [{"pitch": "C4", "beat": 1.0, "duration_beats": 1.0}]}],
    "clarinet", "4/4", "fake-key", budget=exhausted)
check("a call against an exhausted budget is refused, not attempted", "unresolved=True",
      res.get("unresolved") is True, f"got {res}")
check("the refusal names budget exhaustion, not a generic failure", "mentions 'budget'",
      any("budget" in str(i).lower() for i in res.get("issues", [])), f"issues={res.get('issues')}")
check("no network call was made for the refused request", "stream calls=0",
      CALL_COUNT["stream"] == 0, f"got {CALL_COUNT['stream']}")

# ── 3b. Fail-closed: if the input itself can't be counted, no request is ──
# sent either, well-funded budget notwithstanding (hardening pass, same day).
CALL_COUNT["stream"] = 0
CALL_COUNT["count_tokens"] = 0
COUNT_TOKENS_CONFIG["should_fail"] = True
well_funded_but_uncountable = w.PaidCallBudget(10.00)
res_uncountable = w.resolve_measure_disagreement(
    b"fake-crop-bytes", [{"notes": [{"pitch": "C4", "beat": 1.0, "duration_beats": 1.0}]}],
    "clarinet", "4/4", "fake-key", budget=well_funded_but_uncountable)
COUNT_TOKENS_CONFIG["should_fail"] = False
check("a well-funded budget still fails closed when input tokens can't be counted",
      "unresolved=True", res_uncountable.get("unresolved") is True, f"got {res_uncountable}")
check("no network call was made when counting itself failed", "stream calls=0",
      CALL_COUNT["stream"] == 0, f"got {CALL_COUNT['stream']}")
check("counting was attempted even though it failed (not skipped)", "count_tokens calls=1",
      CALL_COUNT["count_tokens"] == 1, f"got {CALL_COUNT['count_tokens']}")
check("an abundant budget was never touched by the failed-count call", "remaining=10.00",
      abs(well_funded_but_uncountable.remaining_usd() - 10.00) < 1e-9,
      f"got {well_funded_but_uncountable.remaining_usd()}")

# ── 4. resolve_measure_disagreement: a well-funded budget proceeds and settles exactly ──
CALL_COUNT["stream"] = 0
funded = w.PaidCallBudget(1.00)
res2 = w.resolve_measure_disagreement(
    b"fake-crop-bytes", [{"notes": [{"pitch": "C4", "beat": 1.0, "duration_beats": 1.0}]}],
    "clarinet", "4/4", "fake-key", budget=funded)
check("a funded call actually proceeds", "stream calls=1", CALL_COUNT["stream"] == 1,
      f"got {CALL_COUNT['stream']}")
expected_actual = (STREAM_USAGE["input_tokens"] * w.CLAUDE_SONNET_5_INPUT_PER_TOKEN
                   + STREAM_USAGE["output_tokens"] * w.CLAUDE_SONNET_5_OUTPUT_PER_TOKEN)
check("the budget is settled to the real usage, releasing the conservative reservation's slack",
      f"spent≈{expected_actual:.6f}", abs(funded.spent_usd() - expected_actual) < 1e-9,
      f"got {funded.spent_usd()}")
check("a successful resolution is not marked unresolved", "unresolved falsy",
      not res2.get("unresolved"), f"got {res2}")

# ── 5. Reproduce the real incident's shape: a batch of pending resolutions, ──
# budget sized to afford only some of them -- requirement 1, 2, 5.
CALL_COUNT["stream"] = 0
CALL_COUNT["count_tokens"] = 0
# Reservation now uses the REAL counted input (the fake client's configured
# COUNT_TOKENS_CONFIG) plus the call's own max_tokens=2000 ceiling -- the
# exact arithmetic reserve_claude_call_budget performs.
per_call_reserve = w.actual_claude_call_cost_usd(COUNT_TOKENS_CONFIG["input_tokens"], 2000)
N_PENDING = 25  # the real incident's count
AFFORD = 6      # budget sized for exactly this many reservations
batch_budget = w.PaidCallBudget(per_call_reserve * AFFORD)
batch_results = []
with __import__("concurrent.futures", fromlist=["ThreadPoolExecutor"]).ThreadPoolExecutor(max_workers=N_PENDING) as pool:
    batch_results = list(pool.map(
        lambda _: w.resolve_measure_disagreement(
            b"fake-crop-bytes", [{"notes": [{"pitch": "C4", "beat": 1.0, "duration_beats": 1.0}]}],
            "clarinet", "4/4", "fake-key", budget=batch_budget),
        range(N_PENDING)))
resolved_count = sum(1 for r in batch_results if not r.get("unresolved"))
budget_blocked_count = sum(1 for r in batch_results
                            if r.get("unresolved") and any("budget" in str(i).lower() for i in r.get("issues", [])))
real_total_spend = resolved_count * (STREAM_USAGE["input_tokens"] * w.CLAUDE_SONNET_5_INPUT_PER_TOKEN
                                      + STREAM_USAGE["output_tokens"] * w.CLAUDE_SONNET_5_OUTPUT_PER_TOKEN)
# NOT resolved_count <= AFFORD: settle() releases each call's reservation
# slack back to the pool in real time (real usage is usually well under the
# conservative reservation), so more than AFFORD calls legitimately fit when
# actual cost runs low -- that is the system working correctly, not a bug.
# The real safety property is that total ACTUAL spend never exceeds what was
# allocated, no matter how many calls that let through.
check(f"of {N_PENDING} pending resolutions (the real incident's count), not every one ran unchecked",
      f"< {N_PENDING} resolved", resolved_count < N_PENDING,
      f"resolved={resolved_count}, network calls made={CALL_COUNT['stream']}")
check("real spend across the whole concurrent batch never exceeds the allocated budget",
      f"<= ${batch_budget.max_usd:.4f}", real_total_spend <= batch_budget.max_usd + 1e-9,
      f"real spend=${real_total_spend:.4f}, allocated=${batch_budget.max_usd:.4f}")
check("every call that didn't run is explicitly marked unresolved for budget, not silently dropped",
      f"= {N_PENDING - resolved_count} budget-blocked", budget_blocked_count == N_PENDING - resolved_count,
      f"resolved={resolved_count} budget_blocked={budget_blocked_count} total={N_PENDING}")
check("network calls made matches resolved count exactly (budget gate runs before every call, no drift)",
      "stream calls = resolved_count", CALL_COUNT["stream"] == resolved_count,
      f"stream={CALL_COUNT['stream']} resolved={resolved_count}")

# ── 6. compare_and_coach_claude: exhausted budget degrades to templates, ──
# never fabricates confident output -- requirement 6, 7, 8.
SCALE = ["C4", "D4", "E4", "F4", "G4", "A4", "B4", "C5"]
BPM_M, SPB, START, END = 4, 0.5, 1, 12
EMPTY_GEMINI = {k: [] for k in (
    "rhythm_issues", "intonation_issues", "wrong_notes_cracks", "dynamics_issues",
    "tone_issues", "posture_issues", "technique_issues")}


def make_score():
    return {"time_signature": "4/4", "measures": [
        {"number": m, "notes": [
            {"pitch": SCALE[(m * BPM_M + b) % 8], "beat": 1.0 + b,
             "duration_beats": 1.0, "articulation": None}
            for b in range(BPM_M)]}
        for m in range(START, END + 1)]}


def perform(score):
    evs = []
    for m in score["measures"]:
        for n in m["notes"]:
            ab = (m["number"] - START) * BPM_M + (n["beat"] - 1.0)
            t = ab * SPB
            evs.append({
                "time_sec": t, "end_sec": t + SPB, "sound_end": t + SPB,
                "held_sec": SPB, "pitches": [n["pitch"]],
                "midi": w.midi_from_name(n["pitch"]), "midi_raw": w.midi_from_name(n["pitch"]),
                "pitch_hz": 440.0, "cents_offset": 0, "cents_spread": 6,
                "confidence": 92, "loudness": "medium"})
    return evs


sc = make_score()
e = perform(sc)
for x in e[16:20]:
    x["cents_offset"] = -34  # an intonation issue CREPE will detect
aligned = w.dtw_align_to_score(e, sc, START, BPM_M, end_measure=END)
acc = {}
for ev in aligned:
    r = acc.setdefault(ev["measure"], {"start": ev["time_sec"], "end": ev["time_sec"]})
    r["start"] = min(r["start"], ev["time_sec"]); r["end"] = max(r["end"], ev["time_sec"])
items = sorted(acc.items())
ranges = [{"measure": m, "start": r["start"],
           "end": (items[i + 1][1]["start"] if i + 1 < len(items) else r["end"] + SPB)}
          for i, (m, r) in enumerate(items)]

CALL_COUNT["create"] = 0
exhausted_coach_budget = w.PaidCallBudget(0.0)
flags_degraded = w.compare_and_coach_claude(
    score=sc, aligned=aligned, alignment_ranges=ranges, tempo={"bpm": 120},
    piece_title="Diag", composer="X", instrument="clarinet",
    gemini_assessment=dict(EMPTY_GEMINI), anthropic_api_key="fake-key",
    beats_per_measure=BPM_M, start_measure=START, end_measure=END,
    dtw_verified=True, budget=exhausted_coach_budget)
check("hybrid flags still come out when the coaching call's budget is exhausted",
      "some flags", len(flags_degraded) > 0, f"got {len(flags_degraded)} flags")
check("no coaching network call was attempted once its budget was exhausted",
      "create calls=0", CALL_COUNT["create"] == 0, f"got {CALL_COUNT['create']}")
# Template fallback titles are never Claude's own "T{i}" marker (the fake
# client's signature for a real call) -- confirms the degraded path produced
# its own template title, not a leftover/stale one from a real call.
check("degraded flags use template titles, not a fabricated coached title",
      "no 'T{i}' titles", all(not re.match(r"^T\d+$", f["title"]) for f in flags_degraded),
      f"titles={[f['title'] for f in flags_degraded]}")

# ── 7. Same scenario, fully funded: confirms the fix doesn't silently ──
# degrade NORMAL cached/well-funded analyses -- requirement 6.
CALL_COUNT["create"] = 0
funded_coach_budget = w.PaidCallBudget(10.00)  # generously funded for this one isolated call --
                                                # NOT the real $0.25 default, checked separately below
flags_normal = w.compare_and_coach_claude(
    score=sc, aligned=aligned, alignment_ranges=ranges, tempo={"bpm": 120},
    piece_title="Diag", composer="X", instrument="clarinet",
    gemini_assessment=dict(EMPTY_GEMINI), anthropic_api_key="fake-key",
    beats_per_measure=BPM_M, start_measure=START, end_measure=END,
    dtw_verified=True, budget=funded_coach_budget)
check("a normally-funded analysis still gets the real coaching call", "create calls=1",
      CALL_COUNT["create"] == 1, f"got {CALL_COUNT['create']}")
check("the real coaching call actually used claude-haiku-5-5 (2026-11-29 model switch), "
      "not claude-sonnet-5", "claude-haiku-5-5",
      LAST_CREATE_MODEL["model"] == "claude-haiku-5-5", f"got {LAST_CREATE_MODEL['model']}")
check("a normally-funded analysis produces the same flag count as with no budget at all",
      f"= {len(flags_degraded)} flags", len(flags_normal) == len(flags_degraded),
      f"funded={len(flags_normal)} degraded={len(flags_degraded)}")
check("compare_and_coach_claude with budget=None (no tracking) behaves exactly as before",
      "same flag count", len(w.compare_and_coach_claude(
          score=sc, aligned=aligned, alignment_ranges=ranges, tempo={"bpm": 120},
          piece_title="Diag", composer="X", instrument="clarinet",
          gemini_assessment=dict(EMPTY_GEMINI), anthropic_api_key="fake-key",
          beats_per_measure=BPM_M, start_measure=START, end_measure=END,
          dtw_verified=True)) == len(flags_degraded), "")

# ── 7b. Truncation safety (Task 1, economic-usability pass): a coaching ──
# response cut off by max_tokens must not produce a misleading report --
# only fully-closed entries survive, the rest fall through to the SAME
# per-flag template fallback a dropped/failed call already gets.
e_multi = perform(sc)
for idx, shift in ((4, -34), (8, -30), (12, 28)):
    e_multi[idx]["cents_offset"] = shift
aligned_multi = w.dtw_align_to_score(e_multi, sc, START, BPM_M, end_measure=END)
acc_multi = {}
for ev in aligned_multi:
    r = acc_multi.setdefault(ev["measure"], {"start": ev["time_sec"], "end": ev["time_sec"]})
    r["start"] = min(r["start"], ev["time_sec"]); r["end"] = max(r["end"], ev["time_sec"])
items_multi = sorted(acc_multi.items())
ranges_multi = [{"measure": m, "start": r["start"],
                  "end": (items_multi[i + 1][1]["start"] if i + 1 < len(items_multi) else r["end"] + SPB)}
                 for i, (m, r) in enumerate(items_multi)]

CREATE_RESPONSE_CONFIG["truncate_after_entries"] = 1  # keep entry 0 complete, cut entry 1 mid-write
CREATE_RESPONSE_CONFIG["output_tokens"] = 12_000       # simulates actually hitting the new ceiling
flags_truncated = w.compare_and_coach_claude(
    score=sc, aligned=aligned_multi, alignment_ranges=ranges_multi, tempo={"bpm": 120},
    piece_title="Diag", composer="X", instrument="clarinet",
    gemini_assessment=dict(EMPTY_GEMINI), anthropic_api_key="fake-key",
    beats_per_measure=BPM_M, start_measure=START, end_measure=END,
    dtw_verified=True, budget=w.PaidCallBudget(10.00))
CREATE_RESPONSE_CONFIG["truncate_after_entries"] = None
check("a truncated coaching response still produces one flag per real issue "
      "(none silently dropped from the report)", ">= 2 flags",
      len(flags_truncated) >= 2, f"got {len(flags_truncated)} flags")
check("no flag's body is a cut-off fragment -- the dropped (truncated) entry "
      "falls through to the existing safe template, not a half sentence",
      "no truncated text", all(not f["body"].rstrip().endswith('"ti') for f in flags_truncated),
      str([f["body"] for f in flags_truncated]))
bodies_truncated = [f["body"] for f in flags_truncated]
# Title can't be used to tell real-coached from template here: intonation
# flags validate their title against the direction word regardless of what
# Claude wrote (see the iss["type"]=="intonation" block below), so a fake
# "T0" title is correctly overridden either way -- body is not, and is
# where this mechanism is actually visible.
check("exactly the one entry that completed before truncation kept its real "
      "coached body ('A. B.'); every other flag used its own template body",
      "exactly 1 real body", bodies_truncated.count("A. B.") == 1,
      str(bodies_truncated))

# ── 8. evaluate_with_gemini: real counting (Task 1) -- fit and exhausted cases ──
GEMINI_CALL_COUNT["count_tokens"] = 0
GEMINI_CALL_COUNT["generate"] = 0
gemini_funded = w.PaidCallBudget(10.00)
gemini_result = w.evaluate_with_gemini(
    "fake://video", "video/mp4", "clarinet", "Diag", "X", 1, 12, "fake-gemini-key",
    budget=gemini_funded)
check("a funded Gemini call counts tokens before generating", "count_tokens calls>=1",
      GEMINI_CALL_COUNT["count_tokens"] >= 1, f"got {GEMINI_CALL_COUNT['count_tokens']}")
check("a funded Gemini call actually generates", "generate calls=1",
      GEMINI_CALL_COUNT["generate"] == 1, f"got {GEMINI_CALL_COUNT['generate']}")
expected_gemini_actual = w.actual_gemini_call_cost_usd(GEMINI_COUNT_CONFIG["total_tokens"], 300)
check("Gemini spend settles to the real usageMetadata, not the counted estimate",
      f"spent≈{expected_gemini_actual:.6f}", abs(gemini_funded.spent_usd() - expected_gemini_actual) < 1e-9,
      f"got {gemini_funded.spent_usd()}")
check("evaluate_with_gemini still returns the normal assessment shape", "has 'overall'",
      "overall" in gemini_result, str(gemini_result)[:200])

# ── 9. evaluate_with_gemini: fail-closed when Gemini's countTokens itself fails ──
GEMINI_CALL_COUNT["count_tokens"] = 0
GEMINI_CALL_COUNT["generate"] = 0
GEMINI_COUNT_CONFIG["should_fail"] = True
gemini_uncountable_budget = w.PaidCallBudget(10.00)
try:
    w.evaluate_with_gemini(
        "fake://video", "video/mp4", "clarinet", "Diag", "X", 1, 12, "fake-gemini-key",
        budget=gemini_uncountable_budget)
    gemini_raised = False
except RuntimeError:
    gemini_raised = True
GEMINI_COUNT_CONFIG["should_fail"] = False
check("evaluate_with_gemini fails closed (raises, preserving the existing "
      "incomplete-analysis path) when input tokens can't be counted",
      "raises RuntimeError", gemini_raised, "")
check("no Gemini generation call was made once counting failed", "generate calls=0",
      GEMINI_CALL_COUNT["generate"] == 0, f"got {GEMINI_CALL_COUNT['generate']}")
check("a well-funded budget is untouched by a failed count (nothing reserved)",
      "remaining=10.00", abs(gemini_uncountable_budget.remaining_usd() - 10.00) < 1e-9,
      f"got {gemini_uncountable_budget.remaining_usd()}")

# ── 10. The real question this hardening pass exists to answer: does the ──
# mandatory initial round fit inside the enforced $0.25 owner-test budget,
# using REALISTIC counted-input figures and the pipeline's REAL, unchanged
# max_tokens ceilings? Not changing those ceilings or the budget to force a
# fit -- reporting what actually happens.
JOB_BUDGET_USD = w.MEDIANT_MAX_ANALYSIS_SPEND_USD
check("the enforced default is the approved $0.25 owner-test figure, not the old $3.50",
      "0.25", abs(JOB_BUDGET_USD - 0.25) < 1e-9, f"got {JOB_BUDGET_USD}")

# actual_claude_call_cost_usd must price each model at ITS OWN real rate --
# before this fix it silently priced every Claude call at Sonnet's rate
# regardless of which model actually ran, which would have overstated
# Haiku's real cost ~10-30x the moment the coaching call switched to it.
check("actual_claude_call_cost_usd defaults to claude-sonnet-5 pricing when no model is given "
      "(every pre-existing call site -- score reads, resolution/recovery -- stays unchanged)",
      f"${1000 * w.CLAUDE_SONNET_5_INPUT_PER_TOKEN + 500 * w.CLAUDE_SONNET_5_OUTPUT_PER_TOKEN:.6f}",
      abs(w.actual_claude_call_cost_usd(1000, 500)
          - (1000 * w.CLAUDE_SONNET_5_INPUT_PER_TOKEN + 500 * w.CLAUDE_SONNET_5_OUTPUT_PER_TOKEN)) < 1e-9,
      f"got {w.actual_claude_call_cost_usd(1000, 500)}")
check("actual_claude_call_cost_usd prices claude-haiku-5-5 at its own real rate "
      "($0.10/$0.50 per 1M, not Sonnet's $3/$15)",
      f"${1000 * w.CLAUDE_HAIKU_5_5_INPUT_PER_TOKEN + 500 * w.CLAUDE_HAIKU_5_5_OUTPUT_PER_TOKEN:.6f}",
      abs(w.actual_claude_call_cost_usd(1000, 500, model="claude-haiku-5-5")
          - (1000 * w.CLAUDE_HAIKU_5_5_INPUT_PER_TOKEN + 500 * w.CLAUDE_HAIKU_5_5_OUTPUT_PER_TOKEN)) < 1e-9,
      f"got {w.actual_claude_call_cost_usd(1000, 500, model='claude-haiku-5-5')}")
check("claude-haiku-5-5 is genuinely cheaper than claude-sonnet-5 for the same token counts "
      "(confirms the model-aware pricing isn't a no-op)",
      "haiku < sonnet",
      w.actual_claude_call_cost_usd(1000, 500, model="claude-haiku-5-5")
      < w.actual_claude_call_cost_usd(1000, 500, model="claude-sonnet-5"),
      f"haiku=${w.actual_claude_call_cost_usd(1000, 500, model='claude-haiku-5-5'):.6f} "
      f"sonnet=${w.actual_claude_call_cost_usd(1000, 500, model='claude-sonnet-5'):.6f}")

# Uncached path: 3 parallel _call_claude_score_batch reads, each max_tokens=64000.
# Realistic counted input for one photographed score page + prompt, per this
# session's own real production log (see the P0 hotfix deployment round):
# ~12,145 input tokens for an actual score-batch call.
REALISTIC_SCORE_BATCH_INPUT_TOKENS = 12_145
one_score_batch_reservation = w.actual_claude_call_cost_usd(REALISTIC_SCORE_BATCH_INPUT_TOKENS, 64_000)
uncached_budget = w.PaidCallBudget(JOB_BUDGET_USD)
fits_one_score_read = uncached_budget.try_reserve(one_score_batch_reservation)
check(f"ONE realistic score-batch reservation (${one_score_batch_reservation:.4f}, "
      f"input={REALISTIC_SCORE_BATCH_INPUT_TOKENS} real tokens + max_tokens=64000 output) "
      f"against the ${JOB_BUDGET_USD:.2f} job budget",
      "does NOT fit", not fits_one_score_read,
      f"reservation=${one_score_batch_reservation:.4f} > budget=${JOB_BUDGET_USD:.2f}" if not fits_one_score_read
      else "unexpectedly fit")

# Cached path: score reading is skipped entirely (cached_score_notes used
# directly) -- only 1 Gemini call + 1 coaching call are paid.
# Gemini: gemini-2.5-flash is GEMINI_MODELS[0] and is tried FIRST with
# thinkingBudget=0 -> maxOutputTokens=16384 (the TYPICAL case, matches real
# evidence: max observed total usage ~17,439 tokens across prompt+output).
# The 40,000-ceiling config is a FALLBACK only reached if the API rejects
# thinkingConfig outright (untested in production, no thinking cap in that
# branch either) -- reported separately as the worst case, not conflated
# with the common path.
# Coaching: right-sized this pass from 16,000 to 12,000 (see the max_tokens
# comment at its call site) -- real max observed output 8,351 tokens
# (Sonnet). 2026-11-29: switched model to claude-haiku-5-5 (bounded,
# explicitly-approved real comparison found it more compliant with this
# prompt's own rules, not just cheaper -- see CLAUDE_HAIKU_5_5_INPUT_PER_
# TOKEN's comment) -- the reservation below now prices against Haiku's
# real $0.10/$0.50-per-1M rates, not Sonnet's, matching the real call.
# Realistic counted inputs from the same real production log used above:
# Gemini ~8,358 tokens (video+text), coaching ~1,946 tokens.
REALISTIC_GEMINI_INPUT_TOKENS = 8_358
REALISTIC_COACHING_INPUT_TOKENS = 1_946
gemini_typical_reservation = w.actual_gemini_call_cost_usd(REALISTIC_GEMINI_INPUT_TOKENS, 16_384)
gemini_worstcase_reservation = w.actual_gemini_call_cost_usd(REALISTIC_GEMINI_INPUT_TOKENS, 40_000)
coaching_reservation = w.actual_claude_call_cost_usd(
    REALISTIC_COACHING_INPUT_TOKENS, 12_000, model="claude-haiku-5-5")

cached_budget_typical = w.PaidCallBudget(JOB_BUDGET_USD)
fits_gemini_typical = cached_budget_typical.try_reserve(gemini_typical_reservation)
fits_coaching_after_typical = cached_budget_typical.try_reserve(coaching_reservation) if fits_gemini_typical else False
check(f"cached-score path, TYPICAL case: Gemini (${gemini_typical_reservation:.4f}, "
      f"flash's normal 16384-token config) + coaching (${coaching_reservation:.4f}, "
      f"right-sized to 12000) = ${gemini_typical_reservation + coaching_reservation:.4f} "
      f"against the ${JOB_BUDGET_USD:.2f} job budget",
      "BOTH fit", fits_gemini_typical and fits_coaching_after_typical,
      f"gemini_fits={fits_gemini_typical} coaching_fits={fits_coaching_after_typical} "
      f"total=${gemini_typical_reservation + coaching_reservation:.4f} "
      f"remaining=${cached_budget_typical.remaining_usd():.4f}")

cached_budget_worst = w.PaidCallBudget(JOB_BUDGET_USD)
fits_gemini_worst = cached_budget_worst.try_reserve(gemini_worstcase_reservation)
fits_coaching_after_worst = cached_budget_worst.try_reserve(coaching_reservation) if fits_gemini_worst else False
# Used to be "does NOT both fit" at Sonnet coaching rates ($0.1025 + $0.1858
# = $0.2883 > $0.25). The 2026-11-29 Haiku switch (coaching reservation
# $0.1858 -> $0.0062) means even Gemini's rare 40,000-token fallback
# config now fits comfortably alongside it -- a real improvement, not a
# regression; this check now proves that instead.
check(f"cached-score path, WORST case: Gemini (${gemini_worstcase_reservation:.4f}, "
      f"the rare 40000-token thinkingConfig-rejected fallback) + coaching "
      f"(${coaching_reservation:.4f}) = ${gemini_worstcase_reservation + coaching_reservation:.4f} "
      f"against the ${JOB_BUDGET_USD:.2f} job budget",
      "BOTH fit (was the one case that didn't, before the Haiku switch)",
      fits_gemini_worst and fits_coaching_after_worst,
      f"gemini_fits={fits_gemini_worst} coaching_fits={fits_coaching_after_worst} "
      f"total=${gemini_worstcase_reservation + coaching_reservation:.4f}")

# ── 11. generate-reference-audio's own budget (MEDIANT — Close the Last ──
# Uncapped Owner Feature): read_score_notes_for_reference_audio used to call
# read_score_notes_claude with no budget at all -- found while verifying
# Modal endpoint auth. Same conservative $0.25 default, same reservation
# machinery, no new confidence framework. A minimal fake GET client stands
# in for the real page download (read_score_notes_for_reference_audio's own
# httpx usage is a GET, unlike Gemini's POST-only fake above), scoped to
# this section only and restored after.
class _FakeGetResponse:
    def __init__(self):
        self.content = b"fake-score-page-bytes"
        self.headers = {"content-type": "image/jpeg"}

    def raise_for_status(self):
        pass


class _FakeGetClient:
    def __init__(self, **kw): pass
    def __enter__(self): return self
    def __exit__(self, *a): return False
    def get(self, url, **kw): return _FakeGetResponse()


_orig_sniff = w.sniff_score_kind
_orig_httpx_client = sys.modules["httpx"].Client
w.sniff_score_kind = lambda *a, **kw: "visual"
sys.modules["httpx"].Client = _FakeGetClient
try:
    # 11a. P0 cost directive (2026-11-29): _call_claude_score_batch no longer
    # reserves a flat max_tokens=64000 regardless of batch size -- it's
    # right-sized to the batch's real unit count (min 2000, 4000/unit, max
    # 64000; see that function's own comment). A single-page/row read's
    # reservation is now ~$0.096 (12145 realistic input tokens + 4000-token
    # output ceiling for 1 unit), comfortably inside the $0.25 default --
    # this is the fix actually working, not a regression: the OLD flat
    # ceiling refused this exact call unconditionally regardless of how
    # little content it actually carried.
    COUNT_TOKENS_CONFIG["input_tokens"] = REALISTIC_SCORE_BATCH_INPUT_TOKENS
    stream_before = CALL_COUNT["stream"]
    ref_budget = w.PaidCallBudget(w.MEDIANT_MAX_REFERENCE_AUDIO_SPEND_USD)
    result = w.read_score_notes_for_reference_audio(["http://fake/page1"], "clarinet", "fake-key", budget=ref_budget)
    check("reference-audio read, single page/row, realistic input: now fits the "
          "default $0.25 (right-sized max_tokens, not a flat 64000) and proceeds",
          "no budget error", "budget" not in (result.get("error") or ""), str(result))
    check("reference-audio read, single page/row: at least one real generation call was made",
          "> 0 new stream calls", CALL_COUNT["stream"] > stream_before,
          f"stream calls before={stream_before} after={CALL_COUNT['stream']}")

    # 11b. The gate still protects against a genuinely large ask: enough
    # units in one batch that even the right-sized reservation (4000/unit)
    # exceeds $0.25. 19 fake pages (the batching cap, so they land in one
    # request) forces max_output_tokens to its 64000 ceiling (19*4000 =
    # 76000, clamped), same worst-case reservation as before this fix --
    # proves the gate is a real, size-dependent conditional, not removed.
    COUNT_TOKENS_CONFIG["input_tokens"] = REALISTIC_SCORE_BATCH_INPUT_TOKENS
    stream_before = CALL_COUNT["stream"]
    ref_budget_big = w.PaidCallBudget(w.MEDIANT_MAX_REFERENCE_AUDIO_SPEND_USD)
    many_pages = [f"http://fake/page{i}" for i in range(19)]
    result_big = w.read_score_notes_for_reference_audio(many_pages, "clarinet", "fake-key", budget=ref_budget_big)
    check("reference-audio read, 19 pages in one batch: still fails closed under $0.25 "
          "(right-sizing shrinks the ceiling for SMALL batches, never removes it for large ones)",
          "measures=[] + budget error",
          result_big.get("measures") == [] and "budget" in (result_big.get("error") or ""),
          str(result_big))
    check("reference-audio read, 19 pages: zero NEW stream (generation) calls",
          "0 new calls", CALL_COUNT["stream"] == stream_before,
          f"stream calls before={stream_before} after={CALL_COUNT['stream']}")

    # 11c. Proves the gate is a real, size-dependent conditional, not a
    # permanently-closed door -- the 19-page batch that just failed closed
    # above succeeds given a larger budget, same as a real deliberate
    # decision to raise MEDIANT_MAX_REFERENCE_AUDIO_SPEND_USD would.
    COUNT_TOKENS_CONFIG["input_tokens"] = REALISTIC_SCORE_BATCH_INPUT_TOKENS
    stream_before = CALL_COUNT["stream"]
    generous_budget = w.PaidCallBudget(10.0)
    result2 = w.read_score_notes_for_reference_audio(many_pages, "clarinet", "fake-key", budget=generous_budget)
    check("reference-audio read, 19 pages, with a sufficiently large budget: the call proceeds",
          "> 0 new stream calls", CALL_COUNT["stream"] > stream_before,
          f"stream calls before={stream_before} after={CALL_COUNT['stream']}")
    check("...and returns the real (fake) parsed shape, not a budget error",
          "no error", not result2.get("error"), str(result2))
    check("...and the budget was actually debited (not bypassed)",
          "< $10.00 remaining", generous_budget.remaining_usd() < 10.0,
          f"remaining=${generous_budget.remaining_usd():.4f}")

    # 11d. Each call gets its OWN fresh budget -- not a shared/leftover one.
    # Uses the single-page case (now affordable under the default budget
    # itself per 11a, so no generous budget needed) twice in a row; both
    # must succeed with the SAME number of stream calls each time, not a
    # reduced count from a partially-exhausted shared budget.
    stream_before = CALL_COUNT["stream"]
    w.read_score_notes_for_reference_audio(["http://fake/page1"], "clarinet", "fake-key",
                                            budget=w.PaidCallBudget(w.MEDIANT_MAX_REFERENCE_AUDIO_SPEND_USD))
    calls_per_read = CALL_COUNT["stream"] - stream_before
    stream_before = CALL_COUNT["stream"]
    w.read_score_notes_for_reference_audio(["http://fake/page1"], "clarinet", "fake-key",
                                            budget=w.PaidCallBudget(w.MEDIANT_MAX_REFERENCE_AUDIO_SPEND_USD))
    check("two separate calls each get a fresh budget (not cumulative exhaustion)",
          f"{calls_per_read} new stream calls", CALL_COUNT["stream"] == stream_before + calls_per_read,
          f"stream calls before={stream_before} after={CALL_COUNT['stream']}")

    # 11e. _generate_reference_audio's own integration: budget exhausted on
    # the fresh read (19 pages, same shape as 11b -- a single page/row now
    # fits under the default budget per the fix, so this needs a batch big
    # enough to still genuinely exhaust it), but a legacy `score` fallback
    # is present in the body -> existing fallback logic (unchanged by this
    # fix) must still produce real output, not an error, using zero
    # additional paid calls.
    COUNT_TOKENS_CONFIG["input_tokens"] = REALISTIC_SCORE_BATCH_INPUT_TOKENS
    stream_before = CALL_COUNT["stream"]
    fallback_score = {"measures": [{"number": 1, "notes": [
        {"pitch": "C4", "beat": 1.0, "duration_beats": 1.0}]}]}
    resp = w._generate_reference_audio({
        "instrument": "clarinet", "bpm": 120,
        "score_urls": many_pages, "anthropic_api_key": "fake-key",
        "score": fallback_score,
    })
    check("_generate_reference_audio: budget-exhausted fresh read falls back to the legacy "
          "score, same existing fallback logic, no crash", "no error", not resp.get("error"), str(resp)[:200])
    check("_generate_reference_audio: the exhausted fresh-read attempt still made zero "
          "generation calls", "0 new calls", CALL_COUNT["stream"] == stream_before,
          f"stream calls before={stream_before} after={CALL_COUNT['stream']}")

    # 11f. No fallback available at all -> a clean, honest error, not a crash
    # and not a silently-empty "success".
    COUNT_TOKENS_CONFIG["input_tokens"] = REALISTIC_SCORE_BATCH_INPUT_TOKENS
    resp_no_fallback = w._generate_reference_audio({
        "instrument": "clarinet", "bpm": 120,
        "score_urls": many_pages, "anthropic_api_key": "fake-key",
    })
    check("_generate_reference_audio: budget-exhausted with NO fallback score returns a "
          "clean error, not a crash or silent success",
          "score with at least one measure is required",
          resp_no_fallback.get("error") == "score with at least one measure is required",
          str(resp_no_fallback))
finally:
    w.sniff_score_kind = _orig_sniff
    sys.modules["httpx"].Client = _orig_httpx_client
    COUNT_TOKENS_CONFIG["input_tokens"] = 1200  # restore the file's own default

# ── 12. get_measure_positions_gemini was a REAL paid Gemini call with NO ──
# budget wiring at all (its own raw httpx POST bypassed reserve_gemini_call_
# budget/PaidCallBudget entirely) -- invisible to both the admission gate
# and any later accounting of what a take actually cost. P0 cost directive
# fix: wired through the same reserve/settle pattern evaluate_with_gemini
# already uses. Reuses the module-level Gemini fake (GEMINI_CALL_COUNT /
# GEMINI_COUNT_CONFIG / _FakeHttpxClient) already active on sys.modules["httpx"].
GEMINI_CALL_COUNT["count_tokens"] = 0
GEMINI_CALL_COUNT["generate"] = 0
GEMINI_COUNT_CONFIG["should_fail"] = False

exhausted_budget = w.PaidCallBudget(0.0)
positions_blocked = w.get_measure_positions_gemini(b"fake-page-bytes", "image/jpeg", "fake-key", budget=exhausted_budget)
check("get_measure_positions_gemini: a budget-exhausted call fails closed to {} "
      "(same empty-dict contract as every other failure mode here)",
      "{}", positions_blocked == {}, str(positions_blocked))
check("get_measure_positions_gemini: an exhausted budget makes zero real generate calls",
      "generate calls=0", GEMINI_CALL_COUNT["generate"] == 0, f"got {GEMINI_CALL_COUNT['generate']}")

funded_budget = w.PaidCallBudget(10.0)
w.get_measure_positions_gemini(b"fake-page-bytes", "image/jpeg", "fake-key", budget=funded_budget)
check("get_measure_positions_gemini: a funded budget lets the real call proceed",
      "generate calls=1", GEMINI_CALL_COUNT["generate"] == 1, f"got {GEMINI_CALL_COUNT['generate']}")
check("get_measure_positions_gemini: the budget was actually debited for this call "
      "(it is no longer invisible to per-take accounting)",
      "< $10.00 remaining", funded_budget.remaining_usd() < 10.0,
      f"remaining=${funded_budget.remaining_usd():.4f}")
check("get_measure_positions_gemini: budget=None (no tracking) behaves exactly as before",
      "no crash", w.get_measure_positions_gemini(b"fake-page-bytes", "image/jpeg", "fake-key") is not None,
      "")

# ── report ──
width = max(len(r[0]) for r in ROWS) + 2
print("\n" + "=" * (width + 40))
print("COST CONTROL".ljust(width) + "EXPECTED".ljust(20) + "RESULT")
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
