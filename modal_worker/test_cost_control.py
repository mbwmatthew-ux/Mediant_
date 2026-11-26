#!/usr/bin/env python3
"""
Zero-cost verification for the P0 cost-control fix (2026-11-26).

Reproduces the real incident's shape -- a batch of pending
resolve_measure_disagreement calls, each a real Claude call in production --
without ever making a network call: resolve_measure_disagreement's and
_call_claude_score_batch's budget gate runs BEFORE `anthropic.Anthropic` is
even constructed, so the exhausted-budget path needs no mock at all, and the
within-budget path uses a fake Anthropic client with a canned, fixed usage
response so the real reserve -> call -> settle cycle is exercised exactly,
with a known, deterministic actual cost.

Run: python3 modal_worker/test_cost_control.py
"""
import sys, os, types, json, re, threading
from unittest.mock import MagicMock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
for _n in ["modal", "torch", "torchcrepe", "librosa", "soundfile", "music21",
           "requests", "scipy", "scipy.signal", "pretty_midi", "mido", "httpx"]:
    sys.modules.setdefault(_n, MagicMock())
import numpy as np                                     # noqa: E402
sys.modules["numpy"] = np

# Fake Anthropic client: supports both .messages.create (compare_and_coach_claude's
# coaching call) and .messages.stream (the score-batch / resolution calls), each
# returning a fixed, known usage so settle() is checked against an exact number,
# not just "some positive amount". A call counter proves the budget gate actually
# stops dispatch, not merely cost accounting after the fact.
CALL_COUNT = {"create": 0, "stream": 0}
STREAM_USAGE = {"input_tokens": 1000, "output_tokens": 500}  # fixed per fake call


class _FakeUsage:
    def __init__(self, input_tokens, output_tokens):
        self.input_tokens = input_tokens
        self.output_tokens = output_tokens


class _FakeBlock:
    def __init__(self, text):
        self.type = "text"
        self.text = text


class _FakeMessage:
    def __init__(self, text, usage, model="claude-sonnet-5"):
        self.content = [_FakeBlock(text)]
        self.usage = usage
        self.model = model
        self.stop_reason = "end_turn"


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
    def create(self, **kw):
        CALL_COUNT["create"] += 1
        prompt = kw["messages"][0]["content"]
        idxs = [int(x) for x in re.findall(r'^\[(\d+)\] ', prompt, re.M)]
        return _FakeMessage(
            json.dumps({"coaching": [{"i": i, "title": f"T{i}", "body": "A. B."} for i in idxs]}),
            _FakeUsage(1000, 500))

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
per_call_reserve = w.estimate_claude_call_cost_usd(num_images=1, prompt_chars=200, max_output_tokens=2000)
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
funded_coach_budget = w.PaidCallBudget(3.50)  # the real default
flags_normal = w.compare_and_coach_claude(
    score=sc, aligned=aligned, alignment_ranges=ranges, tempo={"bpm": 120},
    piece_title="Diag", composer="X", instrument="clarinet",
    gemini_assessment=dict(EMPTY_GEMINI), anthropic_api_key="fake-key",
    beats_per_measure=BPM_M, start_measure=START, end_measure=END,
    dtw_verified=True, budget=funded_coach_budget)
check("a normally-funded analysis still gets the real coaching call", "create calls=1",
      CALL_COUNT["create"] == 1, f"got {CALL_COUNT['create']}")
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
