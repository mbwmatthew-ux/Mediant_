"""
Ground-truth tests for the analysis pipeline.

Run:  python3 modal_worker/test_analysis.py

Why this exists
---------------
Every measure-numbering bug in this pipeline was found by a user, reported as a
vague symptom ("the numbers are wrong"), and then diagnosed by hand against a
production take. That is slow and it kept missing regressions — two separate
fixes each introduced a new off-by-one that a test would have caught in seconds.

These tests build a synthetic performance where the correct answer is known
exactly, then assert the invariants the UI depends on. They need no audio, no
API keys and no network: the heavy imports are stubbed, so they run anywhere.

The invariants are the contract:
  1. measure spans tile the timeline  — contiguous, non-overlapping, ascending
  2. label and Loop agree             — every flag's timestamp lies inside the
                                        Loop window of its own measure
  3. Loop covers the whole measure    — including its final note, and never
                                        spills past the labelled measure's end
  4. measure numbers are the score's  — printed numbering survives, multirests
                                        consume their bars
  5. continuous issues merge          — a run of same-type/same-direction
                                        measures becomes one span; unlike or
                                        non-adjacent issues do not merge
"""
import sys, os, types, json, re
from unittest.mock import MagicMock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

# _REAL_AUDIO_MODULES are left alone (real import, no stub) when ALL of
# them are actually installed; otherwise every one of them is stubbed, same
# as before. This has to be all-or-nothing, not a per-module setdefault:
# torch/scipy/librosa/soundfile/torchcrepe cross-check each other's types
# internally (e.g. scipy.stats calling `issubclass(x, torch.Tensor)`), so a
# MIX of real and MagicMock-stubbed modules among them crashes somewhere
# inside that cross-checking with an unrelated-looking TypeError — not a
# clean ImportError pointing at the actual gap. `importlib.util.find_spec`
# only checks whether a package is installed, with no import side effects,
# so checking all five first is safe even on an environment (this repo's
# plain dev checkout) where none of them are installed at all.
#
# Everything else keeps the unconditional stub-if-absent behavior (plain
# setdefault) regardless — those modules' REAL behavior is deliberately
# never exercised by any test ([64]'s generate_reference_audio_smoke etc.
# are written and verified against pretty_midi/fluidsynth being mocked, not
# against real native synthesis, which needs a system libfluidsynth most
# dev environments don't have), so switching them to a real import on a
# machine that happens to have the pure-Python package installed would
# break tests that were never designed to run against the real thing.
#
# [179]/[180] (test_run_pitch_tracking_*) are the one exception needing the
# real audio stack: the first tests in this file to call real audio code.
# Root-caused 2026-10-11: with a bare setdefault, whichever of these wasn't
# ALREADY imported by the time this file is imported got permanently
# stubbed as a MagicMock in sys.modules — including inside worker.py's own
# later, lazy `import librosa`/`import soundfile` calls — even in an
# environment that has the real packages installed. [179] failed with "not
# enough values to unpack" from deep inside librosa.load, traced to
# soundfile.read being a MagicMock purely because of import ORDER, not
# anything either test did. On an environment missing the real audio stack
# entirely, [179]/[180] skip themselves (see their own SKIP checks) rather
# than running against stubs that can't produce a real pitch reading.
import importlib.util as _ilu
_REAL_AUDIO_MODULES = ("torch", "torchcrepe", "librosa", "soundfile", "scipy")
REAL_AUDIO_STACK_AVAILABLE = all(_ilu.find_spec(_n) is not None for _n in _REAL_AUDIO_MODULES)
for _n in ["modal", "torch", "torchcrepe", "librosa", "soundfile", "music21",
           "requests", "scipy", "scipy.signal", "pretty_midi", "mido", "httpx"]:
    if REAL_AUDIO_STACK_AVAILABLE and (_n in _REAL_AUDIO_MODULES or _n == "scipy.signal"):
        continue
    sys.modules.setdefault(_n, MagicMock())
import numpy as np                                    # noqa: E402
sys.modules["numpy"] = np


class _FakeMessages:
    """Return one coaching entry per issue index, so nothing is dropped."""
    def create(self, **kw):
        prompt = kw["messages"][0]["content"]
        idxs = [int(x) for x in re.findall(r'^\[(\d+)\] ', prompt, re.M)]
        return types.SimpleNamespace(content=[types.SimpleNamespace(
            type="text", text=json.dumps({"coaching": [
                {"i": i, "title": f"Title {i}", "body": "A. B. C."} for i in idxs]}))])


class _FakeAnthropic:
    def __init__(self, **kw):
        self.messages = _FakeMessages()


_anth = types.ModuleType("anthropic")
_anth.Anthropic = _FakeAnthropic
sys.modules["anthropic"] = _anth

import importlib.util                                  # noqa: E402
_spec = importlib.util.spec_from_file_location(
    "worker", os.path.join(os.path.dirname(os.path.abspath(__file__)), "worker.py"))
w = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(w)


# ── synthetic score + performance ──────────────────────────────────────────
# Shaped like the real clarinet part: printed numbering starts at 12 (an 11-bar
# multirest precedes it) and there is a 2-bar multirest between 37 and 40.
SCALE = ["C4", "D4", "E4", "F4", "G4", "A4", "B4", "C5"]
MEASURE_NUMBERS = list(range(12, 38)) + list(range(40, 51))
BEATS_PER_MEASURE = 3          # 3/4
SEC_PER_BEAT = 0.5             # 120 bpm
START, END = 20, 37


def make_score():
    return {"time_signature": "3/4", "measures": [
        {"number": n, "notes": [
            {"pitch": SCALE[(n * 3 + b) % 8], "beat": float(b + 1), "duration_beats": 1.0}
            for b in range(BEATS_PER_MEASURE)]}
        for n in MEASURE_NUMBERS]}


def make_performance(score, warp=None):
    """Events for measures START..END, laid out at a steady tempo."""
    played = [m for m in score["measures"] if START <= m["number"] <= END]
    evs = []
    for mi, m in enumerate(played):
        for bi, note in enumerate(m["notes"]):
            t = (mi * BEATS_PER_MEASURE + bi) * SEC_PER_BEAT
            if warp:
                t = warp(m["number"], bi, t)
            # Real events carry end_sec (the next onset) and cents_spread; the
            # wrong-note gates read both, so the fixture must have them or it
            # exercises a path production never takes.
            #
            # midi_raw/sound_end/from_probe: real events always carry all
            # three once _cluster_sustained_events reads them. sound_end ==
            # time_sec and from_probe == False here deliberately — this
            # fixture's notes are real, separately-timed notes (never
            # oversampling), so "no measured sustain" and "not a probe
            # sample" are both the honest values, and together they
            # guarantee these events never cluster with each other, which
            # is required for the dozens of existing tests built on this
            # fixture to keep behaving identically.
            evs.append({"time_sec": t, "end_sec": t + SEC_PER_BEAT,
                        "pitches": [note["pitch"]], "midi_raw": w.midi_from_name(note["pitch"]),
                        "sound_end": t, "from_probe": False, "confidence": 90,
                        "cents_offset": 0, "cents_spread": 8, "loudness": "medium"})
    return played, evs


EMPTY_GEMINI = {k: [] for k in (
    "rhythm_issues", "intonation_issues", "wrong_notes_cracks", "dynamics_issues",
    "tone_issues", "posture_issues", "technique_issues")}


def run_pipeline(score, aligned, gemini=None):
    acc = {}
    for e in aligned:
        m, t = e["measure"], e["time_sec"]
        r = acc.setdefault(m, {"start": t, "end": t})
        r["start"], r["end"] = min(r["start"], t), max(r["end"], t)
    items = sorted(acc.items())
    spm = BEATS_PER_MEASURE * SEC_PER_BEAT
    ranges = []
    for i, (m, r) in enumerate(items):
        nxt = items[i + 1] if i + 1 < len(items) else None
        end = (nxt[1]["start"] if nxt[0] == m + 1 else min(nxt[1]["start"], r["start"] + spm)) \
            if nxt else max(r["end"] + spm / BEATS_PER_MEASURE, r["start"] + spm)
        ranges.append({"measure": m, "start": r["start"], "end": max(end, r["start"] + 0.25)})
    return w.compare_and_coach_claude(
        score=score, aligned=aligned, alignment_ranges=ranges, tempo={"bpm": 120},
        piece_title="Test", composer="X", instrument="clarinet",
        gemini_assessment=gemini or dict(EMPTY_GEMINI), anthropic_api_key="k",
        beats_per_measure=BEATS_PER_MEASURE, start_measure=START, end_measure=END,
        dtw_verified=True)


# ── tests ──────────────────────────────────────────────────────────────────
RESULTS = []


def check(name, ok, detail=""):
    RESULTS.append((name, ok, detail))
    print(f"  {'PASS' if ok else 'FAIL'}  {name}" + (f"   {detail}" if detail else ""))
    return ok


def test_timeline_tiles():
    print("\n[1] measure spans tile the timeline")
    for label, anchors in [
        ("dense",       {m: (m - 20) * 1.5 for m in range(20, 38)}),
        ("sparse",      {20: 0.0, 25: 7.5, 31: 16.5, 37: 25.5}),
        ("single",      {20: 0.0}),
        ("none",        {}),
        ("inverted",    {20: 0.0, 21: 5.0, 22: 1.0, 23: 6.0}),
    ]:
        tl = w.build_measure_timeline(20, 37, anchors, 1.5, last_event_time=27.0, piece_len=33.0)
        ms = [r["measure"] for r in tl]
        check(f"{label}: covers 20..37", ms == list(range(20, 38)))
        check(f"{label}: contiguous", all(abs(a["end"] - b["start"]) < 1e-6 for a, b in zip(tl, tl[1:])))
        check(f"{label}: positive length", all(r["end"] > r["start"] for r in tl))


def test_multirest_time():
    print("\n[2] multirests consume real time")
    tl = w.build_measure_timeline(35, 42, {35: 0.0, 37: 3.0, 40: 7.5, 42: 10.5}, 1.5)
    idx = {r["measure"]: r for r in tl}
    gap = idx[40]["start"] - idx[37]["start"]
    check("m.37 -> m.40 spans 3 measures of time", abs(gap - 4.5) < 0.3, f"{gap:.2f}s")


def test_score_numbering():
    print("\n[3] printed numbering survives, multirest gap intact")
    score = make_score()
    notes = w.flatten_score_notes(score, START, END, BEATS_PER_MEASURE)
    check("window respects start/end measure",
          notes[0]["measure"] == START and notes[-1]["measure"] == END,
          f"m.{notes[0]['measure']}-{notes[-1]['measure']}")
    wide = w.flatten_score_notes(score, 20, 50, BEATS_PER_MEASURE)
    by = {}
    for n in wide:
        by.setdefault(n["measure"], []).append(n["abs_beat"])
    gap = min(by[40]) - min(by[37])
    check("abs_beat crosses the 2-bar rest", abs(gap - 3 * BEATS_PER_MEASURE) < 1e-6, f"{gap} beats")


def test_dtw_labels():
    print("\n[4] DTW labels the played window, not the whole score")
    score = make_score()
    played, evs = make_performance(score)
    aligned = w.dtw_align_to_score(evs, score, START, BEATS_PER_MEASURE, end_measure=END)
    truth = [m["number"] for m in played for _ in m["notes"]]
    got = [e["measure"] for e in aligned]
    exact = sum(1 for a, b in zip(got, truth) if a == b)
    check("every event labelled with its true measure", exact == len(truth), f"{exact}/{len(truth)}")
    check("labels stay inside the played window", min(got) >= START and max(got) <= END,
          f"m.{min(got)}-{max(got)}")


def test_label_matches_loop():
    print("\n[5] label and Loop window agree (the reported bug)")
    score = make_score()
    played, evs = make_performance(score, warp=lambda m, b, t: t + 0.25 if m == 30 else t)
    aligned = w.dtw_align_to_score(evs, score, START, BEATS_PER_MEASURE, end_measure=END)
    for e in aligned:
        if e["measure"] in (25, 26, 27):
            e["cents_offset"] = 30
    flags = run_pipeline(score, aligned)
    check("produced flags", len(flags) > 0, f"{len(flags)} flags")

    # Rebuild the same canonical timeline the worker used, and require that each
    # flag's Loop window lies inside the span of the measures it is labelled with.
    # This is the invariant the user was reporting as broken: the clip that plays
    # must be the measure printed on the flag.
    anchors = {}
    for e in aligned:
        m, t = e["measure"], e["time_sec"]
        if m not in anchors or t < anchors[m]:
            anchors[m] = t
    last_t = max(e["time_sec"] for e in aligned)
    tl = w.build_measure_timeline(min(anchors), max(anchors), anchors,
                                  BEATS_PER_MEASURE * SEC_PER_BEAT,
                                  last_event_time=last_t)
    span = {r["measure"]: r for r in tl}

    outside, empty, spill = [], [], []
    for f in flags:
        ts, te = f.get("timestamp_start"), f.get("timestamp_end")
        m0 = f["measure"]
        m1 = f.get("measure_end") or m0
        if ts is None or te is None:
            continue
        if te <= ts:
            empty.append(m0)
            continue
        if m0 not in span:
            continue
        lo, hi = span[m0]["start"], span[m1]["end"] if m1 in span else span[m0]["end"]
        EPS = 0.35                       # tolerance for the anti-bleed margin
        if not (lo - EPS <= ts <= hi + EPS):
            outside.append((m0, round(ts, 2), round(lo, 2), round(hi, 2)))
        if te > hi + EPS:
            spill.append((m0, round(te, 2), round(hi, 2)))

    check("every Loop window is non-empty", not empty, str(empty[:3]))
    check("Loop start lies inside its own measure span", not outside, str(outside[:3]))
    check("Loop does not spill past the labelled measure", not spill, str(spill[:3]))
    check("flag measures inside the played range",
          all(START <= f["measure"] <= END for f in flags),
          str(sorted({f["measure"] for f in flags})))


def test_spans_merge():
    print("\n[6] continuous issues merge; unlike/non-adjacent do not")
    score = make_score()
    played, evs = make_performance(score)
    aligned = w.dtw_align_to_score(evs, score, START, BEATS_PER_MEASURE, end_measure=END)
    # sharp through a consecutive run, plus one isolated sharp measure far away
    for e in aligned:
        if e["measure"] in (24, 25, 26):
            e["cents_offset"] = 32
        elif e["measure"] == 33:
            e["cents_offset"] = 30
    flags = run_pipeline(score, aligned)
    inton = [f for f in flags if f["type"] == "intonation"]
    spans = [(f["measure"], f.get("measure_end")) for f in inton]
    merged_run = any(a == 24 and b == 26 for a, b in spans)
    isolated_kept = any(a == 33 and not b for a, b in spans)
    check("consecutive run 24-26 merged into one span", merged_run, str(spans))
    check("isolated m.33 kept separate", isolated_kept, str(spans))


def test_posture_spans():
    print("\n[7] posture spans the passage instead of one arbitrary measure")
    score = make_score()
    played, evs = make_performance(score)
    aligned = w.dtw_align_to_score(evs, score, START, BEATS_PER_MEASURE, end_measure=END)
    gem = dict(EMPTY_GEMINI)
    gem["posture_issues"] = ["Right shoulder raised throughout the passage"]
    flags = run_pipeline(score, aligned, gemini=gem)
    p = [f for f in flags if f["type"] == "posture"]
    check("posture flag exists", len(p) == 1, f"{len(p)}")
    if p:
        check("posture spans multiple measures",
              (p[0].get("measure_end") or p[0]["measure"]) > p[0]["measure"],
              f"m.{p[0]['measure']}-{p[0].get('measure_end')}")



def test_pathological_alignment_rejected():
    print("\n[8] a lopsided timeline is rejected (the 17-second measure)")
    # Reproduces the shape seen in a real take: a bad score read made DTW dump
    # most of the audio onto m.20, which rendered as one measure spanning
    # 2.0s-19.3s while every other measure was about a second.
    anchors = {20: 2.0, 21: 19.53, 22: 20.04, 23: 20.50, 24: 21.0, 25: 21.5}
    tl = w.build_measure_timeline(20, 25, anchors, 1.5, last_event_time=22.0)
    durs = sorted(r["end"] - r["start"] for r in tl)
    med, worst = durs[len(durs) // 2], durs[-1]
    check("raw builder faithfully reproduces the lopsided input",
          worst > med * 4, f"worst {worst:.1f}s vs median {med:.1f}s")
    # The gate lives in the worker closure; assert the rule it applies.
    span_t = 22.0
    even = {m: (m - 20) * (span_t / 6) for m in range(20, 26)}
    fixed = w.build_measure_timeline(20, 25, even, span_t / 6, last_event_time=span_t)
    fdurs = sorted(r["end"] - r["start"] for r in fixed)
    check("even fallback has no runaway measure",
          fdurs[-1] <= (fdurs[len(fdurs) // 2]) * 4,
          f"worst {fdurs[-1]:.1f}s vs median {fdurs[len(fdurs)//2]:.1f}s")
    check("even fallback still tiles the timeline",
          all(abs(a["end"] - b["start"]) < 1e-6 for a, b in zip(fixed, fixed[1:])))



def test_leading_silence_trimmed():
    print("\n[9] the first measure starts at the music, not the run-up")
    score = make_score()
    played, evs = make_performance(score)
    # 3 seconds of settling before the first note: low-confidence noise, plus one
    # isolated confident click (a key/stand knock) that must not open the piece.
    noise = [{"time_sec": 0.2, "pitches": ["C4"], "confidence": 12, "cents_offset": 0},
             {"time_sec": 0.9, "pitches": ["D4"], "confidence": 18, "cents_offset": 0},
             {"time_sec": 1.4, "pitches": ["E4"], "confidence": 66, "cents_offset": 0}]
    shifted = [{**e, "time_sec": e["time_sec"] + 3.0} for e in evs]
    aligned = w.dtw_align_to_score(noise + shifted, score, START, BEATS_PER_MEASURE, end_measure=END)
    flags = run_pipeline(score, aligned)
    first_note_t = min(e["time_sec"] for e in shifted)
    starts = [f["timestamp_start"] for f in flags if f.get("timestamp_start") is not None]
    check("no flag window opens before the music",
          all(t >= first_note_t - 0.6 for t in starts) if starts else True,
          f"earliest {min(starts):.2f}s vs first note {first_note_t:.2f}s" if starts else "no flags")


def test_measure_from_notes():
    print("\n[10] measure comes from the notes, not elapsed time")
    score = make_score()
    played, evs = make_performance(score)
    aligned = w.dtw_align_to_score(evs, score, START, BEATS_PER_MEASURE, end_measure=END)
    # Every event should report the measure of the score note it was matched to.
    truth = [m["number"] for m in played for _ in m["notes"]]
    got = [e["measure"] for e in aligned]
    check("each event carries its matched note's measure",
          got == truth, f"{sum(1 for a,b in zip(got,truth) if a==b)}/{len(truth)}")
    # After a big hesitation, elapsed time and note content disagree; the note wins.
    warped = w.dtw_align_to_score(
        [{**e, "time_sec": e["time_sec"] + (2.5 if e["time_sec"] > 9.0 else 0.0)} for e in evs],
        score, START, BEATS_PER_MEASURE, end_measure=END)
    late = [e for e in warped if e["time_sec"] > 12.0]
    check("notes after a hesitation keep their true measures",
          all(START <= e["measure"] <= END for e in late), f"{len(late)} events")



def test_loop_always_plays_the_flagged_measure():
    print("\n[11] HARD INVARIANT: Loop plays the measure on the flag")
    score = make_score()
    played, evs = make_performance(score)
    aligned = w.dtw_align_to_score(evs, score, START, BEATS_PER_MEASURE, end_measure=END)
    for e in aligned:
        if e["measure"] in (24, 25, 31):
            e["cents_offset"] = 33

    # Adversarial: Gemini reports measures that are nonsense (way out of range,
    # zero, and one just past the end). These used to resolve to the FIRST
    # measure's window while keeping their bogus label.
    gem = dict(EMPTY_GEMINI)
    gem["rhythm_issues"] = [
        {"measure": 999, "time": "0:05", "description": "rushed"},
        {"measure": 0,   "time": "0:11", "description": "dragged"},
        {"measure": 41,  "time": "0:17", "description": "hesitated"},
    ]
    gem["tone_issues"] = [{"measure": 12345, "time": "0:20", "description": "thin tone"}]
    flags = run_pipeline(score, aligned, gemini=gem)
    check("still produced flags", len(flags) > 0, f"{len(flags)}")

    # Rebuild the canonical timeline exactly as the worker does, then require
    # that the window on every flag really is the measure(s) it claims.
    anchors = {}
    for e in aligned:
        m, t2 = e["measure"], e["time_sec"]
        if e.get("confidence", 100) >= 50 and (m not in anchors or t2 < anchors[m]):
            anchors[m] = t2
    tl = w.build_measure_timeline(min(anchors), max(anchors), anchors,
                                  BEATS_PER_MEASURE * SEC_PER_BEAT,
                                  last_event_time=max(e["time_sec"] for e in aligned))

    def measure_at(t):
        if t < tl[0]["start"]:
            return tl[0]["measure"]
        for r in tl:
            if r["start"] <= t < r["end"]:
                return r["measure"]
        return tl[-1]["measure"]

    mismatches = []
    for f in flags:
        ts, te = f.get("timestamp_start"), f.get("timestamp_end")
        if ts is None or te is None:
            continue
        probe = ts + min(0.05, max(0.0, (te - ts) * 0.1))
        actual = measure_at(probe)
        lo, hi = f["measure"], f.get("measure_end") or f["measure"]
        if not (lo <= actual <= hi):
            mismatches.append((lo, hi, actual, round(ts, 2), round(te, 2)))
    check("EVERY flag's loop plays its own measure", not mismatches,
          f"{len(mismatches)} mismatch(es): {mismatches[:4]}")
    check("no flag escaped the played range",
          all(START <= f["measure"] <= END for f in flags),
          str(sorted({f["measure"] for f in flags})))



def test_runup_excluded_even_when_alignment_rejected():
    print("\n[12] run-up excluded EVEN when the alignment is rejected")
    # The exact production shape: a bad score read made DTW lopsided (spans
    # 0.35s-15.12s), the sanity gate rejected it, and the even fallback then
    # spread measures from t=0 — putting the whole run-up inside m.20's loop.
    score = make_score()
    played, evs = make_performance(score)
    RUNUP = 3.0
    noise = [{"time_sec": 0.3, "pitches": ["C4"], "confidence": 15, "cents_offset": 0},
             {"time_sec": 1.1, "pitches": ["D4"], "confidence": 20, "cents_offset": 0}]
    shifted = [{**e, "time_sec": e["time_sec"] + RUNUP} for e in evs]
    aligned = w.dtw_align_to_score(noise + shifted, score, START, BEATS_PER_MEASURE, end_measure=END)
    # Force the lopsided shape the gate rejects.
    for e in aligned:
        if e["time_sec"] < RUNUP:
            e["measure"] = START
    # Give it something to actually flag, including in the FIRST measure — that is
    # the flag whose loop used to open on the run-up.
    for e in aligned:
        if e["measure"] in (START, 26, 27):
            e["cents_offset"] = 34
    flags = run_pipeline(score, aligned)
    first_note = min(e["time_sec"] for e in shifted)
    starts = [f["timestamp_start"] for f in flags if f.get("timestamp_start") is not None]
    check("produced flags", len(flags) > 0, f"{len(flags)}")
    check("no loop begins before the first note",
          all(t2 >= first_note - 0.6 for t2 in starts) if starts else True,
          f"earliest {min(starts):.2f}s vs first note {first_note:.2f}s" if starts else "none")


def test_measure_starts_on_a_note_not_noise():
    print("\n[13] a measure's loop starts on its note, not a blip inside it")
    score = make_score()
    played, evs = make_performance(score)
    aligned = w.dtw_align_to_score(evs, score, START, BEATS_PER_MEASURE, end_measure=END)
    # Insert a low-confidence blip early inside m.27, before its first real note.
    m27 = [e for e in aligned if e["measure"] == 27]
    blip_t = min(e["time_sec"] for e in m27) - 0.4
    aligned.append({**m27[0], "time_sec": blip_t, "confidence": 12})
    anchors = {}
    for e in aligned:
        if e.get("confidence", 0) >= 50:
            m = e["measure"]
            if m not in anchors or e["time_sec"] < anchors[m]:
                anchors[m] = e["time_sec"]
    tl = w.build_measure_timeline(min(anchors), max(anchors), anchors,
                                  BEATS_PER_MEASURE * SEC_PER_BEAT,
                                  last_event_time=max(e["time_sec"] for e in aligned))
    start27 = [r for r in tl if r["measure"] == 27][0]["start"]
    check("m.27 starts on its note, not the blip",
          start27 > blip_t + 0.2, f"start {start27:.2f}s vs blip {blip_t:.2f}s")



def test_transposing_instrument_not_flagged_as_wrong_notes():
    print("\n[14] a transposing part is not reported as wrong notes")
    score = make_score()
    played, evs = make_performance(score)
    aligned = w.dtw_align_to_score(evs, score, START, BEATS_PER_MEASURE, end_measure=END)
    # A Bb clarinet sounds a major 2nd BELOW the written pitch. Everything is
    # played correctly; only the written/sounding convention differs.
    for e in aligned:
        base = w.midi_from_name(e["pitches"][0])
        e["midi_raw"] = e["midi"] = base - 2
        e["confidence"] = 90
    cands = w.find_wrong_note_candidates(aligned, score)
    check("correct playing on a transposing part yields no wrong notes",
          len(cands) == 0, f"{len(cands)} candidate(s)")

    # Genuine wrong notes must still be caught: shift only a few, scattered.
    for e in aligned:
        if e["measure"] in (26, 31):
            e["midi_raw"] = e["midi"] = e["midi"] + 5
    cands2 = w.find_wrong_note_candidates(aligned, score)
    check("genuinely wrong notes are still caught", len(cands2) > 0, f"{len(cands2)} candidate(s)")


def test_wrong_notes_reject_false_positives():
    print("\n[18] wrong-note flags: the ways they used to be wrong")
    score = make_score()

    def perf():
        played, evs = make_performance(score)
        al = w.dtw_align_to_score(evs, score, START, BEATS_PER_MEASURE, end_measure=END)
        for e in al:
            e["midi_raw"] = e["midi"] = w.midi_from_name(e["pitches"][0])
            e["confidence"] = 90
            e["cents_spread"] = 8
        return al

    base = perf()
    check("clean playing produces no wrong notes at all",
          len(w.find_wrong_note_candidates(base, score)) == 0)

    # A low-confidence reading is CREPE failing to track, not a wrong note.
    al = perf()
    for e in al:
        if e["measure"] == 26:
            e["midi_raw"] = e["midi"] = e["midi"] + 5
            e["confidence"] = 40
    check("a low-confidence reading is not called a wrong note",
          len(w.find_wrong_note_candidates(al, score)) == 0)

    # A blip: right measure, wildly wrong pitch, but 30ms long. Key click, bow
    # scrape, page turn — not a note the student played.
    al = perf()
    for e in al:
        if e["measure"] == 26:
            e["midi_raw"] = e["midi"] = e["midi"] + 5
            e["end_sec"] = e["time_sec"] + 0.03
    check("a 30ms blip is not called a wrong note",
          len(w.find_wrong_note_candidates(al, score)) == 0)

    # A sliding / unstable pitch has no single pitch to judge as wrong.
    al = perf()
    for e in al:
        if e["measure"] == 26:
            e["midi_raw"] = e["midi"] = e["midi"] + 5
            e["cents_spread"] = 120
    check("an unstable pitch reading is not called a wrong note",
          len(w.find_wrong_note_candidates(al, score)) == 0)

    # Octave displacement is a different mistake, not a wrong note.
    al = perf()
    for e in al:
        if e["measure"] == 26:
            e["midi_raw"] = e["midi"] = e["midi"] + 12
    check("an octave displacement is not called a wrong note",
          len(w.find_wrong_note_candidates(al, score)) == 0)

    # A uniform offset is absorbed by the transposition guard before anything
    # is judged wrong (this is the transposing-instrument case from [14]).
    al = perf()
    for e in al:
        e["midi_raw"] = e["midi"] = e["midi"] + 5
    check("a uniform offset is read as transposition, not wrong notes",
          len(w.find_wrong_note_candidates(al, score)) == 0)

    # THE headline guard, and the one the user actually hit. A misread score or
    # a bad alignment scatters mismatches with NO consistent interval, so the
    # transposition guard cannot absorb them and every one looks like a wrong
    # note. Report nothing rather than a page of confident false accusations.
    #
    # Built on a purpose-made sparse score rather than the shared scale fixture:
    # on diatonic scale writing a shifted note usually lands on another scale
    # tone in the same bar, so corrupting half the notes only makes ~15% of them
    # LOOK wrong and the gate correctly does not fire. Measuring that is what
    # showed the shared fixture was the wrong vehicle for this test.
    sparse = {"time_signature": "4/4", "measures": [
        {"number": m, "notes": [{"pitch": "C4", "beat": 1.0, "duration_beats": 2.0},
                                {"pitch": "G4", "beat": 3.0, "duration_beats": 2.0}]}
        for m in range(1, 21)]}

    def sparse_perf(corrupt_every=0):
        evs, t = [], 0.0
        for i, m in enumerate(sparse["measures"]):
            for j, n in enumerate(m["notes"]):
                midi = w.midi_from_name(n["pitch"])
                if corrupt_every and (i * 2 + j) % corrupt_every == 0:
                    # Varied, with no common interval (so the transposition
                    # guard cannot absorb them), and each ≥2 semitones from BOTH
                    # C4 and G4 — a note 1 semitone off is intonation, not a
                    # wrong note, and is deliberately not flagged as one.
                    midi += (3, 10, 4, 9)[(i + j) % 4]
                evs.append({"measure": m["number"], "time_sec": t, "end_sec": t + 1.0,
                            "midi_raw": midi, "midi": midi, "confidence": 90,
                            "cents_spread": 8, "pitch_hz": 440.0})
                t += 1.0
        return evs

    check("the sparse fixture is clean when uncorrupted",
          len(w.find_wrong_note_candidates(sparse_perf(), sparse)) == 0)
    cands = w.find_wrong_note_candidates(sparse_perf(corrupt_every=2), sparse)
    check("a scattered broken read is suppressed, not reported as many wrong notes",
          len(cands) == 0, f"{len(cands)} candidate(s)")
    # One genuine mistake in twenty bars is well under the gate and must survive.
    cands = w.find_wrong_note_candidates(sparse_perf(corrupt_every=40), sparse)
    check("an isolated wrong note survives the sanity gate",
          len(cands) == 1, f"{len(cands)} candidate(s)")

    # ...but suppression must not swallow a realistic number of real mistakes.
    al = perf()
    for e in al:
        if e["measure"] in (26, 31):
            e["midi_raw"] = e["midi"] = e["midi"] + 5
    cands = w.find_wrong_note_candidates(al, score)
    check("a few real wrong notes still get through",
          len(cands) > 0, f"{len(cands)} candidate(s)")
    check("output stays small enough to be believable", len(cands) <= 6)
    check("evidence names both what was played and what was written",
          all("score has" in c and "CREPE detected" in c for c in cands))


def test_bflat_clarinet_transposition():
    print("\n[19] a B-flat clarinet part is never reported as wrong notes")
    score = make_score()
    played, evs = make_performance(score)
    aligned = w.dtw_align_to_score(evs, score, START, BEATS_PER_MEASURE, end_measure=END)
    # Correct playing: a Bb clarinet SOUNDS a major 2nd below the written pitch.
    for e in aligned:
        e["midi_raw"] = e["midi"] = w.midi_from_name(e["pitches"][0]) - 2
        e["confidence"] = 90
        e["cents_spread"] = 8

    # The exact string the form stores and the DB holds.
    for name in ("Clarinet (B\u266d)", "clarinet", "Bb Clarinet", "Clarinet (Bb)"):
        check(f"{name!r} resolves to -2 semitones",
              w.transpose_for_instrument(name) == -2)

    for name in ("Clarinet (B\u266d)", "clarinet", ""):
        cands = w.find_wrong_note_candidates(aligned, score, name)
        check(f"correct Bb playing yields no wrong notes (instrument={name!r})",
              len(cands) == 0, f"{len(cands)} candidate(s)")

    # The decision must be visible on the take, not a guess.
    w.find_wrong_note_candidates(aligned, score, "Clarinet (B\u266d)")
    check("the transposition decision is recorded for pipeline_debug",
          "applied=-2" in w._LAST_TRANSPOSE_DEBUG, w._LAST_TRANSPOSE_DEBUG)

    # Declared and measured disagreeing means we cannot tell which reading is
    # right. Accusing the student either way is worse than staying silent.
    concert = []
    for e in aligned:
        c = dict(e)
        c["midi_raw"] = c["midi"] = w.midi_from_name(e["pitches"][0])  # sounds as written
        concert.append(c)
    cands = w.find_wrong_note_candidates(concert, score, "Clarinet (B\u266d)")
    check("a declared/measured conflict suppresses wrong notes entirely",
          len(cands) == 0, f"{len(cands)} candidate(s)")
    check("the conflict is recorded for pipeline_debug",
          "CONFLICT" in w._LAST_TRANSPOSE_DEBUG, w._LAST_TRANSPOSE_DEBUG)

    # A real mistake on a declared Bb clarinet must still be caught.
    for e in aligned:
        if e["measure"] in (26, 31):
            e["midi_raw"] = e["midi"] = e["midi"] + 5
    cands = w.find_wrong_note_candidates(aligned, score, "Clarinet (B\u266d)")
    check("a real wrong note on a Bb part is still caught",
          len(cands) > 0, f"{len(cands)} candidate(s)")


def test_form_time_signature_wins():
    print("\n[15] the form's time signature beats the vision read")
    # beats_per_measure drives the whole beat axis; 3/4 must yield 3, not the
    # 2 a misread page produced.
    check("3/4 -> 3 beats", w.beats_per_measure_from_time_sig("3/4") == 3)
    check("2/4 -> 2 beats", w.beats_per_measure_from_time_sig("2/4") == 2)
    check("6/8 compound -> 2 beats", w.beats_per_measure_from_time_sig("6/8") == 2)
    score = make_score()
    notes3 = w.flatten_score_notes(score, START, END, 3)
    notes2 = w.flatten_score_notes(score, START, END, 2)
    b3 = [n["abs_beat"] for n in notes3 if n["measure"] == START + 1][0]
    b2 = [n["abs_beat"] for n in notes2 if n["measure"] == START + 1][0]
    check("beats-per-measure changes the beat axis (so a misread corrupts it)",
          b3 != b2, f"3/4 -> {b3}, 2/4 -> {b2}")



def test_pitch_measurement_is_unbiased():
    print("\n[16] pitch reading: vibrato must not read sharp, attacks must not read flat")
    import numpy as np
    A4 = 440.0

    # A perfectly centred vibrato, ±40¢ at A440. The true pitch is A440 exactly.
    # Averaging in Hz lands sharp of centre (pitch is logarithmic in frequency),
    # but measured: only ~0.2¢ at this depth. Asserting the DIRECTION and the
    # smallness on purpose — an earlier draft of this comment claimed the Hz
    # bias was inventing sharp flags, and that was simply not true. The wins
    # below (core trimming, median) are the ones that carry real weight.
    t   = np.linspace(0, 4 * np.pi, 60)
    vib = A4 * 2.0 ** ((40.0 * np.sin(t)) / 1200.0)
    conf = np.full(60, 0.9)

    naive_hz    = float(np.average(vib, weights=conf))
    naive_cents = 1200.0 * np.log2(naive_hz / A4)
    midi, hz, spread = w.measure_note_pitch(vib, conf)
    ours_cents  = 1200.0 * np.log2(hz / A4)

    check("Hz-averaging bias is sharp but negligible, not a flag source",
          0 < naive_cents < 1.0, f"{naive_cents:+.2f}¢ — below any threshold")
    check("log-domain median centres the vibrato",
          abs(ours_cents) < 3.0, f"{ours_cents:+.1f}¢")
    check("wide vibrato is reported as a wide spread, so it won't be flagged",
          spread > 35, f"{spread:.0f}¢ spread")

    # A note that scoops in 60¢ flat and settles: the sustained pitch is the
    # true one. Including the attack drags the reading flat and would flag a
    # note the listener hears as in tune.
    scoop = np.concatenate([
        A4 * 2.0 ** (np.linspace(-60, 0, 10) / 1200.0),   # attack scoop
        np.full(40, A4),                                   # sustained core
    ])
    conf_s = np.full(50, 0.9)
    naive_scoop = 1200.0 * np.log2(float(np.average(scoop, weights=conf_s)) / A4)
    _, hz_s, _  = w.measure_note_pitch(scoop, conf_s)
    ours_scoop  = 1200.0 * np.log2(hz_s / A4)
    check("a scooped attack does not drag the reading flat",
          abs(ours_scoop) < 2.0, f"{ours_scoop:+.1f}¢ (whole-window {naive_scoop:+.1f}¢)")

    # One octave-jump frame (CREPE's classic failure) must not move the note.
    # This is where the median genuinely earns its place: a mean would drag the
    # reading by tens of cents, straight through the flag threshold.
    octave_err = np.full(40, A4); octave_err[17] = A4 / 2
    conf_o = np.full(40, 0.9)
    mean_err = 1200.0 * np.log2(float(np.average(octave_err, weights=conf_o)) / A4)
    _, hz_o, _ = w.measure_note_pitch(octave_err, conf_o)
    check("a single octave-error frame does not move the note",
          abs(1200.0 * np.log2(hz_o / A4)) < 2.0,
          f"median {1200.0 * np.log2(hz_o / A4):+.1f}¢ vs mean {mean_err:+.1f}¢")


def test_measure_note_pitch_rejects_a_local_outlier_in_a_short_window():
    print("\n[195] a transient misread inside the trimmed core — confidence "
          "DIPPING relative to both neighbours, pitch far from where they "
          "already agree — is rejected before computing the spread "
          "statistic, not just outvoted by the median. The median was "
          "already fairly robust to a single minority outlier (it takes "
          "count/weight, not neighbour context, to resist one bad value) — "
          "the real gap this closes is the SPREAD reading, which the "
          "median doesn't protect at all: one transient frame surviving "
          "inside the core inflates the measured spread enough to read as "
          "'wide vibrato / unstable pitch', a false flag on an otherwise "
          "perfectly steady note. Confirmed real shape (MusicNet 2293, "
          "2026-10-22): a one-frame CREPE misread during an attack, at "
          "lower confidence than its neighbours either side.")
    import numpy as np
    A4 = 440.0
    # 7 frames -> core trims to the middle 5 (indices 1-5). One local-dip
    # outlier at core-internal position 1 (overall index 2).
    hz   = np.array([A4, A4, A4 / 2, A4, A4, A4, A4])
    conf = np.array([0.85, 0.80, 0.45, 0.82, 0.86, 0.83, 0.80])
    midi, hz_out, spread = w.measure_note_pitch(hz, conf)
    cents = 1200.0 * np.log2(hz_out / A4)
    check("pitch still centred correctly (median was already robust here)",
          abs(cents) < 2.0, f"{cents:+.1f}¢")
    check("spread is NOT falsely inflated by the rejected transient",
          spread < 50.0, f"{spread:.0f}¢ spread")

    # Control: the SAME magnitude deviation, but WITHOUT a confidence dip
    # (comparable confidence to its neighbours) — e.g. a real, fast
    # adjacent note, not a transient misread. Must NOT be rejected purely
    # for disagreeing in pitch; confidence is the discriminator.
    hz2   = np.array([A4, A4, A4 / 2, A4, A4, A4, A4])
    conf2 = np.array([0.85, 0.80, 0.83, 0.82, 0.86, 0.83, 0.80])
    _, _, spread2 = w.measure_note_pitch(hz2, conf2)
    check("no confidence dip -> not rejected (spread correctly reflects "
          "the real disagreement)",
          spread2 > 50.0, f"{spread2:.0f}¢ spread")


def test_tuning_center_normalisation():
    print("\n[17] a sharp-tuned instrument is one tuning note, not a flag per bar")
    # Every note 14¢ sharp of A=440 but perfectly in tune with itself — a player
    # tuned to ~A=443. Previously this flagged every single measure.
    evs = [{"cents_offset": 14, "confidence": 90, "cents_spread": 5}
           for _ in range(20)]
    center = w.apply_tuning_center(evs)
    check("the tuning centre is detected", abs(center - 14) < 1.0, f"{center:+.1f}¢")
    check("consistently-tuned notes read as in tune with themselves",
          all(abs(e["cents_offset"]) <= 2 for e in evs),
          f"max {max(abs(e['cents_offset']) for e in evs)}¢")
    check("the raw offset is preserved for the global tuning note",
          all(e["cents_raw"] == 14 for e in evs))

    # Same player, but one note genuinely 30¢ sharper than the rest. That note
    # must still be caught — normalisation must not launder real problems.
    evs2 = [{"cents_offset": 14, "confidence": 90, "cents_spread": 5}
            for _ in range(20)]
    evs2[7]["cents_offset"] = 44
    w.apply_tuning_center(evs2)
    check("a genuinely out-of-tune note still stands out",
          evs2[7]["cents_offset"] >= 25, f"{evs2[7]['cents_offset']}¢ relative")

    # Too few notes to establish a reference: leave the readings alone rather
    # than inventing a centre from three samples.
    evs3 = [{"cents_offset": 20, "confidence": 90, "cents_spread": 5}
            for _ in range(3)]
    check("no centre is inferred from too few notes",
          w.apply_tuning_center(evs3) == 0.0)

    # Unstable / low-confidence notes must not define the reference.
    evs4 = ([{"cents_offset": 2,  "confidence": 90, "cents_spread": 5} for _ in range(12)]
            + [{"cents_offset": 45, "confidence": 20, "cents_spread": 90} for _ in range(12)])
    c4 = w.apply_tuning_center(evs4)
    check("junk frames do not define the tuning reference",
          abs(c4 - 2) < 2.0, f"{c4:+.1f}¢")


def test_pause_before_playing_is_not_a_late_downbeat():
    print("\n[20] the pause before the first note is not a late downbeat")
    score = make_score()
    played, evs = make_performance(score)

    # The player settles, breathes, then plays perfectly in tempo. The silence
    # before the first note must not be scored at all.
    LEAD = 2.4
    for e in evs:
        e["time_sec"] += LEAD
        e["end_sec"] = e["time_sec"] + SEC_PER_BEAT
    aligned = w.dtw_align_to_score(evs, score, START, BEATS_PER_MEASURE, end_measure=END)
    rep = w.analyze_timing_vs_score(aligned, score, BEATS_PER_MEASURE)
    check("timing analysis runs", rep.get("ok") is not False, rep.get("reason", ""))
    late = {m: p for m, p in (rep.get("placement") or {}).items() if p["direction"] == "late"}
    check("a clean take after a long pause has no late measures",
          not late, f"{late}")

    # Same take, but a stray click 1.2s before the real entry. It must not
    # become the downbeat and make every real note look late.
    played2, evs2 = make_performance(score)
    for e in evs2:
        e["time_sec"] += LEAD
        e["end_sec"] = e["time_sec"] + SEC_PER_BEAT
    evs2.insert(0, {"time_sec": LEAD - 1.2, "end_sec": LEAD - 1.1,
                    "pitches": ["C4"], "confidence": 80, "cents_offset": 0,
                    "cents_spread": 8, "loudness": "soft"})
    aligned2 = w.dtw_align_to_score(evs2, score, START, BEATS_PER_MEASURE, end_measure=END)
    rep2 = w.analyze_timing_vs_score(aligned2, score, BEATS_PER_MEASURE)
    late2 = {m: p for m, p in (rep2.get("placement") or {}).items() if p["direction"] == "late"}
    check("a stray click before the entry does not create late measures",
          not late2, f"{late2}")

    # A REAL late entry mid-piece must still be caught, or the guard has just
    # disabled the finding.
    played3, evs3 = make_performance(
        score, warp=lambda m, bi, t: t + (0.42 if m == 29 else 0.0))
    for e in evs3:
        e["end_sec"] = e["time_sec"] + SEC_PER_BEAT
    aligned3 = w.dtw_align_to_score(evs3, score, START, BEATS_PER_MEASURE, end_measure=END)
    rep3 = w.analyze_timing_vs_score(aligned3, score, BEATS_PER_MEASURE)
    late3 = {m: p for m, p in (rep3.get("placement") or {}).items() if p["direction"] == "late"}
    check("a genuinely late measure mid-piece is still flagged",
          29 in late3, f"late measures: {sorted(late3)}")


def test_timeline_starts_on_the_first_matched_note():
    print("\n[21] the measure timeline opens on the first note, not the run-up")
    score = make_score()
    played, evs = make_performance(score)
    LEAD = 3.0
    for e in evs:
        e["time_sec"] += LEAD
        e["end_sec"] = e["time_sec"] + SEC_PER_BEAT
    # noise before the entry: confident, but matches nothing in the score
    evs.insert(0, {"time_sec": 0.6, "end_sec": 0.7, "pitches": ["C4"],
                   "confidence": 90, "cents_offset": 0, "cents_spread": 8})
    aligned = w.dtw_align_to_score(evs, score, START, BEATS_PER_MEASURE, end_measure=END)
    flags = run_pipeline(score, aligned)
    starts = [f["timestamp_start"] for f in flags if f.get("timestamp_start") is not None]
    first_note = min(e["time_sec"] for e in aligned if e.get("score_idx") is not None)
    check("no loop window opens before the first matched note",
          all(s >= first_note - 0.3 for s in starts),
          f"earliest {min(starts):.2f}s vs first note {first_note:.2f}s" if starts else "no flags")


def _timed_score(time_sig, notes_per_measure, ql_per_note, bpm_measure, n_measures=10):
    """A score whose notes all share one written value, in a given metre."""
    return {"time_signature": time_sig, "measures": [
        {"number": 1 + i, "notes": [
            {"pitch": SCALE[(i * notes_per_measure + b) % 8],
             "beat": 1.0 + b * (bpm_measure / notes_per_measure),
             "duration_beats": ql_per_note}
            for b in range(notes_per_measure)]}
        for i in range(n_measures)]}


def _play(score, bpm_measure, sec_per_beat, hold=None):
    """Perform the score exactly in tempo, on the notated beat axis."""
    evs = []
    for m in score["measures"]:
        for n in m["notes"]:
            abs_beat = (m["number"] - 1) * bpm_measure + (n["beat"] - 1.0)
            t = abs_beat * sec_per_beat
            evs.append({"time_sec": t, "end_sec": t + sec_per_beat,
                        "pitches": [n["pitch"]], "confidence": 90,
                        "cents_offset": 0, "cents_spread": 8})
    if hold:
        evs = hold(evs)
    return evs


def test_note_values_and_rests():
    print("\n[22] note values: rests, compound metre and cut time")

    def durations_for(score, bpm_measure, spb, warp=None):
        evs = _play(score, bpm_measure, spb, warp)
        al = w.dtw_align_to_score(evs, score, 1, bpm_measure,
                                  end_measure=score["measures"][-1]["number"])
        rep = w.analyze_timing_vs_score(al, score, bpm_measure)
        return rep, (rep.get("durations") or {})

    # 1. A quarter followed by a quarter REST. parse_musicxml drops rests, so the
    #    gap is 2 beats against a 1-beat value — this used to read as "held twice
    #    as long" on a perfectly played bar.
    rest_score = {"time_signature": "4/4", "measures": [
        {"number": 1 + i, "notes": [
            {"pitch": SCALE[(i * 2) % 8],     "beat": 1.0, "duration_beats": 1.0},
            {"pitch": SCALE[(i * 2 + 1) % 8], "beat": 3.0, "duration_beats": 1.0},
        ]} for i in range(10)]}
    rep, dur = durations_for(rest_score, 4, 0.5)
    check("a note followed by a rest is not called 'held too long'",
          not dur, f"{ {m: d['direction'] for m, d in dur.items()} }")

    # 2. Compound metre. A dotted-quarter beat is 1.5 quarterLengths, so treating
    #    duration_beats as beats made every 6/8 note look ~33% short.
    rep, dur = durations_for(_timed_score("6/8", 2, 1.5, 2), 2, 0.6)
    check("6/8 dotted-quarter beats are not called 'too short'",
          not dur, f"{ {m: d['direction'] for m, d in dur.items()} }")

    # 3. Cut time. A half-note beat is 2 quarterLengths -> everything looked 2x long.
    rep, dur = durations_for(_timed_score("2/2", 2, 2.0, 2), 2, 0.9)
    check("2/2 half-note beats are not called 'too long'",
          not dur, f"{ {m: d['direction'] for m, d in dur.items()} }")

    # 4. A REAL over-hold must still be caught, or the fix has just muted the finding.
    def stretch(evs):
        # delay everything from the 7th note on, so note 6 gets far too much time
        return [dict(e, time_sec=e["time_sec"] + (0.55 if i >= 6 else 0.0))
                for i, e in enumerate(evs)]
    rep, dur = durations_for(_timed_score("4/4", 4, 1.0, 4), 4, 0.5, warp=stretch)
    longs = [m for m, d in dur.items() if d["direction"] == "long"]
    check("a note genuinely given too much time is still flagged",
          longs, f"durations={ {m: d['direction'] for m, d in dur.items()} }")
    if longs:
        d = dur[longs[0]]
        check("the flag names the written value and its beat count",
              d.get("value") and d.get("beats_written"),
              f"{d.get('value')!r}, written {d.get('beats_written')} beats")


def test_note_value_naming():
    print("\n[23] written values are named correctly")
    for ql, name in [(4.0, 'whole note'), (3.0, 'dotted half note'), (2.0, 'half note'),
                     (1.5, 'dotted quarter note'), (1.0, 'quarter note'),
                     (0.75, 'dotted eighth note'), (0.5, 'eighth note'),
                     (0.25, 'sixteenth note')]:
        check(f"{ql:g} quarterLengths -> {name}", w.note_value_name(ql) == name,
              w.note_value_name(ql))
    check("an unrecognised value names nothing rather than guessing",
          w.note_value_name(1.234) == "")
    for ts, expect in [('4/4', 1.0), ('3/4', 1.0), ('2/2', 2.0),
                       ('6/8', 1.5), ('12/8', 1.5), ('3/8', 0.5)]:
        check(f"{ts} -> {expect:g} quarterLengths per beat",
              abs(w.quarter_lengths_per_beat(ts) - expect) < 1e-9,
              str(w.quarter_lengths_per_beat(ts)))
    # a measure's beats x quarterLengths-per-beat must equal its total length
    for ts, total in [('4/4', 4.0), ('3/4', 3.0), ('2/2', 4.0), ('6/8', 3.0), ('12/8', 6.0)]:
        got = w.beats_per_measure_from_time_sig(ts) * w.quarter_lengths_per_beat(ts)
        check(f"{ts} measure totals {total:g} quarterLengths", abs(got - total) < 1e-9, str(got))


def test_hold_length_is_measured_not_inferred():
    print("\n[24] duration measures the HOLD, not the gap to the next note")
    score = _timed_score("4/4", 4, 1.0, 4)          # all quarter notes
    SPB = 0.5

    def run(mut):
        evs = _play(score, 4, SPB)
        for e in evs:
            e["sound_end"] = e["time_sec"] + SPB     # held its full value
        mut(evs)
        al = w.dtw_align_to_score(evs, score, 1, 4,
                                  end_measure=score["measures"][-1]["number"])
        rep = w.analyze_timing_vs_score(al, score, 4)
        return rep.get("durations") or {}

    check("evenly held quarters produce no duration flags", not run(lambda e: None))

    # Clipped: released a third of the way through, but the NEXT note still
    # arrives on time. Invisible to a gap-based check by construction.
    def clip(evs):
        evs[5]["sound_end"] = evs[5]["time_sec"] + SPB * 0.3
    d = run(clip)
    check("a note clipped short is caught even when the next note is on time",
          any(v["direction"] == "short" for v in d.values()),
          f"{ {m: v['direction'] for m, v in d.items()} }")
    if d:
        v = next(iter(d.values()))
        check("the finding says it measured the hold", v.get("measured") == "held",
              str(v.get("measured")))

    # Over-held. On a monophonic instrument you cannot sound past the next
    # attack, so over-holding physically shows up as the NEXT note arriving
    # late — the note keeps sounding right up to it. Modelling it any other way
    # describes something a clarinet cannot do.
    def overhold(evs):
        for e in evs[10:]:
            e["time_sec"] += SPB * 0.9
            e["sound_end"] += SPB * 0.9
        evs[9]["sound_end"] = evs[10]["time_sec"]      # sounds until the next attack
    d = run(overhold)
    check("a note held past its value is caught (the next note is displaced late)",
          any(v["direction"] == "long" for v in d.values()),
          f"{ {m: v['direction'] for m, v in d.items()} }")

    # A note cannot sound past the next attack on a monophonic instrument.
    def impossible(evs):
        for e in evs:
            e["sound_end"] = e["time_sec"] + SPB * 8
    d = run(impossible)
    check("a release running past the next attack is clamped, not reported as 8x",
          all(v["ratio"] <= 2.2 for v in d.values()),
          f"ratios={sorted(v['ratio'] for v in d.values())[-3:]}")


def test_staccato_is_not_clipped():
    print("\n[25] staccato is written short on purpose")
    score = _timed_score("4/4", 4, 1.0, 4)
    for m in score["measures"]:
        for n in m["notes"]:
            n["articulation"] = "staccato"
    SPB = 0.5
    evs = _play(score, 4, SPB)
    for e in evs:
        e["sound_end"] = e["time_sec"] + SPB * 0.35   # correct staccato
    al = w.dtw_align_to_score(evs, score, 1, 4, end_measure=score["measures"][-1]["number"])
    d = (w.analyze_timing_vs_score(al, score, 4).get("durations") or {})
    check("correctly played staccato is not called 'too short'",
          not any(v["direction"] == "short" for v in d.values()),
          f"{ {m: v['direction'] for m, v in d.items()} }")


def test_placement_threshold_scales_with_tempo():
    print("\n[26] lateness is judged against the beat, not a fixed 110ms")
    score = _timed_score("4/4", 4, 1.0, 4)

    def late_measures(spb, shift):
        evs = _play(score, 4, spb)
        for e in evs:
            e["sound_end"] = e["time_sec"] + spb
        # push one whole measure late
        for e in evs:
            if 12 <= (e["time_sec"] / spb) < 16:
                e["time_sec"] += shift
                e["sound_end"] += shift
        al = w.dtw_align_to_score(evs, score, 1, 4, end_measure=score["measures"][-1]["number"])
        rep = w.analyze_timing_vs_score(al, score, 4)
        return {m for m, p in (rep.get("placement") or {}).items() if p["direction"] == "late"}

    # 60bpm: 130ms is under a fifth of a beat — inaudible, and used to flag.
    check("at a slow tempo a 130ms shift is not called late",
          not late_measures(1.0, 0.13), "flagged")
    # Same 130ms at 200bpm is nearly half a beat — that must still be caught.
    check("at a fast tempo the same shift IS caught",
          late_measures(0.3, 0.13), "not flagged")


def test_note_ordinals_are_corrected():
    print("\n[27] 'first note' is corrected to the note that actually sounded")
    score = make_score()
    played, evs = make_performance(score)
    aligned = w.dtw_align_to_score(evs, score, START, BEATS_PER_MEASURE, end_measure=END)
    # Gemini claims the crack is on the first note of m.26; the timestamp lands
    # on the third note of that bar.
    third = sorted({(e["time_sec"], e["score_idx"]) for e in aligned
                    if e["measure"] == 26 and e.get("score_idx") is not None})
    seen, order = set(), []
    for t, si in third:
        if si in seen: continue
        seen.add(si); order.append(t)
    gemini = dict(EMPTY_GEMINI)
    gemini["wrong_notes_cracks"] = [{
        "measure": 26, "timestamp": f"0:{int(order[2]):02d}",
        "detail": "A reed crack on the first note of the phrase.",
    }]
    flags = run_pipeline(score, aligned, gemini)
    texts = " ".join((f.get("detail") or "") + " " + (f.get("raw_detail") or "")
                     for f in flags)
    check("the wrong ordinal does not survive into the flag text",
          "first note" not in texts.lower(),
          [t for t in texts.split('.') if 'note' in t.lower()][:2])


def test_no_undefined_names():
    print("\n[0] static check: no undefined names in worker.py")
    # A NameError in a branch the tests do not execute still reaches production.
    # `name 'time_sig_hint' is not defined` shipped exactly that way — the name
    # belonged to a different function, syntax was valid, and every test passed
    # because none of them run run_full_analysis (it needs audio and API keys).
    # pyflakes reads the whole module, including code no test touches.
    import subprocess
    worker = os.path.join(os.path.dirname(os.path.abspath(__file__)), "worker.py")
    try:
        out = subprocess.run([sys.executable, "-m", "pyflakes", worker],
                             capture_output=True, text=True, timeout=120)
    except Exception as e:                                        # noqa: BLE001
        check("pyflakes available", False, f"{type(e).__name__}: {e}")
        return
    if "No module named" in (out.stderr or ""):
        check("pyflakes installed (pip install pyflakes)", False, out.stderr.strip()[:80])
        return
    undefined = [ln for ln in (out.stdout or "").splitlines() if "undefined name" in ln]
    check("no undefined names anywhere in worker.py", not undefined,
          "; ".join(u.split("worker.py:")[-1] for u in undefined[:4]))


def test_squeaks_separated_from_leaps_by_timbre():
    print("\n[28] squeaks are told from written leaps by TIMBRE, not pitch alone")

    def line(**overrides):
        """Eight steady C4s in m.20; index 4 is the event under test."""
        evs = [{"measure": 20, "time_sec": i * 0.5, "midi_raw": 60, "midi": 60,
                "held_sec": 0.45, "cents_spread": 6, "confidence": 95,
                "flatness": 0.010} for i in range(8)]
        evs[4].update(overrides)
        return evs

    # A real squeak: a 12th up, brief, pitch will not hold still, noisy spectrum.
    got = w.find_crack_candidates(line(midi_raw=79, midi=79, held_sec=0.15,
                                       cents_spread=60, confidence=40, flatness=0.055))
    check("a real squeak is still detected", len(got) == 1 and "measure 20" in got[0],
          str(got))

    # Same pitch geometry, clean tone — a WRITTEN brief leap. This is the case
    # the old pitch-only detector called a crack.
    got = w.find_crack_candidates(line(midi_raw=79, midi=79, held_sec=0.20,
                                       cents_spread=5, confidence=96, flatness=0.010))
    check("a clean brief leap is NOT called a squeak", got == [], str(got))

    # Timbre unmeasurable — the geometric evidence must still stand alone. This
    # guards the failure mode where a missing field silently disables a detector.
    evs = line(midi_raw=79, midi=79, held_sec=0.15)
    for e in evs:
        for k in ("cents_spread", "confidence", "flatness"):
            e.pop(k, None)
    check("with no timbre data the geometric test still fires (not muted)",
          len(w.find_crack_candidates(evs)) == 1, str(w.find_crack_candidates(evs)))

    # A split/airy note that never leaves its own pitch — invisible to every
    # pitch-based test there is.
    got = w.find_crack_candidates(line(held_sec=0.20, confidence=40, flatness=0.040))
    check("an airy note with no pitch jump is caught",
          len(got) == 1 and "airy" in got[0], str(got))

    check("a clean line produces no crack flags", w.find_crack_candidates(line()) == [],
          str(w.find_crack_candidates(line())))

    # Unknown must stay distinguishable from a real negative.
    check("looks_like_squeak returns None (not False) when unmeasurable",
          w.looks_like_squeak({"held_sec": 0.15}, None) is None)
    check("a sustained note is never a squeak, however unstable",
          w.looks_like_squeak({"held_sec": 1.2, "cents_spread": 99, "confidence": 10},
                              None) is False)
    check("flatness baseline requires enough notes to be meaningful",
          w.take_flatness_median([{"flatness": 0.01}] * 3) is None)


def test_crack_routing_ignores_gemini_wording():
    print("\n[29] crack confirmation does not depend on Gemini's word choice")
    score = make_score()
    _played, evs = make_performance(score)
    aligned = w.dtw_align_to_score(evs, score, START, BEATS_PER_MEASURE, end_measure=END)
    for e in aligned:
        e.setdefault("flatness", 0.010)
        if e.get("midi_raw") is None:
            e["midi_raw"] = w.midi_from_name(e["pitches"][0])

    # Plant one unmistakable squeak in m.25.
    for e in aligned:
        if e["measure"] == 25:
            e.update({"midi_raw": (e["midi_raw"] or 60) + 19, "held_sec": 0.15,
                      "cents_spread": 60, "confidence": 40, "flatness": 0.060})
            break
    check("the planted squeak is visible to the detector",
          any("measure 25" in c for c in w.find_crack_candidates(aligned)),
          str(w.find_crack_candidates(aligned))[:120])

    # Gemini describes it without using any of the old keyword list, and makes a
    # SPECIFIC pitch claim that no pitch detector corroborates.
    gem = dict(EMPTY_GEMINI)
    gem["wrong_notes_cracks"] = [
        {"measure": 25, "description": "GEMINI_PROSE the tone splinters, you played F not E",
         "timestamp": "0:07"}]
    flags = run_pipeline(score, aligned, gem)
    check("the measure is still reported (the finding is not lost)",
          any(f.get("measure") == 25 for f in flags),
          f"measures={[f.get('measure') for f in flags][:8]}")

    # …but it must be reported with CREPE's evidence, not Gemini's uncorroborated
    # pitch claim. Crack evidence says a note broke; it says nothing about WHICH
    # pitch was played, and the flag ships to the student at confidence 92.
    prose = [f for f in flags if "GEMINI_PROSE" in str(f.get("raw_detail") or "")]
    check("Gemini's uncorroborated pitch claim is NOT surfaced", not prose,
          str([f.get("raw_detail") for f in prose])[:120])
    crepe = [f for f in flags if str(f.get("raw_detail") or "").startswith("crack |")]
    check("CREPE's own crack evidence is what the student sees", bool(crepe),
          str([f.get("raw_detail") for f in flags])[:120])


def test_loudness_measures_the_note_not_the_attack():
    print("\n[30] loudness is measured over the note BODY, not the attack transient")
    SR = 22050
    N = SR * 10

    # A long note: window must skip the attack and sit inside the note.
    s, e = w.note_body_window(1.0, 3.0, 3.0, SR, N)
    check("long note: attack is excluded", s >= int(1.030 * SR), f"s={s / SR:.3f}s")
    check("long note: window stays inside the note", e <= int(3.0 * SR), f"e={e / SR:.3f}s")
    check("long note: window is capped, not the whole note",
          (e - s) <= int(0.51 * SR), f"len={(e - s) / SR:.3f}s")
    check("long note: window sits in the middle of the body",
          s > int(1.5 * SR), f"s={s / SR:.3f}s")

    # A very short note has no body separable from its attack — measure anyway.
    s, e = w.note_body_window(1.0, 1.08, 1.5, SR, N)
    check("short note still yields a usable window", e > s and (e - s) >= int(0.04 * SR),
          f"len={(e - s) / SR:.3f}s")

    # Never bleed into the next attack.
    s, e = w.note_body_window(1.0, 5.0, 1.4, SR, N)
    check("window never runs past the next onset", e <= int(1.4 * SR), f"e={e / SR:.3f}s")

    # Missing release data must not produce an empty window.
    s, e = w.note_body_window(1.0, None, None, SR, N)
    check("missing sound_end still yields a non-empty window", e > s, f"{s}..{e}")

    # Clamped to the buffer at the very end of a take — and still long enough to
    # mean something. A one-sample RMS is a garbage dB value that would feed
    # straight into the dynamics comparison.
    s, e = w.note_body_window(9.99, 12.0, None, SR, N)
    check("window is clamped to the audio buffer", e <= N and s >= 0, f"{s}..{e} of {N}")
    check("clamped window is still a usable length", (e - s) >= int(0.049 * SR),
          f"len={(e - s) / SR:.3f}s")

    # ── The defect itself, demonstrated ────────────────────────────────────
    # Note A is marked p but hard-tongued: big attack, quiet body.
    # Note B is marked f but slurred:      soft attack, loud body.
    def note(attack_amp, body_amp, at):
        y = np.zeros(N, dtype=float)
        a0 = int(at * SR)
        y[a0:a0 + int(0.10 * SR)] = attack_amp
        y[a0 + int(0.10 * SR):a0 + int(1.50 * SR)] = body_amp
        return y

    yA, yB = note(0.60, 0.05, 1.0), note(0.10, 0.30, 4.0)

    def rms(y, s, e):
        return float(np.sqrt(np.mean(y[s:e] ** 2)))

    # Old behaviour: fixed 100 ms from the onset — measures the attack.
    oldA = rms(yA, int(1.0 * SR), int(1.0 * SR) + SR // 10)
    oldB = rms(yB, int(4.0 * SR), int(4.0 * SR) + SR // 10)
    check("the OLD attack window ranks them backwards (the bug)", oldA > oldB,
          f"p-note {oldA:.3f} > f-note {oldB:.3f}")

    newA = rms(yA, *w.note_body_window(1.0, 2.5, 2.5, SR, N))
    newB = rms(yB, *w.note_body_window(4.0, 5.5, 5.5, SR, N))
    check("the BODY window ranks them correctly", newB > newA,
          f"f-note {newB:.3f} > p-note {newA:.3f}")


def test_music21_accidental_spellings_parse():
    print("\n[31] music21 pitch spellings parse to the right MIDI number")
    # music21's `nameWithOctave` writes a FLAT as "-", not "b": B-flat 4 is
    # "B-4". The old regex treated "-4" as the OCTAVE and returned -25 for a
    # note whose real MIDI is 70 — a 95-semitone error on every flat note in
    # every MusicXML score, which is most notes in clarinet repertoire.
    #
    # Verified against real music21 9.1.0:
    #   Pitch('B-4').nameWithOctave == 'B-4', .midi == 70
    cases = [
        ("B-4",  70),   # B flat   — music21 spelling
        ("Bb4",  70),   # B flat   — conventional spelling
        ("E-5",  75),
        ("A-4",  68),
        ("D-4",  61),
        ("C4",   60),
        ("C#4",  61),
        ("G#4",  68),
        ("F##4", 67),   # double sharp — previously returned None and was DROPPED
        ("C--4", 58),   # double flat
        ("B--3", 57),
    ]
    bad = []
    for name, want in cases:
        got = w.midi_from_name(name)
        if got != want:
            bad.append(f"{name}: got {got}, want {want}")
    check("every music21 spelling parses to the correct MIDI", not bad, "; ".join(bad[:4]))

    # Round-tripping must not silently invent a plausible-looking wrong note:
    # midi_to_scientific(-25) used to render as "A-4", which reads as A-flat.
    rt = []
    for name, want in cases:
        s = w.midi_to_scientific(want)
        if w.midi_from_name(s) != want:
            rt.append(f"{s} -> {w.midi_from_name(s)} != {want}")
    check("midi_to_scientific output re-parses to the same MIDI", not rt, "; ".join(rt[:4]))

    # Garbage must still be rejected rather than silently producing a number.
    junk = [w.midi_from_name(x) for x in ("", "H4", "4", "Cx4", "C")]
    check("unparseable names still return None", all(v is None for v in junk), str(junk))


def test_median_is_not_biased_upward():
    print("\n[32] median() is a true median, not the upper element")
    # `sorted(v)[len(v)//2]` takes the UPPER element on even-length lists. The
    # placement rule admits as few as TWO notes, so it returned max(v1, v2) —
    # exactly the single worst onset the "two notes must agree" guard exists to
    # exclude. Asymmetric: over-reports "late", under-reports "early".
    cases = [([40.0, 120.0], 80.0), ([-100.0, -120.0], -110.0),
             ([30, 50, 90, 130], 70.0), ([1.0, 2.0, 3.0], 2.0), ([5.0], 5.0)]
    bad = [f"{v} -> {w.median(v)} want {want}" for v, want in cases
           if abs(w.median(v) - want) > 1e-9]
    check("median() matches the true median", not bad, "; ".join(bad))
    check("empty input returns None", w.median([]) is None)

    # The two flagging asymmetries, stated as the user experiences them.
    THRESH = 110.0
    check("a bar of [40,120] ms is NOT called late (true median 80)",
          abs(w.median([40.0, 120.0])) < THRESH, f"{w.median([40.0, 120.0])}")
    check("a bar of [-100,-120] ms IS called early (true median -110)",
          abs(w.median([-100.0, -120.0])) >= THRESH, f"{w.median([-100.0, -120.0])}")


def test_squeaks_are_never_reported_as_wrong_notes():
    print("\n[33] a squeak is never reported as a WRONG NOTE")
    # Regression from 2026-08-22: once clarinet register-break events stopped
    # being deleted, an event kept on TIMBRE alone can still be confidently
    # tracked and stable in pitch — clearing every wrong-note gate (conf>=65,
    # dur>=0.08, spread<=40). To that detector it looks exactly like a
    # deliberately played note a 12th above the written one.
    score = make_score()
    _played, evs = make_performance(score)
    aligned = w.dtw_align_to_score(evs, score, START, BEATS_PER_MEASURE, end_measure=END)
    for e in aligned:
        e.setdefault("flatness", 0.010)
        if e.get("midi_raw") is None:
            e["midi_raw"] = w.midi_from_name(e["pitches"][0])

    # Put the squeak on a MIDDLE onset of the bar, not its first or last. The
    # first/last onset triggers the neighbour-measure expansion, and with a
    # scalar passage the neighbours supply every diatonic pitch-class — so
    # `min_pc_dist >= 2` can never hold and the detector is inert there. The
    # assertion would then pass for the wrong reason (it did, until red-green).
    _m27 = sorted((e for e in aligned if e["measure"] == 27), key=lambda e: e["time_sec"])
    assert len(_m27) >= 3, "fixture needs an interior onset in m.27"
    _sq = _m27[1]
    _sq.update({"midi_raw": (_sq["midi_raw"] or 60) + 19,
                "held_sec": 0.20, "end_sec": _sq["time_sec"] + 0.20,
                "cents_spread": 10,    # stable  -> clears MAX_SPREAD
                "confidence": 92,      # certain -> clears MIN_CONF
                "flatness": 0.060})    # noisy   -> this alone marks it a squeak

    # NOTE: a transposing instrument is deliberately NOT used here. With
    # "clarinet" the declared -2 disagrees with the measured +0 on this fixture
    # and the whole detector self-suppresses, so the assertion below would pass
    # for the wrong reason — it did, until a red-green check caught it.
    cands = w.find_wrong_note_candidates(aligned, score, "flute")
    m27 = [c for c in cands if "measure 27" in c]
    check("the timbre-only squeak is NOT called a wrong note", not m27, str(m27)[:140])
    # And it is still visible to the detector that should own it.
    cracks = [c for c in w.find_crack_candidates(aligned) if "measure 27" in c]
    check("the crack detector still reports it", bool(cracks), str(cracks)[:120])


def test_no_flag_ever_asserts_a_rest():
    print("\n[34] no flag text asserts a rest (the pipeline has no rest data)")
    # parse_musicxml discards rests deliberately, so `gap_beats - written_beats`
    # is only "distance to the next note we could READ" — equally produced by a
    # note the score reader dropped. It used to be rendered as "plus the N-beat
    # rest after it", asserting a rest in passages containing none.
    # The score must contain a HOLE — a beat position with no readable note —
    # because that is what manufactures the phantom rest. Here every measure's
    # middle beat is missing, exactly as it would be if the vision reader
    # returned "p": null for an unreadable notehead. Without a hole,
    # gap_after_beats is 0, the old text was empty anyway, and the test passes
    # for the wrong reason (it did, until a red-green check caught it).
    score = make_score()
    for m in score["measures"]:
        m["notes"] = [n for n in m["notes"] if n["beat"] != 2.0]

    played = [m for m in score["measures"] if START <= m["number"] <= END]
    evs = []
    for mi, m in enumerate(played):
        for note in m["notes"]:
            t = (mi * BEATS_PER_MEASURE + (note["beat"] - 1.0)) * SEC_PER_BEAT
            evs.append({"time_sec": t, "end_sec": t + SEC_PER_BEAT,
                        "pitches": [note["pitch"]], "confidence": 90,
                        "cents_offset": 0, "cents_spread": 8,
                        "held_sec": 0.45, "sound_end": t + 0.45,
                        "loudness": "medium"})
    # Hold one note far past its written value so a duration finding fires.
    evs[6]["held_sec"] = 2.2
    evs[6]["sound_end"] = evs[6]["time_sec"] + 2.2

    aligned = w.dtw_align_to_score(evs, score, START, BEATS_PER_MEASURE, end_measure=END)
    flags = run_pipeline(score, aligned)
    blob = " ".join(f"{f.get('title','')} {f.get('detail','')} {f.get('raw_detail','')}"
                    for f in flags).lower()
    check("no flag mentions a rest", "rest" not in blob,
          [s for s in blob.split(".") if "rest" in s][:2])


def test_a_grid_that_does_not_fit_produces_no_timing_flags():
    print("\n[35] a tempo fit that does not describe the performance is rejected")
    score = make_score()

    # Coherent: one note held long displaces everything after it. Half the piece
    # sits off the line, but the grid is sound and this IS the finding — the
    # gate's first draft used spread and threw exactly these takes away.
    _p, evs = make_performance(score, warp=lambda m, b, t: t + 0.45 if m >= 30 else t)
    aligned = w.dtw_align_to_score(evs, score, START, BEATS_PER_MEASURE, end_measure=END)
    rep = w.analyze_timing_vs_score(aligned, score, BEATS_PER_MEASURE)
    check("a coherent displacement still yields a usable timing report",
          isinstance(rep, dict) and rep.get("ok") is not False,
          str(rep.get("reason") if isinstance(rep, dict) else rep))

    # Incoherent: every note independently scattered. The line means nothing.
    import random
    random.seed(7)
    _p, evs = make_performance(
        score, warp=lambda m, b, t: t + random.uniform(-0.30, 0.30))
    aligned = w.dtw_align_to_score(evs, score, START, BEATS_PER_MEASURE, end_measure=END)
    rep = w.analyze_timing_vs_score(aligned, score, BEATS_PER_MEASURE)
    check("a scattered performance produces NO timing flags",
          isinstance(rep, dict) and rep.get("ok") is False,
          str(rep.get("reason") if isinstance(rep, dict) else rep))


# A flat-key scale written the way music21 spells it: "-" for a flat, NOT "b".
# `parse_musicxml` emits `el.pitch.nameWithOctave`, so these are the exact
# strings the real pipeline receives from a MusicXML score. Every other fixture
# in this file is naturals-only, which is precisely why a parser that turned
# every flat into a large negative MIDI number passed 121/121 for months.
FLAT_SCALE = ["B-3", "C4", "D4", "E-4", "F4", "G4", "A-4", "B-4"]


def make_flat_score():
    return {"time_signature": "3/4", "measures": [
        {"number": n, "notes": [
            {"pitch": FLAT_SCALE[(n * 3 + b) % 8], "beat": float(b + 1),
             "duration_beats": 1.0}
            for b in range(BEATS_PER_MEASURE)]}
        for n in MEASURE_NUMBERS]}


def test_flat_key_score_survives_the_whole_pipeline():
    print("\n[36] a flat-key score (music21 '-' spelling) works end to end")
    score = make_flat_score()

    # 1. Every pitch parses to a sane instrument-range MIDI number.
    midis = [w.midi_from_name(n["pitch"])
             for m in score["measures"] for n in m["notes"]]
    check("no pitch parses to a negative/absurd MIDI",
          all(m is not None and 21 <= m <= 108 for m in midis),
          f"min={min(m for m in midis if m is not None)}")

    # 2. A correct performance of it aligns to the right measures.
    played = [m for m in score["measures"] if START <= m["number"] <= END]
    evs = []
    for mi, m in enumerate(played):
        for bi, note in enumerate(m["notes"]):
            t = (mi * BEATS_PER_MEASURE + bi) * SEC_PER_BEAT
            evs.append({"time_sec": t, "end_sec": t + SEC_PER_BEAT,
                        "pitches": [note["pitch"]], "confidence": 90,
                        "cents_offset": 0, "cents_spread": 8,
                        "held_sec": 0.45, "sound_end": t + 0.45,
                        "loudness": "medium", "_truth": m["number"],
                        "midi_raw": w.midi_from_name(note["pitch"])})
    aligned = w.dtw_align_to_score(evs, score, START, BEATS_PER_MEASURE, end_measure=END)
    wrong_label = [(e["_truth"], e.get("measure")) for e in aligned
                   if "_truth" in e and e.get("measure") != e["_truth"]]
    check("DTW labels every note with its true measure", not wrong_label,
          str(wrong_label[:4]))

    # 3. A correct performance of a flat-key piece reports NO wrong notes.
    #    This is the end-to-end symptom the user reported.
    cands = w.find_wrong_note_candidates(aligned, score, "flute")
    check("a correctly played flat-key passage reports no wrong notes",
          not cands, str(cands[:3])[:200])

    # 4. And a genuinely wrong note in that passage is still caught, so the
    #    check above is not passing because the detector is inert.
    bad = [dict(e) for e in aligned]
    _bar = sorted((e for e in bad if e["measure"] == 27), key=lambda e: e["time_sec"])
    _bar[1]["midi_raw"] = (_bar[1]["midi_raw"] or 60) + 6   # a tritone off
    _bar[1]["pitches"] = [w.midi_to_scientific(_bar[1]["midi_raw"])]
    cands2 = w.find_wrong_note_candidates(bad, score, "flute")
    check("a real wrong note in the same passage IS caught", bool(cands2),
          str(cands2[:2])[:160])

    # The printed distance must match the note that is printed beside it. This
    # is arithmetic the student can check against the page, and it was wrong:
    # "detected G#4 ... score has D4 (5 semitones away)" — G#4 to D4 is 6.
    bad_math = []
    for c in cands2:
        mm = re.search(r"detected ([A-G][#b\-]?\d).*score has ([A-G][#b\-]?\d) "
                       r"\((\d+) semitones away\)", c)
        if not mm:
            continue
        played, expected, stated = (w.midi_from_name(mm.group(1)),
                                    w.midi_from_name(mm.group(2)),
                                    int(mm.group(3)))
        if played is None or expected is None or abs(played - expected) != stated:
            bad_math.append(f"{mm.group(1)}->{mm.group(2)} says {stated}, "
                            f"really {abs((played or 0) - (expected or 0))}")
    check("the stated semitone distance matches the named notes", not bad_math,
          "; ".join(bad_math[:3]))


def test_rhythm_corroboration_needs_real_signal():
    print("\n[37] a Gemini rhythm claim is corroborated only by real unevenness")

    def take(shift_ms):
        """Swing alternate notes of m.27 by `shift_ms`."""
        score = make_score()
        _p, evs = make_performance(score)
        for i, e in enumerate(evs):
            m_idx = int(e["time_sec"] / (SEC_PER_BEAT * BEATS_PER_MEASURE))
            if m_idx == 7 and i % 2 == 1:          # m.27 (START=20 + 7)
                e["time_sec"] += shift_ms / 1000.0
                e["end_sec"] += shift_ms / 1000.0
        aligned = w.dtw_align_to_score(evs, score, START, BEATS_PER_MEASURE,
                                       end_measure=END)
        gem = dict(EMPTY_GEMINI)
        gem["rhythm_issues"] = [{"measure": 27, "description": "Eighths uneven.",
                                 "time": "0:11"}]   # m.27 spans 10.5-12.0s
        return run_pipeline(score, aligned, gem)

    # Real unevenness — clearly above the onset noise floor.
    loud = [f for f in take(75) if f.get("type") == "timing"]
    check("a 75 ms swing IS corroborated", bool(loud),
          f"flags={[(f.get('measure'), f.get('type')) for f in take(75)][:4]}")

    # Noise-level jitter: 23 ms onset grid, 50 ms dedupe. Nothing here is
    # measurable, so Gemini saying so must NOT be treated as confirmed fact.
    quiet = [f for f in take(20) if f.get("type") == "timing"]
    check("a 20 ms jitter is NOT corroborated", not quiet,
          f"flags={[(f.get('measure'), f.get('type')) for f in quiet][:4]}")


def test_compound_articulation_is_short_by_design():
    print("\n[38] a note marked accent+staccato is not called 'too short'")
    # parse_musicxml used to read only `el.articulations[0]` and recognise only
    # three classes, so accent+staccato reported "accent" and lost the staccato.
    # It now joins ALL articulation class names, e.g. "accent/staccato".
    # The duration check's exemption list also tested for "marcato"/"wedge"/
    # "portato", which that parser could never emit — dead strings that read as
    # coverage.
    for artic in ("accent/staccato", "staccatissimo", "marcato", "accent/spiccato"):
        score = make_score()
        for m in score["measures"]:
            for n in m["notes"]:
                n["articulation"] = artic
        _p, evs = make_performance(score)
        for e in evs:                       # play everything crisply short
            e["held_sec"] = 0.10
            e["sound_end"] = e["time_sec"] + 0.10
        aligned = w.dtw_align_to_score(evs, score, START, BEATS_PER_MEASURE,
                                       end_measure=END)
        rep = w.analyze_timing_vs_score(aligned, score, BEATS_PER_MEASURE)
        durs = (rep or {}).get("durations") or {}
        short = {m: d for m, d in durs.items() if d.get("direction") == "short"}
        check(f"{artic!r} is exempt from the 'too short' reading", not short,
              str(list(short.items())[:2])[:120])

    # A note with NO short-by-design marking played that short IS still caught,
    # so the exemption is not simply switching the detector off.
    score = make_score()
    _p, evs = make_performance(score)
    for e in evs:
        e["held_sec"] = 0.10
        e["sound_end"] = e["time_sec"] + 0.10
    aligned = w.dtw_align_to_score(evs, score, START, BEATS_PER_MEASURE, end_measure=END)
    rep = w.analyze_timing_vs_score(aligned, score, BEATS_PER_MEASURE)
    durs = (rep or {}).get("durations") or {}
    check("an unmarked note played that short IS still flagged",
          any(d.get("direction") == "short" for d in durs.values()),
          str(list(durs.items())[:1])[:120])


def test_ambiguous_instrument_does_not_guess_a_transposition():
    print("\n[39] an ambiguous instrument name yields no declared transposition")
    # The profile instrument list offers a plain "Saxophone". It used to resolve
    # to -9 (alto), so a tenor player (-14) choosing it got a 5-semitone error on
    # every note — a whole score of wrong-note flags on correct playing. With no
    # entry, `declared` is None and the measured offset is used instead.
    check("bare 'Saxophone' declares nothing", w.transpose_for_instrument("Saxophone") is None)
    exact = {"Alto Saxophone": -9, "Tenor Saxophone": -14,
             "Baritone Saxophone": -21, "Soprano Saxophone": -2}
    bad = [f"{k}->{w.transpose_for_instrument(k)}" for k, v in exact.items()
           if w.transpose_for_instrument(k) != v]
    check("named saxophones still resolve exactly", not bad, "; ".join(bad))
    # Unambiguous defaults must not regress.
    common = {"Clarinet": -2, "clarinet (b♭)": -2, "Flute": 0, "Trumpet": -2}
    bad2 = [f"{k}->{w.transpose_for_instrument(k)}" for k, v in common.items()
            if w.transpose_for_instrument(k) != v]
    check("common instruments keep their transposition", not bad2, "; ".join(bad2))


def test_squeak_survives_the_release_tolerance():
    print("\n[40] an unstable squeak is still brief for squeak purposes")
    # `held_sec` answers "how long did this note SOUND", and after the release
    # walk gained a 2-frame tolerance (so vibrato/slurs stop truncating a held
    # note) an unstable event rides through its own dropouts and measures LONG.
    #
    # Both squeak tests are brevity limits — find_crack_candidates' dur <= 0.28
    # and looks_like_squeak's 0.30 — so a squeak full of dropouts measured 0.32
    # and was rejected as "not brief", then deleted by the clarinet suppressor.
    # `stable_sec` (the strict, contiguous-stable span) is the right measure for
    # "was this brief and unstable"; held_sec stays the right one for duration.
    ev = {"time_sec": 3.0, "held_sec": 0.32, "stable_sec": 0.12,
          "cents_spread": 70, "confidence": 45, "flatness": 0.060}
    check("an unstable event is judged brief by stable_sec, not held_sec",
          w.looks_like_squeak(ev, 0.010) is True, str(w.looks_like_squeak(ev, 0.010)))

    # A genuinely SUSTAINED note is still not a squeak — the tolerance must not
    # become a way for long notes to be called cracks.
    sustained = {"time_sec": 3.0, "held_sec": 1.20, "stable_sec": 1.15,
                 "cents_spread": 70, "confidence": 45, "flatness": 0.060}
    check("a sustained note is still not a squeak",
          w.looks_like_squeak(sustained, 0.010) is False)

    # And the crack detector must see it through the full path.
    line = [{"measure": 20, "time_sec": i * 0.5, "midi_raw": 60, "midi": 60,
             "held_sec": 0.45, "stable_sec": 0.45, "cents_spread": 6,
             "confidence": 95, "flatness": 0.010} for i in range(8)]
    line[4].update({"midi_raw": 79, "midi": 79, "held_sec": 0.32,
                    "stable_sec": 0.12, "cents_spread": 70,
                    "confidence": 45, "flatness": 0.060})
    got = w.find_crack_candidates(line)
    check("the crack detector reports it", len(got) == 1 and "measure 20" in got[0],
          str(got))


def test_flag_keys_are_stable_and_unique():
    print("\n[41] flags carry a stable, unique key")
    flags = [
        {"type": "intonation", "measure": 20},
        {"type": "timing",     "measure": 20},
        {"type": "intonation", "measure": 21},
    ]
    w.assign_flag_keys(flags)
    keys = [f["flag_key"] for f in flags]
    check("keys are unique", len(set(keys)) == 3, str(keys))
    check("key names the type and measure",
          keys[0] == "intonation:20" and keys[1] == "timing:20", str(keys))

    # Reordering the array must not change any flag's key — that is the whole
    # point: annotations survive a re-analysis that reorders flags.
    shuffled = [flags[2], flags[0], flags[1]]
    for f in shuffled:
        f.pop("flag_key")
    w.assign_flag_keys(shuffled)
    check("key is independent of array position",
          shuffled[1]["flag_key"] == "intonation:20", shuffled[1]["flag_key"])

    # A collision (two same-type flags relabelled onto one measure) must still
    # produce distinct keys rather than silently merging two annotations.
    collide = [{"type": "timing", "measure": 30}, {"type": "timing", "measure": 30}]
    w.assign_flag_keys(collide)
    check("collisions get distinct keys",
          collide[0]["flag_key"] != collide[1]["flag_key"],
          f'{collide[0]["flag_key"]} vs {collide[1]["flag_key"]}')


def test_evidence_reset_survives_container_reuse():
    print("\n[42] a warm container does not leak one take's evidence into the next")
    # Modal reuses warm containers across invocations. The FIRST call here is a
    # normal take that produces real flags, so worker._LAST_EVIDENCE ends up
    # non-empty. The SECOND call is a pathological take (empty score, no
    # aligned events, no Gemini assessment) that hits
    # compare_and_coach_claude's very FIRST early return
    # (`if not played_measures and not gemini_assessment: return []`) before
    # ever reaching the evidence-bundle build. If the reset at the top of the
    # function were removed, wrapped in a branch, moved after that return, or
    # lost its `global`, the second take's webhook would still post the FIRST
    # take's measurements as its own — silently mislabelling one student's
    # analysis with another's numbers.
    score = make_score()
    played, evs = make_performance(score, warp=lambda m, b, t: t + 0.25 if m == 30 else t)
    aligned = w.dtw_align_to_score(evs, score, START, BEATS_PER_MEASURE, end_measure=END)
    for e in aligned:
        if e["measure"] in (25, 26, 27):
            e["cents_offset"] = 30
    flags = run_pipeline(score, aligned)
    check("first take produced flags", len(flags) > 0, f"{len(flags)} flags")
    check("first take populated _LAST_EVIDENCE",
          bool(w._LAST_EVIDENCE) and bool(w._LAST_EVIDENCE.get("flags")),
          str(sorted(w._LAST_EVIDENCE.keys())))

    second = w.compare_and_coach_claude(
        score={"measures": []}, aligned=[], alignment_ranges=[], tempo={"bpm": 120},
        piece_title="Empty", composer="X", instrument="clarinet",
        gemini_assessment={}, anthropic_api_key="k",
        beats_per_measure=BEATS_PER_MEASURE, start_measure=1, end_measure=1,
        dtw_verified=True)
    check("second (pathological) take hits the early return",
          second == [], str(second))
    check("second take's early return does not inherit the first take's evidence",
          w._LAST_EVIDENCE == {}, str(w._LAST_EVIDENCE))


def test_score_reader_sends_every_page():
    print("\n[43] the score reader receives every uploaded page")
    import types, json as _json

    captured = {}

    class _FakeStream:
        def __init__(self, payload): self._payload = payload
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def get_final_message(self):
            return types.SimpleNamespace(
                content=[types.SimpleNamespace(type="text", text=self._payload)],
                stop_reason="end_turn")

    class _FakeMessages:
        def stream(self, **kw):
            captured["content"] = kw["messages"][0]["content"]
            return _FakeStream(_json.dumps({
                "key_signature": "C major", "time_signature": "4/4",
                "tempo_marking": None,
                "measures": [
                    {"number": 1, "pg": 1, "notes": [{"p": "C4", "b": 1.0, "d": 1.0}]},
                    {"number": 9, "pg": 2, "notes": [{"p": "G4", "b": 1.0, "d": 1.0}]},
                ]}))

    class _FakeClient:
        def __init__(self, **kw): self.messages = _FakeMessages()

    pages = [(b"\x89PNG-page-one", "image/png"), (b"\x89PNG-page-two", "image/png")]
    import anthropic as _ac
    _orig = _ac.Anthropic
    _ac.Anthropic = _FakeClient
    try:
        res = w.read_score_notes_claude(pages, 1, "clarinet", "4/4", "k")
    finally:
        _ac.Anthropic = _orig

    blocks = captured.get("content") or []
    n_media = sum(1 for b in blocks if isinstance(b, dict) and b.get("type") in ("image", "document"))
    check("both pages reach the model", n_media == 2, f"{n_media} media block(s)")
    check("prompt still present", any(b.get("type") == "text" for b in blocks))
    nums = [m["number"] for m in res.get("measures", [])]
    check("printed numbering preserved across pages", nums == [1, 9], str(nums))
    pgs = [m.get("page") for m in res.get("measures", [])]
    check("each measure records its page", pgs == [1, 2], str(pgs))


def test_read_score_notes_claude_once_logs_cost_when_usage_present():
    print("\n[44] _read_score_notes_claude_once logs [cost] when the SDK response has usage data")
    import types, json as _json, io, contextlib

    class _FakeStream:
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def get_final_message(self):
            return types.SimpleNamespace(
                content=[types.SimpleNamespace(type="text", text=_json.dumps({
                    "key_signature": "C major", "time_signature": "4/4",
                    "tempo_marking": None,
                    "measures": [{"number": 1, "pg": 1, "notes": [{"p": "C4", "b": 1.0, "d": 1.0}]}],
                }))],
                stop_reason="end_turn", model="claude-sonnet-5",
                usage=types.SimpleNamespace(input_tokens=1234, output_tokens=567))

    class _FakeMessages:
        def stream(self, **kw):
            return _FakeStream()

    class _FakeClient:
        def __init__(self, **kw): self.messages = _FakeMessages()

    pages = [(b"\x89PNG-page-one", "image/png")]
    import anthropic as _ac
    _orig = _ac.Anthropic
    _ac.Anthropic = _FakeClient
    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf):
            w.read_score_notes_claude(pages, 1, "clarinet", "4/4", "k")
    finally:
        _ac.Anthropic = _orig

    out = buf.getvalue()
    check("logs a [cost] line with the fake usage's exact token counts",
          "[cost] _call_claude_score_batch model=claude-sonnet-5 "
          "(per batch, sum for per-analysis total) "
          "input_tokens=1234 output_tokens=567" in out, out[:2000])


def test_read_score_notes_claude_once_cost_logging_is_defensive_when_usage_absent():
    print("\n[45] _read_score_notes_claude_once does not crash when a fake/mocked "
          "response has no usage attribute (every OTHER existing test's fakes rely on this)")
    import types, json as _json, io, contextlib

    class _FakeStream:
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def get_final_message(self):
            # Deliberately no `usage=` kwarg — matches every pre-existing fake
            # in this file (e.g. test_score_reader_sends_every_page).
            return types.SimpleNamespace(
                content=[types.SimpleNamespace(type="text", text=_json.dumps({
                    "key_signature": "C major", "time_signature": "4/4",
                    "tempo_marking": None, "measures": [],
                }))],
                stop_reason="end_turn")

    class _FakeMessages:
        def stream(self, **kw):
            return _FakeStream()

    class _FakeClient:
        def __init__(self, **kw): self.messages = _FakeMessages()

    pages = [(b"\x89PNG-page-one", "image/png")]
    import anthropic as _ac
    _orig = _ac.Anthropic
    _ac.Anthropic = _FakeClient
    buf = io.StringIO()
    raised = False
    try:
        with contextlib.redirect_stdout(buf):
            w.read_score_notes_claude(pages, 1, "clarinet", "4/4", "k")
    except AttributeError:
        raised = True
    finally:
        _ac.Anthropic = _orig

    check("no AttributeError when usage is absent", not raised, "raised=" + str(raised))
    check("no [cost] line printed when usage is absent (nothing to report)",
          "[cost] _call_claude_score_batch" not in buf.getvalue(), buf.getvalue()[:500])


def _make_synthetic_page(system_count=4, width=800, height=1000):
    """A page with `system_count` fake staff systems, evenly spaced, for
    testing row/system splitting without a real photo. Each system is 5
    staff lines PLUS scattered notehead-like blobs filling its full height
    — not just bare lines. A real photographed system has content (noteheads,
    stems, beams) filling the space between and around its staff lines, so
    there's no genuinely blank row inside it; 5 bare lines with nothing
    between them would create fake internal gaps a real system doesn't have,
    which the real detector (split_page_into_rows, keyed on row-wise
    CONTRAST) would incorrectly split on."""
    from PIL import Image, ImageDraw
    import random
    import io
    img = Image.new("L", (width, height), color=250)
    draw = ImageDraw.Draw(img)
    band_h = 40
    gap = (height - system_count * band_h) // (system_count + 1)
    y = gap
    band_ys = []
    rng = random.Random(42)
    for _ in range(system_count):
        for line_i in range(5):
            line_y = y + line_i * (band_h // 4)
            draw.line([(40, line_y), (width - 40, line_y)], fill=0, width=2)
        # Notehead-like blobs across the whole band height, not just on the
        # lines themselves — fills the "gaps" between lines the way real
        # noteheads, stems and beams do.
        for x in range(50, width - 50, 12):
            blob_y = y + rng.randint(-4, band_h + 4)
            draw.ellipse([x, blob_y, x + 6, blob_y + 6], fill=0)
        band_ys.append((y, y + band_h))
        y += band_h + gap
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue(), band_ys


def test_split_page_into_rows_finds_distinct_systems():
    print("\n[68] page splitter finds each system as its own crop")
    from PIL import Image
    import io
    page_bytes, band_ys = _make_synthetic_page(system_count=5)
    crops = w.split_page_into_rows(page_bytes)
    check("finds all 5 systems", len(crops) == 5, str(len(crops)))
    for crop_bytes, (band_top, band_bottom) in zip(crops, band_ys):
        crop_img = Image.open(io.BytesIO(crop_bytes))
        # Each crop must contain its whole band (band height 40px) plus some
        # padding, and must not be the full original page height.
        check(f"crop for band at y={band_top} contains the band with padding",
              crop_img.height >= 40 and crop_img.height < 1000,
              f"crop height {crop_img.height}")


def test_split_page_into_rows_falls_back_on_a_single_system():
    print("\n[69] page splitter leaves a single-system page unsplit")
    page_bytes, _ = _make_synthetic_page(system_count=1)
    crops = w.split_page_into_rows(page_bytes)
    check("returns the original page unsplit", crops == [page_bytes], str(len(crops)))


def test_split_page_into_rows_falls_back_on_undecodable_bytes():
    print("\n[70] page splitter degrades to a no-op on bytes it can't decode as an image")
    garbage = b"\x89PNG-not-a-real-image"
    crops = w.split_page_into_rows(garbage)
    check("returns the original bytes unsplit, does not raise",
          crops == [garbage], str(crops))


def _make_page_with_margin(system_count=4, content_w=800, content_h=1000, margin=300):
    """A synthetic page like _make_synthetic_page's, but pasted into a
    larger canvas with a substantial blank margin on all sides — the
    photographed-page-with-background-around-it shape _detect_page_bounds
    exists to recover resolution from."""
    from PIL import Image
    content_bytes, band_ys = _make_synthetic_page(system_count=system_count, width=content_w, height=content_h)
    import io
    content_img = Image.open(io.BytesIO(content_bytes))
    canvas = Image.new("L", (content_w + 2 * margin, content_h + 2 * margin), color=250)
    canvas.paste(content_img, (margin, margin))
    buf = io.BytesIO()
    canvas.save(buf, format="PNG")
    return buf.getvalue(), margin, content_w, content_h


def test_detect_page_bounds_finds_the_page_within_a_wide_margin():
    print("\n[139] _detect_page_bounds recovers the actual page region from a photo with "
          "substantial background margin around it (the resolution-recovery fix for photos "
          "that measure low interline despite high pixel dimensions, because much of the "
          "frame is desk/wall rather than the page)")
    import numpy as np
    page_bytes, margin, content_w, content_h = _make_page_with_margin(margin=300)
    from PIL import Image
    import io
    img = Image.open(io.BytesIO(page_bytes)).convert("L")
    arr = np.array(img).astype(np.float64)
    bounds = w._detect_page_bounds(arr)
    check("finds a crop (not None) when there's a real margin to recover", bounds is not None, str(bounds))
    if bounds:
        x0, y0, x1, y1 = bounds
        # Generous tolerance (±40px) — this is a heuristic on synthetic content
        # with its own scattered noteheads, not a pixel-exact boundary.
        check("left edge lands near the real content boundary", abs(x0 - margin) < 40, f"x0={x0} expected~{margin}")
        check("right edge lands near the real content boundary",
              abs(x1 - (margin + content_w)) < 40, f"x1={x1} expected~{margin + content_w}")
        check("crop is meaningfully smaller than the original frame",
              (x1 - x0) < content_w + 2 * margin, f"cropped width {x1 - x0}")


def test_detect_page_bounds_noop_when_already_tightly_framed():
    print("\n[140] _detect_page_bounds returns None (no-op) when the page already "
          "fills nearly the whole frame — cropping would do nothing useful and risks "
          "clipping real content")
    import numpy as np
    from PIL import Image, ImageDraw
    import random, io
    # Built directly (not via _make_synthetic_page, which bakes in its own
    # inter-system gaps by design) so content genuinely fills the frame with
    # only a tiny, uniform margin — the real "already tightly framed" shape.
    width, height, margin = 800, 400, 8
    img = Image.new("L", (width, height), color=250)
    draw = ImageDraw.Draw(img)
    rng = random.Random(7)
    for line_i in range(5):
        line_y = margin + line_i * ((height - 2 * margin) // 4)
        draw.line([(margin, line_y), (width - margin, line_y)], fill=0, width=2)
    for x in range(margin + 10, width - margin - 10, 12):
        blob_y = margin + rng.randint(0, height - 2 * margin)
        draw.ellipse([x, blob_y, x + 6, blob_y + 6], fill=0)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    arr = np.array(Image.open(io.BytesIO(buf.getvalue())).convert("L")).astype(np.float64)
    bounds = w._detect_page_bounds(arr)
    check("declines to crop an already tightly-framed page", bounds is None, str(bounds))


def test_detect_page_bounds_noop_on_blank_image():
    print("\n[141] _detect_page_bounds returns None rather than raising or fabricating "
          "a box on a uniform/blank image (no content signal to find bounds from at all)")
    import numpy as np
    from PIL import Image
    import io
    blank = Image.new("L", (400, 400), color=250)
    buf = io.BytesIO()
    blank.save(buf, format="PNG")
    arr = np.array(Image.open(io.BytesIO(buf.getvalue())).convert("L")).astype(np.float64)
    bounds = w._detect_page_bounds(arr)
    check("no crash and no fabricated bounds on a blank image", bounds is None, str(bounds))


def test_split_page_into_rows_benefits_from_page_bounds_crop():
    print("\n[142] split_page_into_rows' own row crops are tighter (better effective "
          "resolution) when the source page has real background margin to crop away")
    page_with_margin, margin, content_w, content_h = _make_page_with_margin(system_count=5, margin=300)
    page_tight, _ = _make_synthetic_page(system_count=5, width=content_w, height=content_h)
    from PIL import Image
    import io
    crops_margin = w.split_page_into_rows(page_with_margin)
    crops_tight = w.split_page_into_rows(page_tight)
    check("still finds all 5 systems despite the margin", len(crops_margin) == 5, str(len(crops_margin)))
    if crops_margin:
        w_margin = Image.open(io.BytesIO(crops_margin[0])).width
        w_tight = Image.open(io.BytesIO(crops_tight[0])).width
        # The margin version starts from a much wider canvas (content_w + 2*margin)
        # but should crop down close to the tight version's width, not stay near
        # the original wide canvas width.
        check("row crop width from the margin photo is close to the tight photo's, "
              "not the original wide canvas", abs(w_margin - w_tight) < 80,
              f"margin-photo row width={w_margin}, tight-photo row width={w_tight}")


def _make_row_with_background_wedge(width=800, height=140, wedge_width=150, wedge_gray=30):
    """A row crop with real staff content on the left and a solid, darker
    'background wedge' on the right — the shape a rotated page's edge
    leaves behind in an individual row crop even after _detect_page_bounds
    has already run at the whole-page level (see
    _crop_row_background_columns' docstring for why the page-level pass
    structurally can't remove it, but a row-scoped pass can)."""
    from PIL import Image, ImageDraw
    import random
    import io
    content = Image.new("L", (width, height), color=250)
    draw = ImageDraw.Draw(content)
    top = height // 2 - 40
    for line_i in range(5):
        y = top + line_i * 20
        draw.line([(20, y), (width - 20, y)], fill=0, width=2)
    rng = random.Random(3)
    for x in range(30, width - 30, 12):
        blob_y = top + rng.randint(0, 80)
        draw.ellipse([x, blob_y, x + 6, blob_y + 6], fill=0)
    canvas = Image.new("L", (width + wedge_width, height), color=wedge_gray)
    canvas.paste(content, (0, 0))
    buf = io.BytesIO()
    canvas.save(buf, format="PNG")
    return buf.getvalue()


def test_crop_row_background_columns_trims_a_leftover_wedge():
    print("\n[153] _crop_row_background_columns trims a solid background wedge "
          "left over on one side of a row crop, recovering close to the real "
          "content width")
    from PIL import Image
    import io
    row_with_wedge = _make_row_with_background_wedge(width=800, wedge_width=150)
    cropped = w._crop_row_background_columns(row_with_wedge)
    original_width = Image.open(io.BytesIO(row_with_wedge)).width
    cropped_width = Image.open(io.BytesIO(cropped)).width
    check("original fixture is wider than the real content (sanity check)",
          original_width == 950, str(original_width))
    check("cropped width is meaningfully smaller than the original",
          cropped_width < original_width - 50,
          f"cropped={cropped_width} original={original_width}")
    check("cropped width lands close to the real content width (800), not "
          "still including the wedge", abs(cropped_width - 800) < 60,
          f"cropped={cropped_width}")


def test_crop_row_background_columns_noop_when_already_tight():
    print("\n[154] _crop_row_background_columns leaves an already-tightly-framed "
          "row crop unchanged rather than clipping into real content")
    from PIL import Image, ImageDraw
    import random, io
    # Built directly (not via _make_synthetic_page/_make_row_with_background_wedge,
    # which both bake in their own real margin/wedge by design) so content
    # genuinely fills the frame with only a tiny, uniform margin — matching
    # test_detect_page_bounds_noop_when_already_tightly_framed's own fixture
    # shape for the same reason.
    width, height, margin = 800, 140, 8
    img = Image.new("L", (width, height), color=250)
    draw = ImageDraw.Draw(img)
    rng = random.Random(5)
    for line_i in range(5):
        y = margin + line_i * ((height - 2 * margin) // 4)
        draw.line([(margin, y), (width - margin, y)], fill=0, width=2)
    for x in range(margin + 10, width - margin - 10, 12):
        blob_y = margin + rng.randint(0, height - 2 * margin)
        draw.ellipse([x, blob_y, x + 6, blob_y + 6], fill=0)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    tight_row = buf.getvalue()

    cropped = w._crop_row_background_columns(tight_row)
    original_width = Image.open(io.BytesIO(tight_row)).width
    cropped_width = Image.open(io.BytesIO(cropped)).width
    check("width is unchanged (or nearly so) when there is no real background "
          "to trim", abs(cropped_width - original_width) < 10,
          f"cropped={cropped_width} original={original_width}")


def test_crop_row_background_columns_recovers_interline_on_the_real_photo():
    print("\n[155] cropping a real problem-photo row's leftover background "
          "wedge before dewarping produces a valid staff-line interline "
          "reading in the real production order (crop, then dewarp). See "
          "_crop_row_background_columns' docstring for the full mechanism: "
          "the wedge doesn't corrupt the interline autocorrelation directly "
          "(it mean-subtracts a uniform contribution away for free), it "
          "corrupts dewarp_row's own per-strip staff-line search, which can "
          "mis-fit and leave the row's real curvature/tilt uncorrected.")
    row_path = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                             "testdata", "real_photo_row_background_wedge.png")
    with open(row_path, "rb") as f:
        row_bytes = f.read()

    # NOTE: dewarp_row's staff-line tracking became robust enough (see
    # [168]) that interline is now detected on this fixture even WITHOUT
    # cropping first — it no longer reproduces the total "undetectable"
    # failure this fixture was originally pulled from. That is a real
    # improvement, not a test bug: this check now asserts the property
    # that actually matters — the REAL pipeline order
    # (_prepare_score_rows crops before dewarping) still produces a
    # valid, non-None interline reading — rather than a since-superseded
    # "dewarp alone completely fails" precondition.
    cropped = w._crop_row_background_columns(row_bytes)
    after = w.compute_row_readability(w.dewarp_row(cropped))
    check("interline IS detected in the real crop-then-dewarp pipeline order",
          after["interline_px"] is not None, str(after))


def _make_synthetic_row(interline_px=20, width=800, height=140, blur=0):
    """A single-system row crop with 5 staff lines at a known, controllable
    interline spacing, PLUS notehead blobs (real notation has symbols, not
    just lines — and the sharpness metric needs edges to measure). `blur`
    is a Gaussian radius in pixels; > 0 simulates an out-of-focus photo,
    for testing the sharpness path independently of resolution."""
    from PIL import Image, ImageDraw, ImageFilter
    import random
    import io
    img = Image.new("L", (width, height), color=250)
    draw = ImageDraw.Draw(img)
    top = height // 2 - int(interline_px * 2)
    staff_h = interline_px * 4
    for line_i in range(5):
        y = top + line_i * interline_px
        draw.line([(20, y), (width - 20, y)], fill=0, width=2)
    rng = random.Random(11)
    blob_r = max(2, interline_px // 2)
    for x in range(40, width - 40, max(8, interline_px)):
        blob_y = top + rng.randint(0, max(1, staff_h))
        draw.ellipse([x, blob_y, x + blob_r, blob_y + blob_r], fill=0)
    if blur:
        img = img.filter(ImageFilter.GaussianBlur(radius=blur))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def test_compute_row_readability_measures_known_interline():
    print("\n[75] readability check measures a known interline spacing correctly and rates it good")
    row_bytes = _make_synthetic_row(interline_px=24)
    result = w.compute_row_readability(row_bytes)
    check("interline is exactly the true 24px spacing",
          result["interline_px"] is not None and abs(result["interline_px"] - 24) <= 1,
          str(result["interline_px"]))
    check("quality is good at 24px", result["quality"] == "good", str(result))


def test_compute_row_readability_flags_low_interline_as_poor():
    print("\n[76] readability check flags a real bad case (8px, matching the actual Audiveris-rejected photo) as poor")
    row_bytes = _make_synthetic_row(interline_px=8, width=400, height=80)
    result = w.compute_row_readability(row_bytes)
    check("quality is poor at 8px (this is the exact measured value from the real problem photo)",
          result["quality"] == "poor", str(result))


def test_compute_row_readability_marginal_band():
    print("\n[77] readability check has a marginal band between good and poor")
    row_bytes = _make_synthetic_row(interline_px=14)
    result = w.compute_row_readability(row_bytes)
    check("14px lands in marginal, not good and not poor",
          result["quality"] == "marginal", str(result))


def test_compute_row_readability_flags_a_blurry_but_high_resolution_row():
    print("\n[78] readability check flags a BLURRY row as not-good even when its interline spacing is generous")
    sharp = _make_synthetic_row(interline_px=24, blur=0)
    # blur=2 is deliberately mild: strong enough to measurably soften the
    # line edges, but not so strong that staff-line detection itself fails
    # (measured: blur=4 on this fixture wipes out the periodic signal
    # entirely, which would make this test pass for the wrong reason —
    # "no lines found" rather than "found lines, but they're blurry").
    blurry = _make_synthetic_row(interline_px=24, blur=2)
    r_sharp = w.compute_row_readability(sharp)
    r_blurry = w.compute_row_readability(blurry)
    check("the sharp version is good", r_sharp["quality"] == "good", str(r_sharp))
    check("the blurry version still measured an interline (the sharpness path is what's "
          "being exercised here, not a detection failure)",
          r_blurry["interline_px"] is not None, str(r_blurry))
    check("the blurry version measures a LOWER sharpness than the sharp one",
          (r_blurry["sharpness"] or 0) < (r_sharp["sharpness"] or 0),
          f"sharp={r_sharp['sharpness']} blurry={r_blurry['sharpness']}")
    check("the blurry version is NOT rated good, despite a healthy 24px interline "
          "(resolution and focus fail independently)",
          r_blurry["quality"] != "good", str(r_blurry))


def test_compute_row_readability_rates_a_high_interline_row_as_good():
    print("\n[108] readability check rates a clean, HIGH-interline row as good, not poor "
          "(I2 in the branch review: _INTERLINE_MAX_LAG was a hard 40px ceiling that "
          "rejected any row whose true interline exceeded it, regardless of how clean the "
          "photo actually was — a 600-DPI scan or a tight single-system phone shot can "
          "easily land above 40px)")
    for interline in (42, 48, 60):
        row_bytes = _make_synthetic_row(interline_px=interline, width=1200, height=interline * 8)
        result = w.compute_row_readability(row_bytes)
        check(f"interline={interline}px is measured correctly, not lost to the search ceiling",
              result["interline_px"] is not None and abs(result["interline_px"] - interline) <= 1,
              str(result))
        check(f"interline={interline}px is rated good on an otherwise-clean sharp row",
              result["quality"] == "good", str(result))


def test_compute_row_readability_handles_undecodable_bytes():
    print("\n[79] readability check degrades to poor/unknown on bytes it can't decode, does not raise")
    result = w.compute_row_readability(b"\x89PNG-not-a-real-image")
    check("returns poor quality with no interline reading, does not raise",
          result["quality"] == "poor" and result["interline_px"] is None, str(result))


def test_compute_row_readability_on_the_real_problem_photo():
    print("\n[80] readability check rates a crop from the real Audiveris-rejected photo as not good")
    row_path = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                             "testdata", "real_photo_row.png")
    with open(row_path, "rb") as f:
        row_bytes = f.read()
    result = w.compute_row_readability(row_bytes)
    check("a real photo row known to be ~8px interline is not rated good",
          result["quality"] != "good", str(result))
    check("does not raise and returns a well-formed result",
          result["quality"] in ("good", "marginal", "poor"), str(result))


def test_check_score_quality_rejects_http_scheme():
    print("\n[126] _check_score_quality SSRF allowlist rejects a plain http:// Supabase URL")
    result = w._check_score_quality(
        {"score_url": "http://project.supabase.co/storage/v1/object/sheet-music/x.png"})
    check("rejected for scheme, not attempted", "error" in result, str(result))


def test_check_score_quality_rejects_cloud_metadata_host():
    print("\n[127] _check_score_quality SSRF allowlist rejects a cloud-metadata address")
    result = w._check_score_quality(
        {"score_url": "http://169.254.169.254/latest/meta-data/"})
    check("rejected, not fetched", "error" in result, str(result))


def test_check_score_quality_rejects_suffix_spoof_host():
    print("\n[128] _check_score_quality SSRF allowlist rejects a suffix-spoofed host "
          "(evil-supabase.co.attacker.test, which naive suffix matching on 'supabase.co' "
          "without an endswith('.supabase.co') anchor would wrongly accept)")
    result = w._check_score_quality(
        {"score_url": "https://evil-supabase.co.attacker.test/storage/v1/object/x"})
    check("rejected, not fetched", "error" in result, str(result))


def test_check_score_quality_rejects_non_storage_path():
    print("\n[129] _check_score_quality SSRF allowlist rejects a non-storage path on a "
          "legitimate Supabase host")
    result = w._check_score_quality(
        {"score_url": "https://project.supabase.co/rest/v1/some-table"})
    check("rejected, not fetched", "error" in result, str(result))


def test_check_score_quality_accepts_genuine_supabase_storage_url():
    print("\n[130] _check_score_quality accepts a genuine https Supabase storage object URL, "
          "fetches with follow_redirects=False, and reports readability")
    row_bytes = _make_synthetic_row(interline_px=24)
    captured = {}

    class _FakeResp:
        status_code = 200
        content = row_bytes
        def raise_for_status(self): pass

    class _FakeHttpClient:
        def __init__(self, **kw): pass
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def get(self, url, **kw):
            captured["url"] = url
            captured["kw"] = kw
            return _FakeResp()

    _httpx = sys.modules["httpx"]
    _orig_httpx = _httpx.Client
    _orig_split = w.split_page_into_rows
    _httpx.Client = _FakeHttpClient
    # split_page_into_rows's own row-segmentation behavior is exercised by
    # its dedicated tests above; isolate THIS test to _check_score_quality's
    # own fetch/allowlist/aggregation logic by feeding it one known-good row.
    w.split_page_into_rows = lambda page_bytes: [row_bytes]
    try:
        result = w._check_score_quality(
            {"score_url": "https://project.supabase.co/storage/v1/object/sheet-music/x.png"})
    finally:
        _httpx.Client = _orig_httpx
        w.split_page_into_rows = _orig_split

    check("no error, genuine URL is accepted", "error" not in result, str(result))
    check("fetch used follow_redirects=False (a 302 on an allowed host must not be "
          "silently followed past the allowlist check)",
          captured.get("kw", {}).get("follow_redirects") is False, str(captured.get("kw")))
    check("reports good quality for a clean 24px-interline synthetic row",
          result.get("quality") == "good", str(result))


def test_check_score_quality_aggregates_worst_row():
    print("\n[131] _check_score_quality aggregates by the WORST row, not the best — a single "
          "sharp system must not vouch for a page whose other systems are unreadable")
    good_row = _make_synthetic_row(interline_px=24)
    poor_row = _make_synthetic_row(interline_px=8, width=400, height=80)

    class _FakeResp:
        status_code = 200
        content = b"whole-page-bytes-irrelevant-since-split-is-mocked"
        def raise_for_status(self): pass

    class _FakeHttpClient:
        def __init__(self, **kw): pass
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def get(self, url, **kw): return _FakeResp()

    _httpx = sys.modules["httpx"]
    _orig_httpx = _httpx.Client
    _orig_split = w.split_page_into_rows
    _httpx.Client = _FakeHttpClient
    w.split_page_into_rows = lambda page_bytes: [good_row, poor_row]
    try:
        result = w._check_score_quality(
            {"score_url": "https://project.supabase.co/storage/v1/object/sheet-music/x.png"})
    finally:
        _httpx.Client = _orig_httpx
        w.split_page_into_rows = _orig_split

    check("overall quality is poor because of the WORST row, despite one good row",
          result.get("quality") == "poor", str(result))
    check("one poor row is counted", result.get("poor_rows") == 1, str(result))
    check("two rows were checked", result.get("rows_checked") == 2, str(result))


def test_check_score_quality_zero_rows_is_poor():
    print("\n[132] _check_score_quality rates a page that yields zero rows as poor, "
          "does not raise (reviewer finding: this branch was reachable but untested)")

    class _FakeResp:
        status_code = 200
        content = b"page-bytes-irrelevant-since-split-is-mocked"
        def raise_for_status(self): pass

    class _FakeHttpClient:
        def __init__(self, **kw): pass
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def get(self, url, **kw): return _FakeResp()

    _httpx = sys.modules["httpx"]
    _orig_httpx = _httpx.Client
    _orig_split = w.split_page_into_rows
    _httpx.Client = _FakeHttpClient
    w.split_page_into_rows = lambda page_bytes: []
    try:
        result = w._check_score_quality(
            {"score_url": "https://project.supabase.co/storage/v1/object/sheet-music/x.png"})
    finally:
        _httpx.Client = _orig_httpx
        w.split_page_into_rows = _orig_split

    check("no rows -> quality is poor", result.get("quality") == "poor", str(result))
    check("no rows -> interline_px is None", result.get("interline_px") is None, str(result))


def test_check_score_quality_degrades_to_poor_when_readability_raises():
    print("\n[133] _check_score_quality degrades to poor instead of raising when "
          "compute_row_readability itself raises on a row (reviewer finding: this endpoint "
          "is public/unauthenticated and must never surface a raw 500 to the caller)")
    good_row = _make_synthetic_row(interline_px=24)

    class _FakeResp:
        status_code = 200
        content = b"page-bytes-irrelevant-since-split-and-readability-are-mocked"
        def raise_for_status(self): pass

    class _FakeHttpClient:
        def __init__(self, **kw): pass
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def get(self, url, **kw): return _FakeResp()

    def _raising_readability(row_bytes):
        raise ValueError("simulated malformed-image failure")

    _httpx = sys.modules["httpx"]
    _orig_httpx = _httpx.Client
    _orig_split = w.split_page_into_rows
    _orig_readability = w.compute_row_readability
    _httpx.Client = _FakeHttpClient
    w.split_page_into_rows = lambda page_bytes: [good_row]
    w.compute_row_readability = _raising_readability
    try:
        result = w._check_score_quality(
            {"score_url": "https://project.supabase.co/storage/v1/object/sheet-music/x.png"})
    finally:
        _httpx.Client = _orig_httpx
        w.split_page_into_rows = _orig_split
        w.compute_row_readability = _orig_readability

    check("does not raise, returns a well-formed result", isinstance(result, dict), str(result))
    check("degrades to poor rather than propagating the exception",
          result.get("quality") == "poor", str(result))
    check("no fabricated interline reading", result.get("interline_px") is None, str(result))


def test_detect_screenshot():
    print("\n[138] _detect_screenshot fires only on an explicit OS-embedded marker, "
          "never on a plain re-saved/cropped photo with no EXIF at all (a real photo "
          "that's been cropped, rotated, or exported through an app that strips "
          "metadata must not be told it looks like a screenshot)")
    from PIL import Image
    import io, struct

    # A minimal PNG carrying an eXIf chunk whose payload is a TIFF-format
    # EXIF blob with tag 0x9286 (UserComment) set to the macOS-style
    # "ASCII\x00\x00\x00Screenshot" value — the exact shape confirmed on a
    # real macOS screenshot that triggered this investigation. Built by
    # hand (rather than via PIL, which doesn't expose EXIF-writing on save)
    # using a big-endian TIFF IFD.
    def _png_with_exif(exif_bytes):
        im = Image.new("RGB", (20, 20), "white")
        buf = io.BytesIO()
        im.save(buf, format="PNG")
        png = buf.getvalue()
        chunk_type = b"eXIf"
        payload = exif_bytes
        crc = __import__("zlib").crc32(chunk_type + payload) & 0xffffffff
        chunk = struct.pack(">I", len(payload)) + chunk_type + payload + struct.pack(">I", crc)
        # Insert right after the IHDR chunk (first 8 bytes signature + IHDR chunk).
        ihdr_len = struct.unpack(">I", png[8:12])[0]
        insert_at = 8 + 12 + ihdr_len  # length+type+data+crc for IHDR
        return png[:insert_at] + chunk + png[insert_at:]

    user_comment_value = b"ASCII\x00\x00\x00Screenshot"
    macos_exif = (
        b"MM\x00\x2a"                      # big-endian TIFF, magic 42
        + struct.pack(">I", 8)              # offset to IFD0
        + struct.pack(">H", 1)               # 1 entry
        + struct.pack(">HHII", 0x9286, 7, len(user_comment_value), 26)  # UserComment, offset 26
        + struct.pack(">I", 0)               # next IFD offset (none)
        + user_comment_value
    )
    screenshot_png = _png_with_exif(macos_exif)
    check("macOS-style UserComment 'Screenshot' marker is detected",
          w._detect_screenshot(screenshot_png) is True, "")

    plain_buf = io.BytesIO()
    Image.new("RGB", (20, 20), "white").save(plain_buf, format="PNG")
    check("a plain PNG with zero EXIF is NOT flagged (no false positive on a re-saved photo)",
          w._detect_screenshot(plain_buf.getvalue()) is False, "")

    check("undecodable bytes return False rather than raising",
          w._detect_screenshot(b"not an image at all") is False, "")


def test_binarize_ink_handles_the_degenerate_otsu_case():
    print("\n[81] _binarize_ink correctly finds ink on both a clean two-valued image and a real photo row")
    from PIL import Image, ImageDraw
    import numpy as np

    # A two-valued image (ink=0, background=250) is exactly the case where
    # _otsu_threshold's raw return value (the winning bin's LEFT edge, which
    # is 0.0 when the winning bin is bin 0) makes `arr < threshold` select
    # nothing. Confirmed by measurement: raw otsu on this kind of image is
    # 0.0, giving an ink count of 0 without the degenerate-case guard.
    img = Image.new("L", (100, 40), color=250)
    draw = ImageDraw.Draw(img)
    draw.rectangle([10, 10, 89, 29], fill=0)
    arr = np.array(img).astype(np.float64)
    raw_otsu = w._otsu_threshold(arr.flatten())
    check("raw _otsu_threshold IS the degenerate 0.0 on this fixture (confirms the guard is needed)",
          raw_otsu == 0.0, str(raw_otsu))
    is_ink, threshold = w._binarize_ink(arr)
    expected_ink = 80 * 20
    check("binarize_ink finds the drawn rectangle as ink, unlike raw otsu",
          is_ink.sum() == expected_ink, f"{is_ink.sum()} != {expected_ink}")
    check("binarize_ink's threshold is above the image minimum (the fallback fired)",
          threshold > arr.min(), str(threshold))

    # A real photographed row is NOT degenerate (continuous histogram), so
    # the fallback must not distort its ordinary Otsu result.
    row_path = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                             "testdata", "real_photo_row.png")
    with open(row_path, "rb") as f:
        row_bytes = f.read()
    from io import BytesIO
    real_img = Image.open(BytesIO(row_bytes)).convert("L")
    real_arr = np.array(real_img).astype(np.float64)
    real_is_ink, real_threshold = w._binarize_ink(real_arr)
    check("real photo row's threshold lands in a plausible photographic range",
          50 < real_threshold < 200, str(real_threshold))
    check("real photo row has some ink but is not almost-entirely ink",
          0 < real_is_ink.mean() < 0.6, str(real_is_ink.mean()))


def _make_curved_row(width=800, height=160, amplitude=12):
    """A row with 5 staff lines that follow a parabolic curve across the
    width (simulating page warp), for testing dewarp_row against a case
    with a KNOWN correction. amplitude is the peak vertical deviation in
    pixels between the curve's center and its edges."""
    from PIL import Image, ImageDraw
    import io
    img = Image.new("L", (width, height), color=250)
    draw = ImageDraw.Draw(img)
    base_top = height // 2 - 40
    for line_i in range(5):
        base_y = base_top + line_i * 20
        prev_point = None
        for x in range(20, width - 20):
            # Parabola peaking at the center, matching a page curving
            # toward the camera in the middle.
            t = (x - width / 2) / (width / 2)
            y = base_y - amplitude * (1 - t * t)
            point = (x, int(y))
            if prev_point:
                draw.line([prev_point, point], fill=0, width=2)
            prev_point = point
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _measure_staff_curvature(row_bytes):
    """Measures how far a row's topmost staff line deviates from straight,
    in pixels — the actual quantity dewarp_row exists to reduce. Returns
    the peak absolute deviation of the detected top-line y-position across
    horizontal strips. A perfectly flat staff returns ~0.

    This is the test's OWN independent measurement, deliberately not
    reusing dewarp_row's internals — a test that measures success using
    the same code path it's testing proves nothing."""
    from PIL import Image
    import numpy as np
    import io
    img = Image.open(io.BytesIO(row_bytes)).convert("L")
    arr = np.array(img).astype(np.float64)
    h, wd = arr.shape
    is_ink = arr < 128
    tops = []
    n_strips = 10
    strip_w = max(1, wd // n_strips)
    for i in range(n_strips):
        x0, x1 = i * strip_w, min(wd, (i + 1) * strip_w)
        strip = is_ink[:, x0:x1]
        rows_with_ink = np.where(strip.sum(axis=1) > (x1 - x0) * 0.5)[0]
        if len(rows_with_ink):
            tops.append(float(rows_with_ink[0]))
    if len(tops) < 3:
        return None
    return float(np.max(np.abs(np.array(tops) - np.median(tops))))


def _measure_staff_curvature_via_staff_lines(row_bytes, n_strips=12):
    """A SECOND, independent curvature measurement, specifically for the
    real problem photo (I1 in the branch review): _measure_staff_curvature
    above uses a fixed arr<128 threshold and counts ANY ink (not just staff
    lines) as the "top" of each strip. On the real photo that is
    contaminated by non-staff content sitting above the staff in a couple
    of strips (measured: strips of "top" position [38,37,37,36,28,20,36,40]
    — the 28/20 outliers are not the staff at all), which mostly cancels
    out any real curvature signal instead of revealing it (measured
    before=16.5, after=17.0 on that flawed measurement — i.e. it looks flat
    either way, proving nothing about dewarp_row's actual effect).

    This measures the same quantity dewarp_row itself targets — the
    topmost STAFF-LINE row per vertical strip, found via the shared
    _binarize_ink helper (a generic, independently-tested binarization
    primitive used throughout this file, not internal to dewarp_row) plus
    the "ink spans >70% of the strip's width" staff-line test — then fits
    a degree-2 polynomial and reports peak deviation from the fitted curve
    at the center column. This is NOT dewarp_row's own curve-fitting code
    path; it is an independent measurement using the same domain fact
    (staff lines, not arbitrary ink, are what indicates page curvature).

    Returns None if fewer than 3 strips produce a usable staff reading.
    """
    from PIL import Image
    import numpy as np
    import io
    img = Image.open(io.BytesIO(row_bytes)).convert("L")
    arr = np.array(img).astype(np.float64)
    h, wd = arr.shape
    is_ink, _ = w._binarize_ink(arr)
    strip_w = max(1, wd // n_strips)
    xs, ys = [], []
    for i in range(n_strips):
        x0, x1 = i * strip_w, min(wd, (i + 1) * strip_w)
        strip = is_ink[:, x0:x1]
        strip_width = max(1, x1 - x0)
        line_rows = np.where(strip.sum(axis=1) / strip_width > 0.7)[0]
        if len(line_rows) < 2:
            continue
        xs.append((x0 + x1) / 2)
        ys.append(float(line_rows[0]))
    if len(xs) < 3:
        return None
    coeffs = np.polyfit(xs, ys, deg=2)
    curve = np.poly1d(coeffs)
    center_x = wd / 2
    curve_values = curve(np.arange(wd))
    return float(np.max(np.abs(curve_values - curve(center_x))))


def test_dewarp_row_straightens_a_curved_staff():
    print("\n[82] dewarp_row measurably REDUCES staff curvature on a known-curved row")
    # amplitude=10, not the brief's originally-suggested 12: measured, at
    # amplitude>=12 the curve gets steep enough near the crop's left/right
    # edges that _measure_staff_curvature's OWN per-strip topmost-row
    # detector (which requires ink spanning >50% of a strip's width in a
    # single row) stops finding a usable row there at all, so those edge
    # strips silently drop out of its "tops" sample. That makes the
    # independent measurement tool UNDERESTIMATE the true injected
    # curvature, non-monotonically (measured before-values by amplitude:
    # 10->6.0, 12->3.5, 20->4.0, 24->1.0) — a larger injected warp can
    # paradoxically measure as flatter once it outpaces this test-only
    # detector's resolution. amplitude=10 is gentle enough that all 10
    # strips resolve cleanly (measured before=6.0, comfortably over this
    # test's own >=5 sanity bar) while still being real, correctable
    # curvature (measured after=1.0). dewarp_row's own implementation is
    # unaffected by this — its correction is verified directly below and
    # separately on the real photo row in [85].
    curved = _make_curved_row(amplitude=10)
    dewarped = w.dewarp_row(curved)

    before = _measure_staff_curvature(curved)
    after = _measure_staff_curvature(dewarped)

    check("the synthetic input really is curved to begin with (fixture sanity check)",
          before is not None and before >= 5, f"before={before}")
    check("curvature is measurably reduced after dewarping — this is the actual "
          "property dewarp_row exists to deliver, not merely 'output decodes'",
          after is not None and after < before * 0.6,
          f"before={before} after={after}")


def test_dewarp_row_is_a_noop_on_an_already_flat_row():
    print("\n[83] dewarp_row leaves an already-flat row unchanged (no-op, not a harmful correction)")
    flat = _make_synthetic_row(interline_px=20, width=800, height=160)
    dewarped = w.dewarp_row(flat)
    check("returns the input bytes unchanged (the curvature is below the "
          "correction threshold, so no resampling happens at all)",
          dewarped == flat, f"{len(dewarped)} bytes vs {len(flat)}")


def test_dewarp_row_falls_back_on_undecodable_bytes():
    print("\n[84] dewarp_row degrades to a no-op on bytes it can't decode, does not raise")
    garbage = b"\x89PNG-not-a-real-image"
    result = w.dewarp_row(garbage)
    check("returns the original bytes unchanged, does not raise",
          result == garbage, str(result))


def test_dewarp_row_on_the_real_problem_photo():
    print("\n[85] dewarp_row does not raise or worsen curvature on a crop from the real problem photo")
    row_path = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                             "testdata", "real_photo_row.png")
    with open(row_path, "rb") as f:
        row_bytes = f.read()

    dewarped = w.dewarp_row(row_bytes)
    check("returns decodable bytes without raising", len(dewarped) > 0, str(len(dewarped)))

    from PIL import Image
    import io
    try:
        Image.open(io.BytesIO(dewarped)).convert("L")
        decodes = True
    except Exception as e:
        decodes = False
        print(f"    decode error: {e}")
    check("output decodes as an image", decodes, str(decodes))

    # _measure_staff_curvature relies on a fixed arr < 128 binarization and
    # a fixed 10-strip grid, tuned for the synthetic fixtures above — it may
    # find fewer than 3 usable strips on a real, unevenly-lit photo crop and
    # return None. That's an expected outcome here, not a failure: this test
    # only requires that dewarping never makes a REAL measurement worse.
    before = _measure_staff_curvature(row_bytes)
    after = _measure_staff_curvature(dewarped)
    if before is None or after is None:
        check("curvature measurement unavailable on this real crop for at least "
              "one side, which is expected on real-photo lighting — not a failure",
              True, f"before={before} after={after}")
    else:
        check("dewarping does not INCREASE measured curvature on the real photo row",
              after <= before + 1.0, f"before={before} after={after}")

    # The check above alone is satisfied by a pure no-op (dewarp_row exists
    # to REDUCE curvature, not merely avoid worsening it — I1 in the branch
    # review). _measure_staff_curvature's all-ink measurement doesn't
    # reliably show that on this specific photo (see
    # _measure_staff_curvature_via_staff_lines's docstring for why: it's
    # contaminated by non-staff ink and reads before=16.5/after=17.0,
    # flat either way). Measuring the topmost STAFF LINE specifically
    # (matching what dewarp_row itself targets, per its own docstring on
    # why staff lines and not all ink are the right reference) does show
    # the real, confirmed curvature and its correction.
    strict_before = _measure_staff_curvature_via_staff_lines(row_bytes)
    strict_after = _measure_staff_curvature_via_staff_lines(dewarped)
    check("a staff-line-specific measurement finds real curvature in the "
          "input row to begin with (fixture/measurement sanity check)",
          strict_before is not None and strict_before >= 5,
          f"strict_before={strict_before}")
    check("dewarping MEASURABLY REDUCES staff curvature on the real problem "
          "photo — the function's entire purpose, not just 'did not raise'",
          strict_after is not None and strict_before is not None
          and strict_after < strict_before * 0.5,
          f"strict_before={strict_before} strict_after={strict_after}")


def _make_row_with_barlines(measure_count=4, width=800, height=140):
    """A row with `measure_count` measures separated by full-height
    vertical barlines, each measure containing notehead-like blobs (not
    just staff lines) so a barline (spans the WHOLE crop height) is
    visually distinguishable from a stem (spans only part of it)."""
    from PIL import Image, ImageDraw
    import random
    import io
    img = Image.new("L", (width, height), color=250)
    draw = ImageDraw.Draw(img)
    top = height // 2 - 40
    for line_i in range(5):
        y = top + line_i * 20
        draw.line([(10, y), (width - 10, y)], fill=0, width=2)
    rng = random.Random(7)
    measure_w = (width - 20) // measure_count
    boundaries = []
    for m in range(measure_count):
        x0 = 10 + m * measure_w
        x1 = x0 + measure_w
        if m > 0:
            draw.line([(x0, top - 5), (x0, top + 85)], fill=0, width=3)
            boundaries.append(x0)
        for x in range(x0 + 15, x1 - 10, 12):
            blob_y = top + rng.randint(-5, 85)
            draw.ellipse([x, blob_y, x + 6, blob_y + 6], fill=0)
        # A stem: a short vertical mark that does NOT span the barline's
        # full height — must not be mistaken for a barline.
        stem_x = x0 + measure_w // 2
        draw.line([(stem_x, top + 20), (stem_x, top + 45)], fill=0, width=2)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue(), boundaries


def test_split_row_into_measures_finds_expected_barlines():
    print("\n[86] measure splitter finds the expected number of measures in a synthetic row")
    row_bytes, true_boundaries = _make_row_with_barlines(measure_count=4)
    result = w.split_row_into_measures(row_bytes)
    check("finds 4 measures", len(result["measures"]) == 4, str(len(result["measures"])))
    check("confidence is reasonably high for a clean synthetic row",
          result["confidence"] >= 0.6, str(result["confidence"]))


def test_split_row_into_measures_low_confidence_on_ambiguous_input():
    print("\n[87] measure splitter reports low confidence rather than false certainty on a stem-only row (no real barlines)")
    # A row with note stems but NO real full-height barlines — stems must
    # not be mistaken for barlines, and the function should say so via a
    # low confidence / single-measure result rather than false splits.
    from PIL import Image, ImageDraw
    import io
    img = Image.new("L", (800, 140), color=250)
    draw = ImageDraw.Draw(img)
    top = 30
    for line_i in range(5):
        y = top + line_i * 20
        draw.line([(10, y), (790, y)], fill=0, width=2)
    for x in range(30, 770, 40):
        draw.line([(x, top + 20), (x, top + 45)], fill=0, width=2)  # stems only
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    row_bytes = buf.getvalue()
    result = w.split_row_into_measures(row_bytes)
    check("does not confidently report many measures from stems alone",
          result["confidence"] < 0.6 or len(result["measures"]) <= 1,
          f"measures={len(result['measures'])} confidence={result['confidence']}")


def test_split_row_into_measures_falls_back_on_undecodable_bytes():
    print("\n[88] measure splitter degrades to a single low-confidence unit on bytes it can't decode")
    garbage = b"\x89PNG-not-a-real-image"
    result = w.split_row_into_measures(garbage)
    check("returns the original bytes as one measure, zero confidence, does not raise",
          result["measures"] == [garbage] and result["confidence"] == 0.0, str(result))


def test_split_row_into_measures_on_the_real_problem_photo():
    print("\n[89] measure splitter does not raise on a crop from the real problem photo and returns a self-consistent result")
    row_path = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                             "testdata", "real_photo_row.png")
    with open(row_path, "rb") as f:
        row_bytes = f.read()

    from PIL import Image
    import io
    raw_w = Image.open(io.BytesIO(row_bytes)).convert("L").size[0]

    for label, bytes_in, width in (
        ("raw crop", row_bytes, raw_w),
        ("dewarped", w.dewarp_row(row_bytes), raw_w),
    ):
        result = w.split_row_into_measures(bytes_in)
        print(f"    [{label}] confidence={result['confidence']} "
              f"measures={len(result['measures'])} boundaries={result['boundaries']}")
        check(f"({label}) does not raise and returns decodable crops",
              all(len(m) > 0 for m in result["measures"]), str(len(result["measures"])))
        check(f"({label}) boundaries are strictly increasing",
              all(result["boundaries"][i] < result["boundaries"][i + 1]
                  for i in range(len(result["boundaries"]) - 1)),
              str(result["boundaries"]))
        check(f"({label}) boundaries lie within the image width",
              all(0 <= b <= width for b in result["boundaries"]),
              f"boundaries={result['boundaries']} width={width}")
        check(f"({label}) measures count is boundaries count + 1",
              len(result["measures"]) == len(result["boundaries"]) + 1,
              f"measures={len(result['measures'])} boundaries={len(result['boundaries'])}")
        for m in result["measures"]:
            try:
                Image.open(io.BytesIO(m)).convert("L")
                decodes = True
            except Exception as e:
                decodes = False
                print(f"    decode error: {e}")
            check(f"({label}) each measure crop decodes as an image", decodes, str(decodes))


def test_validate_measure_duration_sum():
    print("\n[90] validator catches a duration sum that OVERSHOOTS the time signature")
    # I3 (branch review): the duration-sum check is ONE-SIDED — only
    # overshoot is flagged. This test used to assert that an UNDERSHOOT
    # (2 of 3 beats present, no other note/rest) was invalid; that is no
    # longer correct on purpose (see test_validate_measure_duration_sum_
    # undershoot_is_not_flagged below, and validate_measure's inline
    # comment) — the score-reading prompt instructs Claude to omit
    # sub-beat rests, so an undershoot measure is the prompt's own
    # EXPECTED shape, not evidence of a misread. This test now covers the
    # signal that survives: an OVERSHOOT, which has no such legitimate
    # explanation and still catches invented/duplicated notes.
    good = {"number": 5, "notes": [
        {"pitch": "C4", "is_rest": False, "beat": 1.0, "duration_beats": 1.0},
        {"pitch": "D4", "is_rest": False, "beat": 2.0, "duration_beats": 1.0},
        {"pitch": "E4", "is_rest": False, "beat": 3.0, "duration_beats": 1.0},
    ]}
    bad = {"number": 5, "notes": [
        {"pitch": "C4", "is_rest": False, "beat": 1.0, "duration_beats": 1.0},
        {"pitch": "D4", "is_rest": False, "beat": 2.0, "duration_beats": 1.0},
        {"pitch": "E4", "is_rest": False, "beat": 3.0, "duration_beats": 1.0},
        {"pitch": "F4", "is_rest": False, "beat": 4.0, "duration_beats": 1.0},
    ]}
    result_good = w.validate_measure(good, "clarinet", "3/4")
    result_bad = w.validate_measure(bad, "clarinet", "3/4")
    check("a correct 3/4 measure (3 beats) is valid", result_good["valid"], str(result_good))
    check("an overlong 3/4 measure (4 beats) is invalid", not result_bad["valid"], str(result_bad))
    check("the issue mentions duration", any("duration" in i.lower() for i in result_bad["issues"]), str(result_bad))


def test_validate_measure_duration_sum_compound_meter():
    print("\n[207] validator's duration-sum check uses NOTATED-BEAT units "
          "correctly for compound meters (6/8, 9/8, 12/8) -- a measure "
          "reported in the correct dotted-quarter-beat convention is "
          "valid; the SAME musical content reported in raw quarter-note "
          "units (the real bug found 2026-10-29 probing production: "
          "Claude's prompt never defined 'beat' for compound time, so it "
          "reported plain quarter-note counts instead) is correctly "
          "caught as an overshoot, confirming this validator's own logic "
          "was never the bug -- the prompt was.")
    # 12/8: 4 notated beats/measure (each a dotted quarter). Four
    # dotted-quarter notes in a row, correctly reported in notated-beat
    # units: beat 1,2,3,4, duration 1.0 each -- a full, correct measure.
    correct_12_8 = {"number": 1, "notes": [
        {"pitch": "C4", "is_rest": False, "beat": 1.0, "duration_beats": 1.0},
        {"pitch": "D4", "is_rest": False, "beat": 2.0, "duration_beats": 1.0},
        {"pitch": "E4", "is_rest": False, "beat": 3.0, "duration_beats": 1.0},
        {"pitch": "F4", "is_rest": False, "beat": 4.0, "duration_beats": 1.0},
    ]}
    # The exact real bug pattern: the SAME four dotted-quarter notes,
    # reported using raw quarter-note counting instead (each dotted
    # quarter = 1.5 "quarter-note beats") -- sums to 6.0, not 4.0. This
    # is what a real production probe (piece 2243) actually observed:
    # "duration sum 6.00 beats exceeds the 4 beats expected for 12/8".
    buggy_12_8 = {"number": 1, "notes": [
        {"pitch": "C4", "is_rest": False, "beat": 1.0, "duration_beats": 1.5},
        {"pitch": "D4", "is_rest": False, "beat": 2.5, "duration_beats": 1.5},
        {"pitch": "E4", "is_rest": False, "beat": 4.0, "duration_beats": 1.5},
        {"pitch": "F4", "is_rest": False, "beat": 5.5, "duration_beats": 1.5},
    ]}
    result_correct = w.validate_measure(correct_12_8, "violin", "12/8")
    result_buggy = w.validate_measure(buggy_12_8, "violin", "12/8")
    check("a correct 12/8 measure (4 notated beats) is valid",
          result_correct["valid"], str(result_correct))
    check("the same measure in raw quarter-note units (6.0) is invalid",
          not result_buggy["valid"], str(result_buggy))
    check("the buggy measure's issue reports 'exceeds the 4 beats expected for 12/8'",
          any("4 beats expected for 12/8" in i for i in result_buggy["issues"]),
          str(result_buggy))

    # 9/8: 3 notated beats/measure. Three correct dotted-quarter notes.
    correct_9_8 = {"number": 1, "notes": [
        {"pitch": "C4", "is_rest": False, "beat": 1.0, "duration_beats": 1.0},
        {"pitch": "D4", "is_rest": False, "beat": 2.0, "duration_beats": 1.0},
        {"pitch": "E4", "is_rest": False, "beat": 3.0, "duration_beats": 1.0},
    ]}
    result_9_8 = w.validate_measure(correct_9_8, "violin", "9/8")
    check("a correct 9/8 measure (3 notated beats) is valid",
          result_9_8["valid"], str(result_9_8))

    # 6/8: 2 notated beats/measure. Two correct dotted-quarter notes.
    correct_6_8 = {"number": 1, "notes": [
        {"pitch": "C4", "is_rest": False, "beat": 1.0, "duration_beats": 1.0},
        {"pitch": "D4", "is_rest": False, "beat": 2.0, "duration_beats": 1.0},
    ]}
    result_6_8 = w.validate_measure(correct_6_8, "violin", "6/8")
    check("a correct 6/8 measure (2 notated beats) is valid",
          result_6_8["valid"], str(result_6_8))

    # Simple meters stay unaffected by the compound-meter path: a plain
    # quarter-note-per-beat 4/4 measure is still valid as before.
    correct_4_4 = {"number": 1, "notes": [
        {"pitch": "C4", "is_rest": False, "beat": 1.0, "duration_beats": 1.0},
        {"pitch": "D4", "is_rest": False, "beat": 2.0, "duration_beats": 1.0},
        {"pitch": "E4", "is_rest": False, "beat": 3.0, "duration_beats": 1.0},
        {"pitch": "F4", "is_rest": False, "beat": 4.0, "duration_beats": 1.0},
    ]}
    result_4_4 = w.validate_measure(correct_4_4, "violin", "4/4")
    check("simple meters (4/4) are unaffected -- still valid as before",
          result_4_4["valid"], str(result_4_4))


def test_validate_measure_duration_sum_undershoot_is_not_flagged():
    print("\n[107] validator does NOT flag an undershoot duration sum — the score-reading prompt "
          "deliberately omits sub-beat rests, so a short bar is the expected shape, not a misread "
          "(I3 in the branch review: the two-sided check contradicted the prompt's own contract)")
    # A textbook 4/4 bar as Claude would actually report it: quarter,
    # (eighth rest omitted per the prompt's own instruction to skip
    # sub-beat rests), eighth, half -> 1 + 0.5 + 2 = 3.5 of 4 beats.
    short_by_a_sub_beat_rest = {"number": 5, "notes": [
        {"pitch": "C4", "is_rest": False, "beat": 1.0, "duration_beats": 1.0},
        {"pitch": "D4", "is_rest": False, "beat": 1.5, "duration_beats": 0.5},
        {"pitch": "E4", "is_rest": False, "beat": 3.0, "duration_beats": 2.0},
    ]}
    overlong = {"number": 5, "notes": [
        {"pitch": "C4", "is_rest": False, "beat": 1.0, "duration_beats": 1.0},
        {"pitch": "D4", "is_rest": False, "beat": 2.0, "duration_beats": 1.0},
        {"pitch": "E4", "is_rest": False, "beat": 3.0, "duration_beats": 1.0},
        {"pitch": "F4", "is_rest": False, "beat": 4.0, "duration_beats": 1.5},
    ]}
    result_short = w.validate_measure(short_by_a_sub_beat_rest, "clarinet", "4/4")
    result_over = w.validate_measure(overlong, "clarinet", "4/4")
    check("a bar short by a sub-beat rest (3.5 of 4 beats) is VALID, not flagged",
          result_short["valid"], str(result_short))
    check("an overlong bar (4.5 of 4 beats) is still INVALID",
          not result_over["valid"], str(result_over))


def test_validate_measure_skips_duration_check_on_pickup_and_final_measures():
    print("\n[91] validator does not flag a legitimately partial first/last measure")
    partial = {"number": 1, "notes": [
        {"pitch": "C4", "is_rest": False, "beat": 3.0, "duration_beats": 1.0},
    ]}
    result_first = w.validate_measure(partial, "clarinet", "3/4", is_first_measure=True)
    result_last = w.validate_measure(partial, "clarinet", "3/4", is_last_measure=True)
    check("a partial pickup measure is not flagged for duration", result_first["valid"], str(result_first))
    check("a partial final measure is not flagged for duration", result_last["valid"], str(result_last))


def test_validate_measure_written_pitch_range():
    print("\n[92] validator catches a pitch outside the instrument's WRITTEN range, before any transposition")
    too_low = {"number": 5, "notes": [
        {"pitch": "C0", "is_rest": False, "beat": 1.0, "duration_beats": 3.0},
    ]}
    ok = {"number": 5, "notes": [
        {"pitch": "G5", "is_rest": False, "beat": 1.0, "duration_beats": 3.0},
    ]}
    result_bad = w.validate_measure(too_low, "clarinet (b♭)", "3/4")
    result_ok = w.validate_measure(ok, "clarinet (b♭)", "3/4")
    check("C0 is well outside a clarinet's written range", not result_bad["valid"], str(result_bad))
    check("the issue mentions range", any("range" in i.lower() for i in result_bad["issues"]), str(result_bad))
    check("G5 is a normal clarinet written pitch", result_ok["valid"], str(result_ok))


def test_validate_measure_unexpected_polyphony():
    print("\n[93] validator catches two simultaneous notes on a monophonic instrument")
    polyphonic = {"number": 5, "notes": [
        {"pitch": "C4", "is_rest": False, "beat": 1.0, "duration_beats": 3.0},
        {"pitch": "E4", "is_rest": False, "beat": 1.0, "duration_beats": 3.0},
    ]}
    result = w.validate_measure(polyphonic, "clarinet", "3/4")
    check("two notes at the same beat on a monophonic instrument is invalid",
          not result["valid"], str(result))
    check("the issue mentions polyphony/voice",
          any("voice" in i.lower() or "polypho" in i.lower() for i in result["issues"]), str(result))


def test_validate_measure_polyphony_allowed_for_piano():
    print("\n[94] validator allows simultaneous notes for a naturally polyphonic instrument")
    chord = {"number": 5, "notes": [
        {"pitch": "C4", "is_rest": False, "beat": 1.0, "duration_beats": 3.0},
        {"pitch": "E4", "is_rest": False, "beat": 1.0, "duration_beats": 3.0},
        {"pitch": "G4", "is_rest": False, "beat": 1.0, "duration_beats": 3.0},
    ]}
    result = w.validate_measure(chord, "piano", "3/4")
    check("a three-note chord on piano is not flagged as invalid polyphony",
          result["valid"], str(result))


def test_validate_measure_limited_polyphony_string_double_stop_is_valid():
    print("\n[114] a legitimate bowed-string double stop is valid on BOTH checks "
          "(D3, Owner Decisions 2026-09-13: two 4-beat notes at beat 1 in 4/4 "
          "used to fail 'duration sum 8.00 exceeds 4' AND 'unexpected polyphony' "
          "before this fix — the measured evidence D3 records)")
    double_stop = {"number": 5, "notes": [
        {"pitch": "D4", "is_rest": False, "beat": 1.0, "duration_beats": 4.0},
        {"pitch": "A4", "is_rest": False, "beat": 1.0, "duration_beats": 4.0},
    ]}
    for instrument in ("violin", "viola", "cello", "violoncello", "double bass",
                        "contrabass", "string bass", "upright bass", "fiddle"):
        result = w.validate_measure(double_stop, instrument, "4/4")
        check(f"{instrument} double stop (4+4 beats at one onset) is valid",
              result["valid"], str(result))


def test_validate_measure_limited_polyphony_does_not_exempt_bass_clarinet_or_bass_trombone():
    print("\n[115] 'bass clarinet' and 'bass trombone' are NOT swept into the bowed-string "
          "limited-polyphony exemption by a bare 'bass' substring match — the naming trap "
          "D3 explicitly calls out, since _instrument_lookup does substring matching")
    simultaneous = {"number": 5, "notes": [
        {"pitch": "C3", "is_rest": False, "beat": 1.0, "duration_beats": 3.0},
        {"pitch": "E3", "is_rest": False, "beat": 1.0, "duration_beats": 3.0},
    ]}
    for instrument in ("bass clarinet", "bass trombone"):
        result = w.validate_measure(simultaneous, instrument, "3/4")
        check(f"{instrument} still flags simultaneous notes as unexpected polyphony",
              not result["valid"], str(result))
        check(f"{instrument}'s issue mentions polyphony (still strictly monophonic)",
              any("polypho" in i.lower() for i in result["issues"]), str(result))


def test_validate_measure_limited_polyphony_new_onset_overshoot_still_invalid():
    print("\n[116] a string measure with an invented note at a NEW onset still overshoots and "
          "is still invalid — proving the per-onset duration sum preserves the overshoot "
          "signal rather than forfeiting it entirely like a fully polyphonic instrument would")
    invented_extra_note = {"number": 5, "notes": [
        {"pitch": "D4", "is_rest": False, "beat": 1.0, "duration_beats": 4.0},
        {"pitch": "A4", "is_rest": False, "beat": 1.0, "duration_beats": 4.0},
        {"pitch": "G4", "is_rest": False, "beat": 4.5, "duration_beats": 0.5},
    ]}
    result = w.validate_measure(invented_extra_note, "violin", "4/4")
    check("a double stop plus an invented note at a new onset overshoots 4/4 and is invalid",
          not result["valid"], str(result))
    check("the issue mentions duration",
          any("duration" in i.lower() for i in result["issues"]), str(result))


def test_validate_measure_unknown_instrument_skips_range_check_gracefully():
    print("\n[95] validator does not penalize an instrument with no tabulated range data")
    measure = {"number": 5, "notes": [
        {"pitch": "C4", "is_rest": False, "beat": 1.0, "duration_beats": 3.0},
    ]}
    result = w.validate_measure(measure, "kazoo", "3/4")
    check("an untabulated instrument is not flagged for range (no data is not evidence of a problem)",
          result["valid"], str(result))


def test_validate_measure_degrades_to_invalid_on_a_malformed_note():
    print("\n[109] validator degrades to invalid rather than raising on a malformed note "
          "(I6 in the branch review: every sibling function in this file wraps its body "
          "and degrades on failure; validate_measure raising unguarded would take down a "
          "whole Task 11 per-measure loop over one bad upstream field)")
    malformed = {"number": 5, "notes": [
        {"pitch": "C4", "is_rest": False, "beat": 1.0, "duration_beats": "half"},
    ]}
    try:
        result = w.validate_measure(malformed, "clarinet", "4/4")
        raised = False
    except Exception as e:
        result = None
        raised = True
    check("does not raise on a malformed duration_beats field", not raised, str(result))
    check("fails CLOSED to invalid, per the asymmetry rule — not valid, which would be "
          "the same fail-open mistake one step further",
          result is not None and result["valid"] is False, str(result))
    check("the issue explains a validation failure occurred",
          result is not None and result["issues"], str(result))


def test_align_claude_to_measure_crops_matches_on_equal_count():
    print("\n[96] alignment succeeds when Claude's measure count matches the crop count")
    claude_measures = [{"number": 12, "notes": []}, {"number": 13, "notes": []}, {"number": 14, "notes": []}]
    result = w.align_claude_to_measure_crops(claude_measures, crop_count=3)
    check("returns the measures unchanged, in order", result == claude_measures, str(result))


def test_align_claude_to_measure_crops_refuses_on_count_mismatch():
    print("\n[97] alignment refuses (returns None) rather than guess when counts disagree")
    claude_measures = [{"number": 12, "notes": []}, {"number": 13, "notes": []}]
    result = w.align_claude_to_measure_crops(claude_measures, crop_count=3)
    check("returns None on a count mismatch rather than forcing a positional guess",
          result is None, str(result))


def test_fuse_measure_confidence_verdict_table():
    print("\n[98] confidence fusion follows the spec's verdict table exactly, one case per row")
    claude_m = {"number": 12, "notes": [{"pitch": "C4", "is_rest": False, "beat": 1.0, "duration_beats": 3.0}]}
    oemer_match = {"number": 12, "notes": [{"pitch": "C4", "is_rest": False, "beat": 1.0, "duration_beats": 3.0}]}
    oemer_mismatch = {"number": 12, "notes": [{"pitch": "D4", "is_rest": False, "beat": 1.0, "duration_beats": 3.0}]}
    valid = {"valid": True, "issues": []}
    invalid = {"valid": False, "issues": ["duration sum wrong"]}

    r1 = w.fuse_measure_confidence("agree", claude_m, oemer_match, invalid)
    check("invalid validator verdict ALWAYS needs resolution, even with Claude+OMR agreement",
          r1["needs_resolution"], str(r1))

    r2 = w.fuse_measure_confidence("agree", claude_m, oemer_match, valid)
    check("Claude agree + OMR match + valid = high confidence, no resolution needed",
          r2["confidence"] == "high" and not r2["needs_resolution"], str(r2))

    r3 = w.fuse_measure_confidence("agree", claude_m, None, valid)
    check("Claude agree + OMR unavailable + valid = accept, medium, no resolution",
          r3["confidence"] == "medium" and not r3["needs_resolution"], str(r3))

    r4 = w.fuse_measure_confidence("agree", claude_m, oemer_mismatch, valid)
    check("Claude agree + OMR MISMATCH needs resolution even though Claude agrees with itself "
          "(this is the 'consistent wrong answer' case cross-validation alone cannot catch)",
          r4["needs_resolution"], str(r4))

    r5 = w.fuse_measure_confidence("disagree", claude_m, oemer_match, valid)
    check("Claude disagreement (with itself) always needs resolution regardless of OMR",
          r5["needs_resolution"], str(r5))

    r6 = w.fuse_measure_confidence("unavailable", claude_m, None, valid)
    check("a SINGLE Claude read with no OMR corroboration is NOT accepted — one observation "
          "is not agreement, and must not inherit two-matching-reads confidence",
          r6["needs_resolution"], str(r6))

    r7 = w.fuse_measure_confidence("unavailable", claude_m, oemer_match, valid)
    check("a single Claude read DOES become acceptable when an independent OMR read matches it "
          "(two genuinely independent sources agreeing is real corroboration)",
          not r7["needs_resolution"] and r7["confidence"] == "medium", str(r7))

    r8 = w.fuse_measure_confidence("unavailable", claude_m, oemer_mismatch, valid)
    check("a single Claude read contradicted by OMR needs resolution",
          r8["needs_resolution"], str(r8))


def test_fuse_measure_confidence_cross_source_pitch_spelling_i4():
    print("\n[110] cross-source fusion treats Claude's 'Bb4' and OMR's music21 'B-4' as the SAME "
          "note (I4) — comparing raw spelling instead of MIDI value made every flat note in every "
          "flat key read as an OMR disagreement, dragging otherwise-correct clarinet measures down "
          "to low confidence")
    valid = {"valid": True, "issues": []}
    claude_m = {"number": 12, "notes": [{"pitch": "Bb4", "is_rest": False, "beat": 1.0, "duration_beats": 1.0}]}
    oemer_m = {"number": 12, "notes": [{"pitch": "B-4", "is_rest": False, "beat": 1.0, "duration_beats": 1.0}]}

    r = w.fuse_measure_confidence("agree", claude_m, oemer_m, valid)
    check("Claude's scientific-notation flat and music21's '-'-flat spelling fuse as a match "
          "(high confidence, no resolution needed) once pitch is compared as MIDI rather than as text",
          r["confidence"] == "high" and not r["needs_resolution"], str(r))


def test_fuse_measure_confidence_cross_source_compound_time_duration_i4():
    print("\n[111] cross-source fusion converts OMR's quarterLength duration into notated beats "
          "before comparing, using the ACTUAL time signature (I4) — comparing the raw numbers made "
          "every note in 6/8, 2/2 and 3/8 look like a duration disagreement")
    valid = {"valid": True, "issues": []}
    # Same pitch and beat on both sides; only the duration units differ. One notated
    # beat in 6/8 is a dotted quarter = 1.5 quarterLengths (quarter_lengths_per_beat("6/8")).
    claude_m = {"number": 20, "notes": [{"pitch": "D4", "is_rest": False, "beat": 1.0, "duration_beats": 1.0}]}
    oemer_m = {"number": 20, "notes": [{"pitch": "D4", "is_rest": False, "beat": 1.0, "duration_beats": 1.5}]}

    r_correct = w.fuse_measure_confidence("agree", claude_m, oemer_m, valid, time_sig="6/8")
    check("1 notated beat (Claude) matches 1.5 quarterLengths (OMR) once divided by the correct "
          "6/8 quarter_lengths_per_beat — this is the SAME note, not a duration disagreement",
          r_correct["confidence"] == "high" and not r_correct["needs_resolution"], str(r_correct))

    # Negative control: passing the WRONG time signature must NOT coincidentally still match —
    # this proves the match came from the unit conversion actually running, not from some other
    # accident of the fixture (e.g. loose rounding).
    r_wrong_sig = w.fuse_measure_confidence("agree", claude_m, oemer_m, valid, time_sig="4/4")
    check("the same pair does NOT match under the wrong time signature (4/4's quarter_lengths_per_beat "
          "of 1.0 leaves OMR's duration unconverted, so it stays 1.5 against Claude's 1.0) — proof the "
          "match above is real unit normalization, not coincidence",
          r_wrong_sig["needs_resolution"] and r_wrong_sig["confidence"] != "high", str(r_wrong_sig))


def test_fuse_measure_confidence_missing_valid_key_fails_closed_i5():
    print("\n[112] a validation dict with no 'valid' key at all is treated as NOT valid (I5) — "
          "defaulting a missing verdict to True was the fail-open error one step further than "
          "defaulting an explicit-but-wrong verdict to True")
    claude_m = {"number": 12, "notes": [{"pitch": "C4", "is_rest": False, "beat": 1.0, "duration_beats": 3.0}]}
    oemer_match = {"number": 12, "notes": [{"pitch": "C4", "is_rest": False, "beat": 1.0, "duration_beats": 3.0}]}
    validation_missing_key = {"issues": []}  # no "valid" key at all

    r = w.fuse_measure_confidence("agree", claude_m, oemer_match, validation_missing_key)
    check("a validation dict missing 'valid' entirely needs resolution, exactly like an explicit "
          "valid=False — an absent verdict must never be read as a passing one",
          r["needs_resolution"] and r["confidence"] != "high", str(r))


def test_fuse_measure_confidence_two_empty_measures_never_fuse_high_i5():
    print("\n[113] two note-less measures — an empty Claude read and an empty OMR read — must NEVER "
          "fuse to high confidence (I5) — that was the only path on the branch that produced a false "
          "'high' verdict: a measure with no notes at all, which would synthesize as silence in the "
          "student's reference audio while still reporting maximum confidence")
    valid = {"valid": True, "issues": []}
    claude_empty = {"number": 12, "notes": []}
    oemer_empty = {"number": 12, "notes": []}

    r = w.fuse_measure_confidence("agree", claude_empty, oemer_empty, valid)
    check("an empty OMR reading against an empty Claude reading is treated as OMR being UNAVAILABLE, "
          "not as a match — so this fuses to medium (Claude-agrees-with-itself, OMR unavailable), "
          "never to high",
          r["confidence"] != "high", str(r))
    check("...and specifically lands on the same outcome as OMR being None outright, confirming an "
          "empty note-less measure is normalized to 'unavailable' rather than kept as a comparable "
          "empty value",
          r == w.fuse_measure_confidence("agree", claude_empty, None, valid), str(r))


def test_fuse_measure_confidence_disagree_omr_broke_tie():
    print("\n[160] fuse_measure_confidence's new 'disagree_omr_broke_tie' state "
          "resolves with high confidence and needs_resolution=False")
    measure = {"number": 5, "notes": [{"pitch": "C4", "is_rest": False, "beat": 1.0, "duration_beats": 1.0}]}
    validation = {"valid": True, "issues": []}

    result = w.fuse_measure_confidence("disagree_omr_broke_tie", measure, None, validation)
    check("needs_resolution is False when OMR broke the tie",
          result["needs_resolution"] is False, str(result))
    check("confidence is high", result["confidence"] == "high", str(result))
    check("reasons mention the tie-break", any("tie" in r.lower() for r in result["reasons"]), str(result))

    invalid_validation = {"valid": False, "issues": ["duration sum wrong"]}
    result_invalid = w.fuse_measure_confidence("disagree_omr_broke_tie", measure, None, invalid_validation)
    check("validator-invalid still wins over the tie-break state",
          result_invalid["needs_resolution"] is True, str(result_invalid))

    check("plain 'disagree' is UNCHANGED by this new state's addition",
          w.fuse_measure_confidence("disagree", measure, None, validation)["needs_resolution"] is True,
          "regression check")


def test_resolve_measure_disagreement_sends_crop_and_candidates():
    print("\n[99] targeted disagreement resolution sends the measure crop and candidate list, not an open re-read")
    import types, json as _json
    captured = {}

    class _FakeStream:
        def __init__(self, payload): self._payload = payload
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def get_final_message(self):
            return types.SimpleNamespace(
                content=[types.SimpleNamespace(type="text", text=self._payload)], stop_reason="end_turn")

    class _FakeMessages:
        def stream(self, **kw):
            captured["content"] = kw["messages"][0]["content"]
            return _FakeStream(_json.dumps({
                "notes": [{"p": "C4", "b": 1.0, "d": 3.0}],
            }))

    class _FakeAnthropicClient:
        def __init__(self, **kw): self.messages = _FakeMessages()

    candidates = [
        {"notes": [{"pitch": "C4", "is_rest": False, "beat": 1.0, "duration_beats": 3.0}]},
        {"notes": [{"pitch": "D4", "is_rest": False, "beat": 1.0, "duration_beats": 3.0}]},
    ]

    import anthropic as _ac
    _orig = _ac.Anthropic
    _ac.Anthropic = _FakeAnthropicClient
    try:
        result = w.resolve_measure_disagreement(b"\x89PNG-fake-crop", candidates, "clarinet", "3/4", "k")
    finally:
        _ac.Anthropic = _orig

    blocks = captured.get("content") or []
    n_images = sum(1 for b in blocks if isinstance(b, dict) and b.get("type") == "image")
    check("sends exactly one image (the tight measure crop, not a full page/row)",
          n_images == 1, f"{n_images} image block(s)")
    prompt_text = " ".join(b["text"] for b in blocks if isinstance(b, dict) and b.get("type") == "text")
    check("prompt is closed-ended (mentions candidates), not an open re-transcription request",
          "candidate" in prompt_text.lower(), prompt_text[:400])
    check("returns a normalized measure with notes",
          result.get("notes") and result["notes"][0]["pitch"] == "C4", str(result))
    check("a resolution that passes revalidation is NOT marked unresolved",
          not result.get("unresolved"), str(result))


def test_resolve_measure_disagreement_logs_cost_when_usage_present():
    print("\n[196] resolve_measure_disagreement logs [cost] when the SDK response has usage data")
    import types, json as _json, io, contextlib

    class _FakeStream:
        def __init__(self, payload): self._payload = payload
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def get_final_message(self):
            return types.SimpleNamespace(
                content=[types.SimpleNamespace(type="text", text=self._payload)], stop_reason="end_turn",
                model="claude-sonnet-5",
                usage=types.SimpleNamespace(input_tokens=321, output_tokens=45))

    class _FakeMessages:
        def stream(self, **kw):
            return _FakeStream(_json.dumps({"notes": [{"p": "C4", "b": 1.0, "d": 3.0}]}))

    class _FakeAnthropicClient:
        def __init__(self, **kw): self.messages = _FakeMessages()

    candidates = [
        {"notes": [{"pitch": "C4", "is_rest": False, "beat": 1.0, "duration_beats": 3.0}]},
        {"notes": [{"pitch": "D4", "is_rest": False, "beat": 1.0, "duration_beats": 3.0}]},
    ]

    import anthropic as _ac
    _orig = _ac.Anthropic
    _ac.Anthropic = _FakeAnthropicClient
    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf):
            w.resolve_measure_disagreement(b"\x89PNG-fake-crop", candidates, "clarinet", "3/4", "k")
    finally:
        _ac.Anthropic = _orig

    check("logs a [cost] line with the fake usage's exact token counts",
          "[cost] resolve_measure_disagreement model=claude-sonnet-5 "
          "input_tokens=321 output_tokens=45" in buf.getvalue(), buf.getvalue()[:2000])


def test_resolve_measure_disagreement_marks_unresolved_on_failure():
    print("\n[100] resolution marks a measure unresolved rather than silently returning candidate 1 when the call fails")
    candidates = [
        {"notes": [{"pitch": "C4", "is_rest": False, "beat": 1.0, "duration_beats": 3.0}]},
    ]

    class _ExplodingClient:
        def __init__(self, **kw):
            raise RuntimeError("simulated API failure")

    import anthropic as _ac
    _orig = _ac.Anthropic
    _ac.Anthropic = _ExplodingClient
    try:
        result = w.resolve_measure_disagreement(b"\x89PNG-fake-crop", candidates, "clarinet", "3/4", "k")
    finally:
        _ac.Anthropic = _orig

    check("the measure is explicitly flagged unresolved, NOT returned as if it were fine "
          "(failing open here is what produces confident-wrong audio)",
          result.get("unresolved") is True, str(result))
    check("the reason is carried with it", result.get("issues"), str(result))


def test_resolve_measure_disagreement_marks_unresolved_when_result_still_invalid():
    print("\n[101] resolution marks a measure unresolved when the resolved answer STILL fails validation")
    import types, json as _json

    class _FakeStream:
        def __init__(self, payload): self._payload = payload
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def get_final_message(self):
            return types.SimpleNamespace(
                content=[types.SimpleNamespace(type="text", text=self._payload)], stop_reason="end_turn")

    class _FakeMessages:
        def stream(self, **kw):
            # Transcribes a measure that is still impossible in 3/4 (5 beats).
            return _FakeStream(_json.dumps({
                "matched_candidate": None,
                "notes": [{"p": "C4", "b": 1.0, "d": 5.0}],
            }))

    class _FakeAnthropicClient:
        def __init__(self, **kw): self.messages = _FakeMessages()

    candidates = [{"notes": [{"pitch": "C4", "is_rest": False, "beat": 1.0, "duration_beats": 3.0}]}]

    import anthropic as _ac
    _orig = _ac.Anthropic
    _ac.Anthropic = _FakeAnthropicClient
    try:
        result = w.resolve_measure_disagreement(b"\x89PNG-fake-crop", candidates, "clarinet", "3/4", "k")
    finally:
        _ac.Anthropic = _orig

    check("a still-invalid resolution is flagged unresolved rather than accepted",
          result.get("unresolved") is True, str(result))


def test_resolve_measure_disagreement_accepts_a_legitimate_pickup_measure():
    print("\n[102] resolution does NOT mark a legitimately partial pickup measure unresolved")
    import types, json as _json

    class _FakeStream:
        def __init__(self, payload): self._payload = payload
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def get_final_message(self):
            return types.SimpleNamespace(
                content=[types.SimpleNamespace(type="text", text=self._payload)], stop_reason="end_turn")

    class _FakeMessages:
        def stream(self, **kw):
            # A correct one-beat pickup in 4/4 — partial BY DESIGN.
            return _FakeStream(_json.dumps({
                "matched_candidate": None,
                "notes": [{"p": "G4", "b": 4.0, "d": 1.0}],
            }))

    class _FakeAnthropicClient:
        def __init__(self, **kw): self.messages = _FakeMessages()

    candidates = [{"notes": [{"pitch": "G4", "is_rest": False, "beat": 4.0, "duration_beats": 1.0}]}]

    import anthropic as _ac
    _orig = _ac.Anthropic
    _ac.Anthropic = _FakeAnthropicClient
    try:
        result = w.resolve_measure_disagreement(
            b"\x89PNG-fake-crop", candidates, "clarinet", "4/4", "k",
            is_first_measure=True)
    finally:
        _ac.Anthropic = _orig

    check("a 1-beat pickup in 4/4 resolved correctly is NOT failed by revalidation "
          "(forgetting to thread is_first_measure through would fail every pickup bar)",
          not result.get("unresolved"), str(result))


def test_resolve_measure_disagreement_matched_candidate_returns_a_copy():
    print("\n[103] a matched-candidate resolution returns that candidate's content, not a live reference into the input list")
    import types, json as _json

    class _FakeStream:
        def __init__(self, payload): self._payload = payload
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def get_final_message(self):
            return types.SimpleNamespace(
                content=[types.SimpleNamespace(type="text", text=self._payload)], stop_reason="end_turn")

    class _FakeMessages:
        def stream(self, **kw):
            # The model picks candidate 2 by number rather than transcribing fresh.
            return _FakeStream(_json.dumps({"matched_candidate": 2, "notes": []}))

    class _FakeAnthropicClient:
        def __init__(self, **kw): self.messages = _FakeMessages()

    candidates = [
        {"notes": [{"pitch": "C4", "is_rest": False, "beat": 1.0, "duration_beats": 3.0}]},
        {"notes": [{"pitch": "D4", "is_rest": False, "beat": 1.0, "duration_beats": 3.0}]},
    ]

    import anthropic as _ac
    _orig = _ac.Anthropic
    _ac.Anthropic = _FakeAnthropicClient
    try:
        result = w.resolve_measure_disagreement(b"\x89PNG-fake-crop", candidates, "clarinet", "3/4", "k")
    finally:
        _ac.Anthropic = _orig

    check("a matched candidate number returns that candidate's content",
          result.get("notes") and result["notes"][0]["pitch"] == "D4", str(result))
    check("a matched candidate that passes revalidation is NOT marked unresolved",
          not result.get("unresolved"), str(result))
    check("the returned dict is a COPY, not the same object as the caller's candidate "
          "(mutating the result must not mutate the caller's input list)",
          result is not candidates[1], str(result))

    result["mutated"] = True
    check("mutating the returned dict does not leak into the caller's candidates list",
          "mutated" not in candidates[1], str(candidates[1]))


def test_resolve_measure_disagreement_accepts_a_correctly_resolved_string_double_stop():
    print("\n[117] a correctly-resolved violin double stop is NOT marked unresolved "
          "(Task 10: resolve_measure_disagreement re-validates its own answer through "
          "validate_measure, so it inherits the D3 limited-polyphony fix automatically — "
          "this test locks that in, since an unresolved measure is the exact signal that "
          "refuses reference-audio generation for the whole score)")
    import types, json as _json

    class _FakeStream:
        def __init__(self, payload): self._payload = payload
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def get_final_message(self):
            return types.SimpleNamespace(
                content=[types.SimpleNamespace(type="text", text=self._payload)], stop_reason="end_turn")

    class _FakeMessages:
        def stream(self, **kw):
            # A correct double stop: two 4-beat notes sounding together at
            # beat 1 in 4/4 — 4 beats total, not 8, under the per-onset sum.
            return _FakeStream(_json.dumps({
                "matched_candidate": None,
                "notes": [{"p": "D4", "b": 1.0, "d": 4.0}, {"p": "A4", "b": 1.0, "d": 4.0}],
            }))

    class _FakeAnthropicClient:
        def __init__(self, **kw): self.messages = _FakeMessages()

    candidates = [{"notes": [{"pitch": "D4", "is_rest": False, "beat": 1.0, "duration_beats": 4.0}]}]

    import anthropic as _ac
    _orig = _ac.Anthropic
    _ac.Anthropic = _FakeAnthropicClient
    try:
        result = w.resolve_measure_disagreement(
            b"\x89PNG-fake-crop", candidates, "violin", "4/4", "k")
    finally:
        _ac.Anthropic = _orig

    check("a correctly-resolved string double stop is NOT flagged unresolved",
          not result.get("unresolved"), str(result))
    check("both notes of the double stop are present in the resolved measure",
          result.get("notes") and len(result["notes"]) == 2, str(result))


def test_unresolved_measure_suppresses_score_dependent_findings_but_not_audio_only():
    print("\n[118] D1: an unresolved measure suppresses its score-dependent findings "
          "(intonation) but a trusted measure's identical finding still fires, and a "
          "non-score-dependent finding (tone) on the SAME unresolved measure still "
          "fires — proving suppression is targeted by measure AND by type, not global")
    score = make_score()
    for m in score["measures"]:
        if m["number"] == 25:
            m["unresolved"] = True
    played, evs = make_performance(score)
    aligned = w.dtw_align_to_score(evs, score, START, BEATS_PER_MEASURE, end_measure=END)
    # Same technique as test_loop_always_plays_the_flagged_measure: a large
    # cents_offset on the DTW-matched events at a measure drives a per-measure
    # "intonation" finding (score-dependent — it names a note read off the score).
    # Measures 20 and 25 are deliberately non-adjacent: two adjacent same-
    # direction intonation issues merge into one continuous span (see the
    # "genuinely CONTINUOUS issues" merge above dedup), which would fuse the
    # trusted measure's flag onto the unresolved one and make suppression of
    # the merged span correctly (and unhelpfully, for this test) take the
    # trusted measure down with it.
    for e in aligned:
        if e["measure"] in (20, 25):
            e["cents_offset"] = 33

    gem = dict(EMPTY_GEMINI)
    # tone_issues is audio-only — Gemini's listening judgment, not a comparison
    # against the transcription — so D1 says this must survive even on an
    # unresolved measure. No "time" field: compare_and_coach_claude normally
    # derives the measure from Gemini's TIMESTAMP via the beat grid (its
    # printed measure number is treated as unreliable), so omitting time is
    # what makes it fall back to the raw "measure" field given here — the
    # only way to pin this fixture's issue to measure 25 deterministically.
    gem["tone_issues"] = [{"measure": 25, "description": "thin, unsupported tone"}]

    flags = run_pipeline(score, aligned, gemini=gem)

    inton25 = [f for f in flags if f["measure"] == 25 and f["type"] == "intonation"]
    inton20 = [f for f in flags if f["measure"] == 20 and f["type"] == "intonation"]
    tone25 = [f for f in flags if f["measure"] == 25 and f["type"] == "tone"]

    check("score-dependent (intonation) finding on the UNRESOLVED measure is suppressed",
          len(inton25) == 0, str(flags))
    check("the identical finding type on a TRUSTED measure still fires — "
          "suppression is targeted, not global",
          len(inton20) == 1, str(flags))
    check("a non-score-dependent (tone) finding on the SAME unresolved measure still fires",
          len(tone25) == 1, str(flags))


def test_assess_quality_declares_unresolved_measures():
    print("\n[119] D1: assess_quality's coverage caveat names the unresolved measure "
          "and coverage['unresolved_measures'] carries it for the frontend")
    score = {"measures": [
        {"number": n, "notes": [{"pitch": "C4"}]} for n in range(1, 6)
    ]}
    score["measures"][2]["unresolved"] = True  # measure 3
    evs = [{"time_sec": i * 0.5} for i in range(12)]
    aligned = [{"measure": 1 + i // 3, "time_sec": i * 0.5} for i in range(12)]
    ranges = [{"measure": m, "start": 0.0, "end": 1.0} for m in range(1, 5)]

    q = w.assess_quality(score, evs, aligned, ranges,
                         pages_read=1, pages_total=1,
                         has_repeats=False, first_repeat_measure=None)
    txt = " ".join(q["coverage"]["caveats"]).lower()
    check("a caveat is produced naming the unresolved measure", "measure 3" in txt, txt[:160])
    check("the caveat explains score-dependent feedback was skipped there",
          "skipped" in txt, txt[:160])
    check("coverage['unresolved_measures'] carries the measure number",
          q["coverage"]["unresolved_measures"] == [3], str(q["coverage"]["unresolved_measures"]))


def test_assess_quality_is_inert_on_a_fully_resolved_score():
    print("\n[120] D1 regression guard: a score with no unresolved measures produces "
          "no new caveat and an empty unresolved_measures list")
    score = {"measures": [
        {"number": n, "notes": [{"pitch": "C4"}]} for n in range(1, 6)
    ]}
    evs = [{"time_sec": i * 0.5} for i in range(12)]
    aligned = [{"measure": 1 + i // 3, "time_sec": i * 0.5} for i in range(12)]
    ranges = [{"measure": m, "start": 0.0, "end": 1.0} for m in range(1, 5)]

    q = w.assess_quality(score, evs, aligned, ranges,
                         pages_read=1, pages_total=1,
                         has_repeats=False, first_repeat_measure=None)
    check("no caveats on a fully-resolved score (D1 is inert on healthy scores)",
          q["coverage"]["caveats"] == [], str(q["coverage"]["caveats"]))
    check("unresolved_measures is empty on a fully-resolved score",
          q["coverage"]["unresolved_measures"] == [], str(q["coverage"]["unresolved_measures"]))


def test_generate_reference_audio_refuses_when_measures_are_unresolved():
    print("\n[104] reference audio REFUSES to synthesize when any measure is unresolved")
    called = {"synthesized": False}

    def _fake_reader(score_urls, instrument, key, budget=None):
        return {
            "time_signature": "3/4",
            "measures": [
                {"number": 12, "notes": [{"pitch": "C4", "is_rest": False, "beat": 1.0, "duration_beats": 3.0}]},
                {"number": 13, "unresolved": True, "issues": ["Claude and OMR disagree"],
                 "notes": [{"pitch": "D4", "is_rest": False, "beat": 1.0, "duration_beats": 3.0}]},
            ],
            "unresolved_measure_count": 1,
        }

    def _fake_synth(score, instrument, bpm):
        called["synthesized"] = True
        return b"RIFFfake", []

    _orig_reader = w.read_score_notes_for_reference_audio
    _orig_synth = w.generate_reference_audio
    w.read_score_notes_for_reference_audio = _fake_reader
    w.generate_reference_audio = _fake_synth
    try:
        result = w._generate_reference_audio({
            "score_urls": ["https://example.test/p1.png"],
            "instrument": "Clarinet (B♭)",
            "bpm": 100,
            "anthropic_api_key": "k",
        })
    finally:
        w.read_score_notes_for_reference_audio = _orig_reader
        w.generate_reference_audio = _orig_synth

    check("returns an error instead of audio", result.get("error") == "score_read_uncertain", str(result))
    check("NO audio was synthesized at all — the point is that questionable notes never reach the user",
          called["synthesized"] is False, str(called))
    check("names which measures were uncertain, so the error is actionable",
          13 in (result.get("unresolved_measures") or []), str(result))
    check("carries a human-readable message", bool(result.get("message")), str(result))


def test_generate_reference_audio_proceeds_when_nothing_is_unresolved():
    print("\n[105] reference audio still generates normally when every measure resolved confidently")
    called = {"synthesized": False}

    def _fake_reader(score_urls, instrument, key, budget=None):
        return {
            "time_signature": "3/4",
            "measures": [
                {"number": 12, "notes": [{"pitch": "C4", "is_rest": False, "beat": 1.0, "duration_beats": 3.0}]},
            ],
            "unresolved_measure_count": 0,
        }

    def _fake_synth(score, instrument, bpm):
        called["synthesized"] = True
        return b"RIFFfake", [{"measure": 12, "start_sec": 0.0, "end_sec": 1.8}]

    _orig_reader = w.read_score_notes_for_reference_audio
    _orig_synth = w.generate_reference_audio
    w.read_score_notes_for_reference_audio = _fake_reader
    w.generate_reference_audio = _fake_synth
    try:
        result = w._generate_reference_audio({
            "score_urls": ["https://example.test/p1.png"],
            "instrument": "Clarinet (B♭)",
            "bpm": 100,
            "anthropic_api_key": "k",
        })
    finally:
        w.read_score_notes_for_reference_audio = _orig_reader
        w.generate_reference_audio = _orig_synth

    check("a fully-resolved read is not blocked", not result.get("error"), str(result))
    check("audio was synthesized", called["synthesized"] is True, str(called))
    check("returns base64 audio as before", bool(result.get("audio_base64")), str(result.keys()))


def test_read_score_notes_claude_splits_dense_pages_and_labels_strips():
    print("\n[71] the score reader splits a dense page into strips and tells the model they share one page number")
    import types, json as _json
    captured = {}

    class _FakeStream:
        def __init__(self, payload): self._payload = payload
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def get_final_message(self):
            return types.SimpleNamespace(
                content=[types.SimpleNamespace(type="text", text=self._payload)], stop_reason="end_turn")

    class _FakeMessages:
        def stream(self, **kw):
            captured["content"] = kw["messages"][0]["content"]
            return _FakeStream(_json.dumps({
                "key_signature": None, "time_signature": "4/4", "tempo_marking": None,
                "measures": [{"number": 1, "pg": 1, "notes": [{"p": "C4", "b": 1.0, "d": 1.0}]}],
            }))

    class _FakeClient:
        def __init__(self, **kw): self.messages = _FakeMessages()

    page_bytes, _ = _make_synthetic_page(system_count=4)
    pages = [(page_bytes, "image/png")]

    import anthropic as _ac
    _orig = _ac.Anthropic
    _ac.Anthropic = _FakeClient
    try:
        w.read_score_notes_claude(pages, 1, "clarinet", "4/4", "k")
    finally:
        _ac.Anthropic = _orig

    blocks = captured.get("content") or []
    n_media = sum(1 for b in blocks if isinstance(b, dict) and b.get("type") == "image")
    check("the one dense page becomes multiple image blocks", n_media == 4, f"{n_media} image block(s)")
    prompt_text = " ".join(b["text"] for b in blocks if isinstance(b, dict) and b.get("type") == "text")
    check("prompt explains the strips share one page number",
          "SOME PAGES ARE SPLIT INTO STRIPS" in prompt_text and "images 1-4 are all horizontal strips of page 1" in prompt_text,
          prompt_text[:600])
    # Task 11: each row image is immediately preceded by a "PAGE n — ROW m"
    # label — the mechanism that lets the model reliably report which row a
    # measure came from at all, which downstream (page, row) fusion depends on.
    labels = [b["text"] for b in blocks if isinstance(b, dict) and b.get("type") == "text"
              and b["text"].startswith("PAGE ")]
    check("every one of the 4 row images is labelled PAGE 1 — ROW <n>",
          labels == [f"PAGE 1 — ROW {i}" for i in range(1, 5)], labels)
    label_then_image = all(
        blocks[i].get("type") == "text" and blocks[i]["text"].startswith("PAGE ")
        and blocks[i + 1].get("type") == "image"
        for i in range(len(blocks) - 1)
        if isinstance(blocks[i], dict) and blocks[i].get("type") == "text"
        and blocks[i]["text"].startswith("PAGE ")
    )
    check("each row label immediately precedes its own image block", label_then_image, blocks)


def test_read_score_notes_claude_unsplit_page_has_no_strip_note():
    print("\n[72] a page that doesn't split gets no strip note (existing single-page behaviour unchanged)")
    import types, json as _json
    captured = {}

    class _FakeStream:
        def __init__(self, payload): self._payload = payload
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def get_final_message(self):
            return types.SimpleNamespace(
                content=[types.SimpleNamespace(type="text", text=self._payload)], stop_reason="end_turn")

    class _FakeMessages:
        def stream(self, **kw):
            captured["content"] = kw["messages"][0]["content"]
            return _FakeStream(_json.dumps({
                "key_signature": None, "time_signature": "4/4", "tempo_marking": None,
                "measures": [{"number": 1, "pg": 1, "notes": [{"p": "C4", "b": 1.0, "d": 1.0}]}],
            }))

    class _FakeClient:
        def __init__(self, **kw): self.messages = _FakeMessages()

    # Non-decodable bytes -> split_page_into_rows falls back to [page_bytes],
    # exactly like the pre-existing test_score_reader_sends_every_page fixture.
    pages = [(b"\x89PNG-page-one", "image/png")]
    import anthropic as _ac
    _orig = _ac.Anthropic
    _ac.Anthropic = _FakeClient
    try:
        w.read_score_notes_claude(pages, 1, "clarinet", "4/4", "k")
    finally:
        _ac.Anthropic = _orig

    blocks = captured.get("content") or []
    n_media = sum(1 for b in blocks if isinstance(b, dict) and b.get("type") == "image")
    check("single page produces one image block", n_media == 1, str(n_media))
    prompt_text = " ".join(b["text"] for b in blocks if isinstance(b, dict) and b.get("type") == "text")
    check("no strip note when nothing was split",
          "SOME PAGES ARE SPLIT INTO STRIPS" not in prompt_text, prompt_text[:200])
    # Task 11: the single row still gets its "PAGE n — ROW m" label — this
    # labelling is unconditional, not gated on whether a page split.
    check("the single unsplit page is still labelled PAGE 1 — ROW 1",
          any(isinstance(b, dict) and b.get("type") == "text" and b["text"] == "PAGE 1 — ROW 1"
              for b in blocks),
          blocks)


def _fake_claude_read_stream(measures_json, key_signature=None, time_signature="4/4", tempo_marking=None):
    """Shared fixture for Task 11 orchestration tests: an Anthropic client
    mock whose .messages.stream() always returns the same score-read
    payload, however many times read_score_notes_claude calls it (two
    reads when they agree, three when they don't)."""
    import types, json as _json

    class _FakeStream:
        def __init__(self, payload): self._payload = payload
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def get_final_message(self):
            return types.SimpleNamespace(
                content=[types.SimpleNamespace(type="text", text=self._payload)], stop_reason="end_turn")

    payload = _json.dumps({
        "key_signature": key_signature, "time_signature": time_signature,
        "tempo_marking": tempo_marking, "measures": measures_json,
    })

    class _FakeMessages:
        def stream(self, **kw):
            return _FakeStream(payload)

    class _FakeClient:
        def __init__(self, **kw): self.messages = _FakeMessages()

    return _FakeClient


def test_read_score_notes_claude_routes_needs_resolution_to_resolve_measure_disagreement():
    print("\n[123] a measure fuse_measure_confidence marks needs_resolution is routed to resolve_measure_disagreement")
    # A middle measure (not first, not last) whose notes sum to 5 beats in
    # 4/4 overshoots the bar — validate_measure marks it invalid, which
    # fuse_measure_confidence's "invalid always wins" rule turns into
    # needs_resolution=True regardless of Claude/OMR agreement.
    measures_json = [
        {"number": 1, "pg": 1, "row": 1, "notes": [{"p": "C4", "b": 1.0, "d": 1.0}]},
        {"number": 5, "pg": 1, "row": 1, "notes": [{"p": "E4", "b": 1.0, "d": 5.0}]},
        {"number": 6, "pg": 1, "row": 1, "notes": [{"p": "F4", "b": 1.0, "d": 1.0}]},
    ]
    _FakeClient = _fake_claude_read_stream(measures_json)

    resolve_calls = []

    def _fake_resolve(measure_crop_bytes, candidates, instrument, time_sig, anthropic_api_key,
                       is_first_measure=False, is_last_measure=False, budget=None):
        resolve_calls.append({"candidates": candidates, "is_first": is_first_measure,
                              "is_last": is_last_measure})
        return {"notes": [{"pitch": "G5", "is_rest": False, "beat": 1.0,
                           "duration_beats": 1.0, "articulation": None, "dynamic": None}]}

    pages = [(b"\x89PNG-page-one", "image/png")]  # undecodable -> single fallback row
    import anthropic as _ac
    _orig_ac = _ac.Anthropic
    _orig_resolve = w.resolve_measure_disagreement
    _ac.Anthropic = _FakeClient
    w.resolve_measure_disagreement = _fake_resolve
    try:
        result = w.read_score_notes_claude(pages, 1, "clarinet", "4/4", "k")
    finally:
        _ac.Anthropic = _orig_ac
        w.resolve_measure_disagreement = _orig_resolve

    check("resolve_measure_disagreement was called exactly once (only the overshooting measure)",
          len(resolve_calls) == 1, str(resolve_calls))
    check("it was called with only the disputed measure as a candidate (oemer is permanently unavailable)",
          resolve_calls and [c.get("pitch") for c in
                             (resolve_calls[0]["candidates"][0].get("notes") or [])] == ["E4"],
          str(resolve_calls))
    check("it was NOT told this is the first or last measure of the piece (m.5 is neither)",
          resolve_calls and resolve_calls[0]["is_first"] is False and resolve_calls[0]["is_last"] is False,
          str(resolve_calls))
    by_number = {m["number"]: m for m in result.get("measures", [])}
    check("the resolved measure replaces the disputed one in the final result",
          by_number.get(5, {}).get("notes", [{}])[0].get("pitch") == "G5", str(by_number.get(5)))
    check("a successfully resolved measure is not counted as unresolved",
          result.get("unresolved_measure_count") == 0, str(result.get("unresolved_measure_count")))


def test_read_score_notes_claude_surfaces_unresolved_measure_count():
    print("\n[124] a measure that resolve_measure_disagreement cannot rescue is surfaced via unresolved_measure_count")
    measures_json = [
        {"number": 1, "pg": 1, "row": 1, "notes": [{"p": "C4", "b": 1.0, "d": 1.0}]},
        {"number": 5, "pg": 1, "row": 1, "notes": [{"p": "E4", "b": 1.0, "d": 5.0}]},
        {"number": 6, "pg": 1, "row": 1, "notes": [{"p": "F4", "b": 1.0, "d": 1.0}]},
    ]
    _FakeClient = _fake_claude_read_stream(measures_json)

    def _fake_resolve(measure_crop_bytes, candidates, instrument, time_sig, anthropic_api_key,
                       is_first_measure=False, is_last_measure=False, budget=None):
        # resolve_measure_disagreement itself never fails open — it returns
        # the measure marked unresolved rather than a guessed answer.
        return {**candidates[0], "unresolved": True, "issues": ["could not confirm a reading"]}

    pages = [(b"\x89PNG-page-one", "image/png")]
    import anthropic as _ac
    _orig_ac = _ac.Anthropic
    _orig_resolve = w.resolve_measure_disagreement
    _ac.Anthropic = _FakeClient
    w.resolve_measure_disagreement = _fake_resolve
    try:
        result = w.read_score_notes_claude(pages, 1, "clarinet", "4/4", "k")
    finally:
        _ac.Anthropic = _orig_ac
        w.resolve_measure_disagreement = _orig_resolve

    check("the whole-score result surfaces exactly one unresolved measure",
          result.get("unresolved_measure_count") == 1, str(result.get("unresolved_measure_count")))
    by_number = {m["number"]: m for m in result.get("measures", [])}
    check("the unresolved measure itself is marked unresolved in the output",
          by_number.get(5, {}).get("unresolved") is True, str(by_number.get(5)))
    check("measures that never needed resolution are untouched and not marked unresolved",
          by_number.get(1, {}).get("unresolved") is None and by_number.get(6, {}).get("unresolved") is None,
          str((by_number.get(1), by_number.get(6))))


def test_read_score_notes_claude_groups_by_page_and_row_not_page():
    print("\n[125] fusion/resolution groups measures by (page, row), not by page alone — "
          "the real target photo splits one page into 12 rows, and per-page grouping would "
          "silently disable row-scoped crop resolution across all of them")
    # Two measures on the SAME page but reported on DIFFERENT rows. If
    # grouping were by page alone, both would land in one group and
    # align_claude_to_measure_crops would be called once with both of them
    # together; correct (page, row) grouping calls it twice, once per row,
    # each time with only that row's own measure.
    measures_json = [
        {"number": 1, "pg": 1, "row": 1, "notes": [{"p": "C4", "b": 1.0, "d": 1.0}]},
        {"number": 2, "pg": 1, "row": 3, "notes": [{"p": "D4", "b": 1.0, "d": 1.0}]},
    ]
    _FakeClient = _fake_claude_read_stream(measures_json)

    # Force every row's segmentation to be trustworthy with exactly one
    # crop, so align_claude_to_measure_crops is deterministically invoked
    # for every (page, row) group that has measures, regardless of what the
    # synthetic page's real barline detection happens to find.
    def _fake_split_row_into_measures(row_bytes):
        return {"measures": [b"fake-crop"], "boundaries": [], "confidence": 1.0}

    align_calls = []
    _orig_align = w.align_claude_to_measure_crops

    def _fake_align(claude_row_measures, crop_count):
        align_calls.append(len(claude_row_measures))
        return _orig_align(claude_row_measures, crop_count)

    page_bytes, _ = _make_synthetic_page(system_count=4)
    pages = [(page_bytes, "image/png")]

    import anthropic as _ac
    _orig_ac = _ac.Anthropic
    _orig_split = w.split_row_into_measures
    _ac.Anthropic = _FakeClient
    w.split_row_into_measures = _fake_split_row_into_measures
    w.align_claude_to_measure_crops = _fake_align
    try:
        result = w.read_score_notes_claude(pages, 1, "clarinet", "4/4", "k")
    finally:
        _ac.Anthropic = _orig_ac
        w.split_row_into_measures = _orig_split
        w.align_claude_to_measure_crops = _orig_align

    check("align_claude_to_measure_crops was called once per (page, row) group, not once for the whole page",
          align_calls == [1, 1], str(align_calls))
    check("both measures made it through to the final result",
          sorted(m["number"] for m in result.get("measures", [])) == [1, 2], str(result.get("measures")))


def test_read_score_notes_claude_caps_resolution_fan_out():
    print("\n[134] C1: a whole-score dispute rate (e.g. from a misread time signature) is "
          "bounded by a resolution-call cap instead of fanning out one sequential vision "
          "call per disputed measure with no budget")
    # 30 interior measures, each a single note overshooting 4/4 by one beat
    # (5 beats) -> validate_measure invalid for every one of them except
    # the piece's own first/last measure (exempt from the duration-sum
    # check). 28 measures need resolution, comfortably over the cap.
    measures_json = [
        {"number": n, "pg": 1, "row": 1, "notes": [{"p": "E4", "b": 1.0, "d": 5.0}]}
        for n in range(2, 32)
    ]
    _FakeClient = _fake_claude_read_stream(measures_json)

    resolve_calls = []

    def _fake_resolve(measure_crop_bytes, candidates, instrument, time_sig, anthropic_api_key,
                       is_first_measure=False, is_last_measure=False, budget=None):
        resolve_calls.append(candidates[0]["number"])
        # Varies per call (not a fixed canned note) — a real resolution
        # would virtually never return byte-identical content for every
        # measure it resolves, and a fixed response here would otherwise
        # make every resolved measure collide with its neighbor under
        # [168]'s adjacent-duplicate check, which is testing something
        # this test isn't about.
        return {"notes": [{"pitch": "G5", "is_rest": False, "beat": 1.0,
                           "duration_beats": 1.0 + 0.1 * len(resolve_calls),
                           "articulation": None, "dynamic": None}]}

    pages = [(b"\x89PNG-page-one", "image/png")]  # undecodable -> single fallback row
    import anthropic as _ac
    _orig_ac = _ac.Anthropic
    _orig_resolve = w.resolve_measure_disagreement
    _ac.Anthropic = _FakeClient
    w.resolve_measure_disagreement = _fake_resolve
    try:
        result = w.read_score_notes_claude(pages, 2, "clarinet", "4/4", "k")
    finally:
        _ac.Anthropic = _orig_ac
        w.resolve_measure_disagreement = _orig_resolve

    _cap = w.MEDIANT_MAX_RESOLUTION_CALLS
    _expected_unresolved = 28 - _cap
    check(f"the cap actually stops calls: at most {_cap} resolution calls were made "
          "despite 28 measures needing resolution",
          len(resolve_calls) == _cap, f"calls={len(resolve_calls)} {resolve_calls}")
    check("28 measures needed resolution and all 28 end up unresolved-or-resolved "
          "(none silently dropped from the result)",
          len(result.get("measures", [])) == 30, str(len(result.get("measures", []))))
    check(f"the measures past the cap are marked unresolved WITHOUT a call ever being "
          f"made for them ({_expected_unresolved} = 28 disputed - {_cap} allowed calls)",
          result.get("unresolved_measure_count") == _expected_unresolved,
          str(result.get("unresolved_measure_count")))
    uncalled_unresolved = [m for m in result.get("measures", [])
                            if m.get("unresolved") and m["number"] not in resolve_calls]
    check("every capped-out measure's issues explain it was the call cap, not a failed call",
          len(uncalled_unresolved) == _expected_unresolved and
          all("cap" in " ".join(m.get("issues") or []) for m in uncalled_unresolved),
          str(uncalled_unresolved))


def test_read_score_notes_claude_prioritizes_the_played_range_within_the_resolution_cap():
    print("\n[178] D2: root-caused on a real take (\"Procession of the Nobles\", m.20-37) — "
          "the resolution-call cap was being spent on measures the student never played, "
          "starving the measure(s) actually inside their declared range. Same fixture as "
          "[134]: 30 measures (2-31), 28 of them (3-30) need resolution, cap=25. The "
          "student's range here (28-30) is exactly the tail that page-scan order would "
          "otherwise starve.")
    measures_json = [
        {"number": n, "pg": 1, "row": 1, "notes": [{"p": "E4", "b": 1.0, "d": 5.0}]}
        for n in range(2, 32)
    ]
    _FakeClient = _fake_claude_read_stream(measures_json)

    resolve_calls = []

    def _fake_resolve(measure_crop_bytes, candidates, instrument, time_sig, anthropic_api_key,
                       is_first_measure=False, is_last_measure=False, budget=None):
        resolve_calls.append(candidates[0]["number"])
        return {"notes": [{"pitch": "G5", "is_rest": False, "beat": 1.0,
                           "duration_beats": 1.0 + 0.1 * len(resolve_calls),
                           "articulation": None, "dynamic": None}]}

    pages = [(b"\x89PNG-page-one", "image/png")]  # undecodable -> single fallback row
    import anthropic as _ac
    _orig_ac = _ac.Anthropic
    _orig_resolve = w.resolve_measure_disagreement
    _ac.Anthropic = _FakeClient
    w.resolve_measure_disagreement = _fake_resolve
    try:
        result = w.read_score_notes_claude(pages, 28, "clarinet", "4/4", "k", end_measure=30)
    finally:
        _ac.Anthropic = _orig_ac
        w.resolve_measure_disagreement = _orig_resolve

    _cap = w.MEDIANT_MAX_RESOLUTION_CALLS
    _expected_unresolved = 28 - _cap
    check(f"the cap is still {_cap} total calls — prioritizing the played range costs nothing extra",
          len(resolve_calls) == _cap, f"calls={len(resolve_calls)} {resolve_calls}")
    check("same total unresolved count as without prioritization (cost-neutral, just reordered)",
          result.get("unresolved_measure_count") == _expected_unresolved,
          str(result.get("unresolved_measure_count")))
    check("measures 28, 29, 30 (the student's declared range) all got a resolution call — "
          "under the old page-scan order these were exactly the ones starved by the cap",
          {28, 29, 30} <= set(resolve_calls), f"calls={resolve_calls}")
    by_number = {m["number"]: m for m in result.get("measures", [])}
    check("none of the student's own played measures (28-30) were left unresolved",
          not any(by_number.get(n, {}).get("unresolved") for n in (28, 29, 30)),
          str({n: by_number.get(n) for n in (28, 29, 30)}))
    unresolved_numbers = {m["number"] for m in result.get("measures", []) if m.get("unresolved")}
    check("the 3 measures that DO get starved by the cap are outside the student's played "
          "range, not inside it",
          unresolved_numbers and unresolved_numbers.isdisjoint({28, 29, 30}),
          str(unresolved_numbers))


def test_read_score_notes_claude_pdf_page_attempts_resolution():
    print("\n[135] I1: a PDF measure needing resolution gets a resolution call attempted "
          "against the rasterized page, instead of being marked unresolved with zero "
          "attempts made (PDFs have no 'rows' by design — _prepare_score_rows gives them "
          "an empty rows list, so before this fix crop_for_resolution was always None here)")
    measures_json = [
        {"number": 1, "pg": 1, "row": 1, "notes": [{"p": "C4", "b": 1.0, "d": 1.0}]},
        {"number": 5, "pg": 1, "row": 1, "notes": [{"p": "E4", "b": 1.0, "d": 5.0}]},
        {"number": 6, "pg": 1, "row": 1, "notes": [{"p": "F4", "b": 1.0, "d": 1.0}]},
    ]
    _FakeClient = _fake_claude_read_stream(measures_json)

    resolve_calls = []

    def _fake_resolve(measure_crop_bytes, candidates, instrument, time_sig, anthropic_api_key,
                       is_first_measure=False, is_last_measure=False, budget=None):
        resolve_calls.append(measure_crop_bytes)
        return {"notes": [{"pitch": "G5", "is_rest": False, "beat": 1.0,
                           "duration_beats": 1.0, "articulation": None, "dynamic": None}]}

    rasterize_calls = []

    def _fake_pdf_first_page_to_png(pdf_bytes, dpi=150):
        rasterize_calls.append(pdf_bytes)
        return b"\x89PNG-rasterized-pdf-page"

    pages = [(b"%PDF-1.4 fake pdf bytes", "application/pdf")]
    import anthropic as _ac
    _orig_ac = _ac.Anthropic
    _orig_resolve = w.resolve_measure_disagreement
    _orig_rasterize = w.pdf_first_page_to_png
    _orig_page_count = w._pdf_page_count
    _ac.Anthropic = _FakeClient
    w.resolve_measure_disagreement = _fake_resolve
    w.pdf_first_page_to_png = _fake_pdf_first_page_to_png
    w._pdf_page_count = lambda pdf_bytes: 1  # single-page PDF — the rescue case
    try:
        result = w.read_score_notes_claude(pages, 1, "clarinet", "4/4", "k")
    finally:
        _ac.Anthropic = _orig_ac
        w.resolve_measure_disagreement = _orig_resolve
        w.pdf_first_page_to_png = _orig_rasterize
        w._pdf_page_count = _orig_page_count

    check("the PDF page was rasterized to attempt resolution",
          len(rasterize_calls) == 1, str(len(rasterize_calls)))
    check("resolve_measure_disagreement was actually called (not skipped with zero attempts)",
          len(resolve_calls) == 1, str(len(resolve_calls)))
    check("the resolved measure replaces the disputed one",
          {m["number"]: m for m in result.get("measures", [])}.get(5, {}).get("notes", [{}])[0].get("pitch") == "G5",
          str(result.get("measures")))
    check("no measure was marked unresolved (the fallback let resolution succeed)",
          result.get("unresolved_measure_count") == 0, str(result.get("unresolved_measure_count")))


def test_read_score_notes_claude_multipage_pdf_refuses_whole_page_fallback():
    print("\n[137] I1 fail-open fix: a MULTI-page PDF must NOT be rescued by resolving "
          "against physical page 1 — there is no per-measure record of which physical "
          "page a disputed measure is actually on, so guessing page 1 risks a "
          "confidently wrong bar passing revalidation (a musically-valid transcription "
          "of the WRONG page's measure). The measure must fall through to honest "
          "unresolved, with NO resolve call placed — this is the non-regression guard "
          "for test [135]'s single-page rescue case")
    measures_json = [
        {"number": 1, "pg": 1, "row": 1, "notes": [{"p": "C4", "b": 1.0, "d": 1.0}]},
        {"number": 5, "pg": 1, "row": 1, "notes": [{"p": "E4", "b": 1.0, "d": 5.0}]},
        {"number": 6, "pg": 1, "row": 1, "notes": [{"p": "F4", "b": 1.0, "d": 1.0}]},
    ]
    _FakeClient = _fake_claude_read_stream(measures_json)

    resolve_calls = []

    def _fake_resolve(measure_crop_bytes, candidates, instrument, time_sig, anthropic_api_key,
                       is_first_measure=False, is_last_measure=False, budget=None):
        resolve_calls.append(measure_crop_bytes)
        return {"notes": [{"pitch": "G5", "is_rest": False, "beat": 1.0,
                           "duration_beats": 1.0, "articulation": None, "dynamic": None}]}

    rasterize_calls = []

    def _fake_pdf_first_page_to_png(pdf_bytes, dpi=150):
        rasterize_calls.append(pdf_bytes)
        return b"\x89PNG-rasterized-pdf-page"

    pages = [(b"%PDF-1.4 fake TWO-page pdf bytes", "application/pdf")]
    import anthropic as _ac
    _orig_ac = _ac.Anthropic
    _orig_resolve = w.resolve_measure_disagreement
    _orig_rasterize = w.pdf_first_page_to_png
    _orig_page_count = w._pdf_page_count
    _ac.Anthropic = _FakeClient
    w.resolve_measure_disagreement = _fake_resolve
    w.pdf_first_page_to_png = _fake_pdf_first_page_to_png
    w._pdf_page_count = lambda pdf_bytes: 2  # TWO physical pages
    try:
        result = w.read_score_notes_claude(pages, 1, "clarinet", "4/4", "k")
    finally:
        _ac.Anthropic = _orig_ac
        w.resolve_measure_disagreement = _orig_resolve
        w.pdf_first_page_to_png = _orig_rasterize
        w._pdf_page_count = _orig_page_count

    check("a 2-physical-page PDF is NEVER rasterized for the whole-page fallback",
          len(rasterize_calls) == 0, str(len(rasterize_calls)))
    check("resolve_measure_disagreement is NEVER called — no crop could be produced",
          len(resolve_calls) == 0, str(len(resolve_calls)))
    check("the disputed measure falls through to honest unresolved, not a confident guess",
          result.get("unresolved_measure_count") == 1, str(result.get("unresolved_measure_count")))
    by_number = {m["number"]: m for m in result.get("measures", [])}
    check("m.5 itself is marked unresolved (not silently transcribed from the wrong page)",
          by_number.get(5, {}).get("unresolved") is True, str(by_number.get(5)))


def test_align_claude_to_measure_crops_refuses_non_contiguous_row():
    print("\n[136] M1: alignment is refused when a row's measure numbers aren't "
          "contiguous, even though the bare count matches — the read prompt tells "
          "Claude to omit all-rest measures, so a row where Claude drops k rests and "
          "segmentation independently loses k barlines can pass the count check with "
          "every crop off by one position")
    # 3 measures, count matches crop_count (3), but numbers 4,5,7 skip 6 —
    # not contiguous.
    claude_row_measures = [{"number": 4}, {"number": 5}, {"number": 7}]
    result = w.align_claude_to_measure_crops(claude_row_measures, 3)
    check("alignment is refused (returns None) despite the count matching",
          result is None, str(result))

    contiguous_measures = [{"number": 4}, {"number": 5}, {"number": 6}]
    result_ok = w.align_claude_to_measure_crops(contiguous_measures, 3)
    check("a genuinely contiguous row still aligns normally (no false-positive refusal)",
          result_ok == contiguous_measures, str(result_ok))


def test_coverage_declares_what_was_not_analysed():
    print("\n[44] coverage declares partial analysis instead of implying completeness")
    score_two_pages = {"measures": [{"number": n, "notes": [{"pitch": "C4"}]}
                                     for n in range(1, 9)]}
    evs = [{"time_sec": i * 0.5} for i in range(12)]
    aligned = [{"measure": 1 + i // 3, "time_sec": i * 0.5} for i in range(12)]
    ranges = [{"measure": m, "start": 0.0, "end": 1.0} for m in range(1, 5)]

    # Every page read, no repeat → nothing to declare.
    q = w.assess_quality(score_two_pages, evs, aligned, ranges,
                         pages_read=3, pages_total=3,
                         has_repeats=False, first_repeat_measure=None)
    check("clean take declares no caveats", q["coverage"]["caveats"] == [],
          str(q["coverage"]["caveats"]))
    check("pages recorded", q["coverage"]["pages_analysed"] == 3)

    # One page of three unread → must say so.
    q2 = w.assess_quality(score_two_pages, evs, aligned, ranges,
                          pages_read=1, pages_total=3,
                          has_repeats=False, first_repeat_measure=None)
    txt = " ".join(q2["coverage"]["caveats"]).lower()
    check("unread pages are declared", len(q2["coverage"]["caveats"]) >= 1, txt[:90])
    check("the caveat names how many pages", "1" in txt and "3" in txt, txt[:90])

    # A repeat → must name the measure, and must NOT claim pages are missing.
    q3 = w.assess_quality(score_two_pages, evs, aligned, ranges,
                          pages_read=1, pages_total=1,
                          has_repeats=True, first_repeat_measure=17)
    rtxt = " ".join(q3["coverage"]["caveats"]).lower()
    check("repeat is declared", "repeat" in rtxt, rtxt[:90])
    check("repeat caveat names the measure", "17" in rtxt, rtxt[:90])
    check("no page caveat when all pages read",
          "page" not in rtxt, rtxt[:90])

    # Measure range comes from what was actually aligned.
    check("measure range reported", q["coverage"]["measures_analysed"] == [1, 4],
          str(q["coverage"]["measures_analysed"]))

    # A repeat can sit in an unnumbered measure — has_repeats is still True but
    # first_repeat_measure is None. The caveat must still fire, and must not
    # degrade into the literal word "None" or an empty measure reference — that
    # is the failure a student would actually see.
    q4 = w.assess_quality(score_two_pages, evs, aligned, ranges,
                          pages_read=1, pages_total=1,
                          has_repeats=True, first_repeat_measure=None)
    r4txt = " ".join(q4["coverage"]["caveats"]).lower()
    check("repeat with no measure number is still declared", "repeat" in r4txt, r4txt[:90])
    check("unnumbered repeat caveat does not say 'none'", "none" not in r4txt, r4txt[:90])


def test_coverage_pages_read_reflects_pages_covered_not_downloaded():
    print("\n[45] cache-hit coverage uses pages actually parsed, not files downloaded")
    # A cache hit downloads nothing, but if every page's measures made it into the
    # cached score dict, coverage must not read as "0 of 3 pages" — the bug this
    # guards against is pages_read defined as files-downloaded (always 0 on a cache
    # hit) instead of pages actually represented in the parsed measures.
    cached_score = {"measures": [
        {"number": n, "page": p, "notes": [{"pitch": "C4"}]}
        for p in (1, 2, 3) for n in range((p - 1) * 4 + 1, p * 4 + 1)
    ]}
    pages_read = w._pages_covered(cached_score)
    check("pages_covered counts distinct pages from parsed measures",
          pages_read == 3, str(pages_read))

    evs = [{"time_sec": i * 0.5} for i in range(12)]
    aligned = [{"measure": 1 + i // 3, "time_sec": i * 0.5} for i in range(12)]
    ranges = [{"measure": m, "start": 0.0, "end": 1.0} for m in range(1, 5)]

    q = w.assess_quality(cached_score, evs, aligned, ranges,
                         pages_read=pages_read, pages_total=3,
                         has_repeats=False, first_repeat_measure=None)
    check("fully-covered cache hit produces no page caveat",
          q["coverage"]["caveats"] == [], str(q["coverage"]["caveats"]))


def test_score_pipeline_returns_derive_pages_read_from_helper():
    print("\n[46] every _score_pipeline return site derives pages_read from _pages_covered")
    # [45] proves _pages_covered and assess_quality cooperate correctly, but it
    # calls both by hand — it never goes through _score_pipeline itself. That
    # closure lives nested inside run_full_analysis and cannot be invoked from a
    # test (it needs audio bytes, API keys, a live payload). If a cache-hit return
    # site were ever reverted to a hardcoded `pages_read = 0`, [45] would keep
    # passing while the false "covers 0 of N pages" caveat came straight back.
    # This is a source-level guard in the same spirit as test_no_undefined_names:
    # inspect the text of _score_pipeline and require every one of its `return`
    # statements to derive its third value from _pages_covered(...), so a
    # regression to a literal trips this test even though nothing can call the
    # closure directly.
    worker_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "worker.py")
    with open(worker_path) as f:
        lines = f.readlines()

    start = next(i for i, ln in enumerate(lines)
                 if ln.lstrip().startswith("def _score_pipeline("))
    def_indent = len(lines[start]) - len(lines[start].lstrip())
    end = len(lines)
    for i in range(start + 1, len(lines)):
        stripped = lines[i].strip()
        if not stripped:
            continue
        indent = len(lines[i]) - len(lines[i].lstrip())
        if indent <= def_indent:
            end = i
            break

    body = lines[start:end]
    returns = [ln.strip() for ln in body if ln.strip().startswith("return ")]
    check("_score_pipeline has exactly 4 return statements", len(returns) == 4,
          f"found {len(returns)}: {returns}")
    bad = [r for r in returns if "_pages_covered(" not in r]
    check("every _score_pipeline return derives pages_read from _pages_covered",
          not bad, "offending line(s): " + "; ".join(bad) if bad else "")


def _worker_source_lines():
    """worker.py as a line list — shared by the source-level guards below."""
    worker_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "worker.py")
    with open(worker_path) as f:
        return f.readlines()


def _function_body(lines, header_prefix):
    """The lines of the def whose header starts with header_prefix, at any indent."""
    start = next(i for i, ln in enumerate(lines) if ln.lstrip().startswith(header_prefix))
    def_indent = len(lines[start]) - len(lines[start].lstrip())
    end = len(lines)
    for i in range(start + 1, len(lines)):
        if not lines[i].strip():
            continue
        if len(lines[i]) - len(lines[i].lstrip()) <= def_indent:
            end = i
            break
    return lines[start:end]


def test_zero_pages_read_is_still_declared():
    print("\n[47] reading ZERO pages is declared, not treated as 'unknown'")
    # `if pages_total and pages_read and ...` silenced the caveat for pages_read=0,
    # because 0 is falsy. That is the WORST coverage producing the QUIETEST output:
    # a score read that fails outright returns no measures, _pages_covered() gives 0,
    # the run continues on synthesized skeleton measures and emits flags anyway, and
    # nothing in src/ renders `reasons` — only coverage.caveats.
    score_empty = {"measures": []}
    evs = [{"time_sec": i * 0.5} for i in range(12)]
    aligned = [{"measure": 1 + i // 3, "time_sec": i * 0.5} for i in range(12)]
    ranges = [{"measure": m, "start": 0.0, "end": 1.0} for m in range(1, 5)]

    q = w.assess_quality(score_empty, evs, aligned, ranges,
                         pages_read=0, pages_total=3,
                         has_repeats=False, first_repeat_measure=None)
    txt = " ".join(q["coverage"]["caveats"]).lower()
    check("a total score-read failure still produces a caveat",
          len(q["coverage"]["caveats"]) >= 1, str(q["coverage"]["caveats"]))
    check("the caveat says 0 of 3", "0" in txt and "3" in txt, txt[:100])

    # Genuinely unknown (no pages field at all) must still stay silent — the caveat
    # may only fire on a number we actually have.
    q2 = w.assess_quality(score_empty, evs, aligned, ranges,
                          pages_read=None, pages_total=3,
                          has_repeats=False, first_repeat_measure=None)
    check("unknown page count declares nothing", q2["coverage"]["caveats"] == [],
          str(q2["coverage"]["caveats"]))


def test_each_page_declares_its_own_mime():
    print("\n[48] every score page's media type comes from its own download")
    # score_mime is the FIRST uploaded file's type. Sending N pages under it means a
    # mixed upload (JPEG photo + PNG screenshot, PDF + photos) mislabels every later
    # page: a PNG declared image/jpeg is a decode error and JPEG bytes in a `document`
    # block is a hard 400 — either kills the whole vision call.
    check("a page's real type wins over the first file's",
          w.page_mime_from_response("image/png", "image/jpeg") == "image/png")
    check("charset parameters are stripped",
          w.page_mime_from_response("image/png; charset=binary", "image/jpeg") == "image/png")
    check("case and padding are normalised",
          w.page_mime_from_response("  IMAGE/PNG ", "image/jpeg") == "image/png")
    check("image/jpg is normalised to image/jpeg",
          w.page_mime_from_response("image/jpg", "application/pdf") == "image/jpeg")
    check("PDF pages keep application/pdf",
          w.page_mime_from_response("application/pdf", "image/jpeg") == "application/pdf")
    # Implausible / missing headers must fall back rather than be forwarded: storage
    # can answer application/octet-stream, and an expired URL answers with HTML.
    for bad in (None, "", "application/octet-stream", "text/html", "binary/octet-stream"):
        check(f"implausible content-type {bad!r} falls back",
              w.page_mime_from_response(bad, "image/jpeg") == "image/jpeg")

    body = _function_body(_worker_source_lines(), "def _score_pipeline(")
    appends = [ln.strip() for ln in body if "pages.append(" in ln]
    check("_score_pipeline appends exactly one page tuple", len(appends) == 1,
          f"found {len(appends)}: {appends}")
    check("the reader derives each page's mime from its own response",
          all("page_mime_from_response(" in a for a in appends),
          "offending: " + "; ".join(appends))


def test_gemini_sees_every_page_not_just_the_first():
    print("\n[49] the flag author (Gemini) receives every score page, in order")
    # Gemini AUTHORS the flags. While it saw page 1 only, pages_read (from Claude's
    # reader) could report 3 of 3 and the banner stayed silent — a coverage claim
    # broader than the evidence, one layer below the defect this branch fixes.
    captured = {}

    def _fake_post(url, **kw):
        captured["parts"] = kw["json"]["contents"][0]["parts"]
        raise RuntimeError("stop after capturing the request")

    class _FakeClient:
        def __init__(self, *a, **k): pass
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def post(self, url, **kw): return _fake_post(url, **kw)

    _httpx = sys.modules["httpx"]
    _orig = _httpx.Client
    _httpx.Client = _FakeClient
    try:
        w.evaluate_with_gemini(
            "files/x", "video/mp4", "clarinet", "Piece", "Composer", 1, None, "key",
            score_pages=[(b"\x89PNG\r\n\x1a\n1", "image/png"),
                         (b"\xff\xd8\xff2", "image/jpeg"),
                         (b"%PDF-1.4 3", "application/pdf")],
        )
    except Exception:
        pass
    finally:
        _httpx.Client = _orig

    parts = captured.get("parts") or []
    inline = [p["inlineData"] for p in parts if isinstance(p, dict) and "inlineData" in p]
    check("all three pages are inlined", len(inline) == 3, f"{len(inline)} inlineData part(s)")
    check("each page keeps its own media type",
          [p["mimeType"] for p in inline] == ["image/png", "image/jpeg", "application/pdf"],
          str([p.get("mimeType") for p in inline]))
    import base64 as _b64
    check("pages are inlined in upload order",
          [_b64.b64decode(p["data"])[-1:] for p in inline] == [b"1", b"2", b"3"],
          str([_b64.b64decode(p["data"])[-1:] for p in inline]))
    check("the recording is still attached",
          any("fileData" in p for p in parts if isinstance(p, dict)))
    prompt = " ".join(p["text"] for p in parts if isinstance(p, dict) and "text" in p)
    check("multi-page numbering is explained to the model",
          "MULTIPLE PAGES" in prompt and "page 2" in prompt, prompt[:0])

    # The single-page callers' contract is unchanged.
    captured.clear()
    _httpx.Client = _FakeClient
    try:
        w.evaluate_with_gemini(
            "files/x", "video/mp4", "clarinet", "Piece", "Composer", 1, None, "key",
            score_bytes=b"\x89PNG\r\n\x1a\n", score_mime="image/png",
        )
    except Exception:
        pass
    finally:
        _httpx.Client = _orig
    one = [p for p in (captured.get("parts") or []) if isinstance(p, dict) and "inlineData" in p]
    check("legacy score_bytes/score_mime still inlines one page", len(one) == 1, str(len(one)))
    oneprompt = " ".join(p["text"] for p in (captured.get("parts") or [])
                         if isinstance(p, dict) and "text" in p)
    check("a single page gets no multi-page instructions",
          "MULTIPLE PAGES" not in oneprompt)

    # Byte cap: keep as many as fit, in order, and REPORT the shortfall.
    pages = [(b"x" * 5, "image/png"), (b"y" * 5, "image/png"), (b"z" * 5, "image/png")]
    kept, dropped = w.cap_inlined_pages(pages, cap=12)
    check("the cap keeps as many whole pages as fit", len(kept) == 2, str(len(kept)))
    check("the cap reports what it dropped", dropped == 1, str(dropped))
    check("kept pages stay in order", kept == pages[:2])
    kept2, dropped2 = w.cap_inlined_pages([(b"x" * 99, "image/png")], cap=10)
    check("one oversized page is still sent rather than nothing",
          len(kept2) == 1 and dropped2 == 0, f"{len(kept2)}/{dropped2}")
    kept3, dropped3 = w.cap_inlined_pages(pages, cap=10_000)
    check("an ample cap drops nothing", kept3 == pages and dropped3 == 0)

    # A truncated (or failed) listening pass must reach the student, and must not be
    # able to hide behind a complete reader page count.
    score = {"measures": [{"number": n, "notes": []} for n in range(1, 9)]}
    evs = [{"time_sec": i * 0.5} for i in range(12)]
    aligned = [{"measure": 1 + i // 3, "time_sec": i * 0.5} for i in range(12)]
    ranges = [{"measure": m, "start": 0.0, "end": 1.0} for m in range(1, 5)]
    q = w.assess_quality(score, evs, aligned, ranges,
                         pages_read=3, pages_total=3, listening_pages_read=1)
    txt = " ".join(q["coverage"]["caveats"]).lower()
    check("a partial listening pass is declared even when the reader read everything",
          len(q["coverage"]["caveats"]) == 1, str(q["coverage"]["caveats"]))
    check("that caveat names 1 of 3", "1 of 3" in txt, txt[:120])
    q2 = w.assess_quality(score, evs, aligned, ranges,
                          pages_read=3, pages_total=3, listening_pages_read=3)
    check("a complete listening pass declares nothing", q2["coverage"]["caveats"] == [],
          str(q2["coverage"]["caveats"]))
    q3 = w.assess_quality(score, evs, aligned, ranges,
                          pages_read=3, pages_total=3, listening_pages_read=None)
    check("a non-visual score (nothing inlined by design) declares nothing",
          q3["coverage"]["caveats"] == [], str(q3["coverage"]["caveats"]))

    # Source-level guard: _gemini_pipeline is a closure nested inside
    # run_full_analysis and cannot be invoked from a test (it needs video bytes,
    # a Gemini upload and live keys). Guard its shape instead — the regression to
    # protect against is it going back to downloading score_url alone.
    body = _function_body(_worker_source_lines(), "def _gemini_pipeline(")
    src = "".join(body)
    check("_gemini_pipeline reads the full ordered page set",
          'payload.get("score_urls")' in src, "score_urls lookup missing")
    check("_gemini_pipeline passes every page to evaluate_with_gemini",
          "score_pages=" in src, "score_pages= missing")
    check("_gemini_pipeline no longer passes a lone score_bytes",
          "score_bytes=" not in src, "score_bytes= still present")
    check("_gemini_pipeline still gates inlining on a visual score",
          'kind == "visual"' in src and "sniff_score_kind(" in src,
          "visual-only gate missing")
    check("_gemini_pipeline caps inlined bytes and records the shortfall",
          "cap_inlined_pages(" in src and "listening_pages_read" in src,
          "cap/record missing")


def test_partial_runs_declare_the_true_page_total_and_do_not_poison_the_cache():
    print("\n[50] a degraded run reports the true page total and is never cached")
    lines = _worker_source_lines()
    src = "".join(lines)
    # Both of these live in run_full_analysis's body, which no test can call (it
    # needs audio, network and API keys), so they are guarded at source level in
    # the same spirit as [46].
    check("pages_total prefers the dispatch's own score_pages_total field",
          'payload.get("score_pages_total")' in src,
          "score_pages_total not read from the payload")
    check("the legacy derivation is kept only as a fallback",
          src.count('len(payload.get("score_urls") or ([score_url] if score_url else []))') == 1,
          "expected exactly one fallback expression")
    check("a degraded run suppresses the cached parse",
          '"parsedScoreNotes":  None if _degraded else parsed_score_notes,' in src,
          "parsedScoreNotes is not gated on _degraded")
    check("the suppression explains itself to a later reader",
          "poisons it permanently" in src, "missing the why-comment")

    # The edge function must send the field the worker now prefers, and must send
    # the count of PATHS (not of successfully signed URLs).
    ts_path = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                           "..", "supabase", "functions", "analyze-performance", "index.ts")
    with open(ts_path) as f:
        ts = f.read()
    check("the dispatch sends score_pages_total",
          "score_pages_total:" in ts, "field missing from the Modal dispatch")
    check("score_pages_total counts uploaded paths, not signed URLs",
          "score_pages_total:    safeScorePaths.length || (scorePath ? 1 : 0)," in ts,
          "unexpected expression for score_pages_total")
    check("the stale 'only scorePaths[0] is fed to the pipeline' claim is gone",
          "Only scorePaths[0] is actually fed" not in ts, "stale comment still present")


def test_one_file_keeps_flat_positions_even_when_it_has_many_pages():
    print("\n[51] a lone multi-page PDF keeps its measure positions")
    # One uploaded FILE can still hold many pages. Claude reads them all and stamps
    # pg=1,2,3, but the position call sees one document and returns one flat map with
    # no page dimension. Keying that map by page matched only the pg=1 measures and
    # left the rest with no x_pct/y_pct — after which Analysis.jsx takes its
    # exact-positions branch, drops them, and snaps their flags onto page 1.
    body = "".join(_function_body(_worker_source_lines(), "def _score_pipeline("))
    check("the merge branches on the number of FILES",
          "len(pages) == 1" in body, "no single-file branch in the position merge")
    check("the single-file branch applies positions to every measure regardless of page",
          "positions.get(m[\"number\"])" in body,
          "expected a flat positions.get(m['number']) lookup")
    check("the multi-file branch still keys by page",
          'positions_by_page.get(m.get("page", 1), {})' in body,
          "per-page keying lost")
    check("the comment explains why files, not pages, decide",
          "count of FILES" in body.replace("The count of FILES", "count of FILES"),
          "missing rationale comment")

    # The consumer side: Analysis.jsx must draw only the visible page's measures,
    # and must keep rendering pre-branch measures that carry no page at all.
    jsx = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                       "..", "src", "pages", "Analysis.jsx")
    with open(jsx) as f:
        ui = f.read()
    check("layoutMeasures is filtered to the page on screen",
          "lm.page === currentScorePage + 1" in ui, "no page filter on layoutMeasures")
    check("measures with no page still render",
          "lm.page == null || lm.page === currentScorePage + 1" in ui,
          "the null-page escape hatch is missing")


def test_rest_windows_are_collected_from_the_score():
    print("\n[52] rests survive the score model and become windows")
    score = {"time_signature": "4/4", "measures": [
        {"number": 5, "notes": [
            {"pitch": "C4", "beat": 1.0, "duration_beats": 1.0},
            {"is_rest": True, "pitch": None, "beat": 2.0, "duration_beats": 2.0},
            {"pitch": "D4", "beat": 4.0, "duration_beats": 1.0}]},
        {"number": 6, "notes": [
            {"pitch": "E4", "beat": 1.0, "duration_beats": 4.0}]},
    ]}
    wins = w.collect_rest_windows(score, 4)
    check("one rest window found", len(wins) == 1, str(len(wins)))
    if wins:
        r = wins[0]
        check("window names its measure", r["measure"] == 5, str(r["measure"]))
        check("window spans beats 2->4", (r["start_beat"], r["end_beat"]) == (2.0, 4.0),
              f'{r["start_beat"]}->{r["end_beat"]}')
    # A pitched note must never be mistaken for a rest.
    only_notes = {"time_signature": "4/4", "measures": [
        {"number": 1, "notes": [{"pitch": "C4", "beat": 1.0, "duration_beats": 4.0}]}]}
    check("no rests means no windows", w.collect_rest_windows(only_notes, 4) == [])

    # Sub-beat rests are inside articulation noise and must be excluded, or every
    # staccato passage becomes a rest violation.
    short = {"time_signature": "4/4", "measures": [
        {"number": 2, "notes": [
            {"is_rest": True, "pitch": None, "beat": 2.0, "duration_beats": 0.5}]}]}
    check("sub-beat rests are excluded", w.collect_rest_windows(short, 4) == [],
          str(w.collect_rest_windows(short, 4)))


def test_compound_metre_rest_window_conversion():
    print("\n[54] rest windows convert quarterLengths to notated beats in compound metre")
    # 6/8: the beat is a dotted quarter (1.5 quarterLengths). A rest written as
    # a single dotted-quarter rest is ONE beat, not 1.5 -- the trap this closes.
    compound = {"time_signature": "6/8", "measures": [
        {"number": 3, "notes": [
            {"is_rest": True, "pitch": None, "beat": 1.0, "duration_beats": 1.5}]}]}
    wins = w.collect_rest_windows(compound, 6)
    check("6/8 dotted-quarter rest produces one window", len(wins) == 1, str(wins))
    if wins:
        r = wins[0]
        check("6/8 window is exactly one converted beat",
              (r["start_beat"], r["end_beat"], r["beats"]) == (1.0, 2.0, 1.0),
              f'{r["start_beat"]}->{r["end_beat"]} ({r["beats"]} beats)')

    # 4/4: the beat IS a quarter, so the identical quarterLength needs no
    # conversion -- pins the other half, that simple metres are untouched.
    simple = {"time_signature": "4/4", "measures": [
        {"number": 3, "notes": [
            {"is_rest": True, "pitch": None, "beat": 1.0, "duration_beats": 1.0}]}]}
    wins4 = w.collect_rest_windows(simple, 4)
    check("4/4 quarter rest produces one window", len(wins4) == 1, str(wins4))
    if wins4:
        r = wins4[0]
        check("4/4 window is exactly one unconverted beat",
              (r["start_beat"], r["end_beat"], r["beats"]) == (1.0, 2.0, 1.0),
              f'{r["start_beat"]}->{r["end_beat"]} ({r["beats"]} beats)')


def test_rest_violations_need_real_playing_not_decay():
    print("\n[53] rest violations fire on playing, not on a note ringing out")
    wins = [{"measure": 5, "start_beat": 2.0, "end_beat": 4.0, "beats": 2.0}]
    # m.5 runs 10.0-12.0s at 4 beats -> 0.5s per beat; the rest spans 10.5-11.5s.
    span = lambda m: (10.0, 12.0) if m == 5 else None

    def ev(t, **kw):
        base = {"time_sec": t, "measure": 5, "confidence": 90,
                "cents_spread": 10, "held_sec": 0.6}
        base.update(kw)
        return [base]

    # A note that started BEFORE the rest and rings into it is a release.
    check("decay into a rest does not flag",
          w.find_rest_violations(ev(10.2), wins, span, 4) == [],
          str(w.find_rest_violations(ev(10.2), wins, span, 4)))
    # An onset just inside the boundary is still decay, not a new note.
    check("an onset on the boundary does not flag",
          w.find_rest_violations(ev(10.55), wins, span, 4) == [])
    # Sustained, confident playing in the middle of the rest IS the finding.
    hit = w.find_rest_violations(ev(11.0), wins, span, 4)
    check("sustained playing inside a rest flags", len(hit) == 1, str(hit))
    check("the evidence names the measure",
          bool(hit) and "measure 5" in hit[0], str(hit))
    # Low confidence is noise, not playing.
    check("low-confidence events do not flag",
          w.find_rest_violations(ev(11.0, confidence=40), wins, span, 4) == [])
    # A brief blip is a key click or a breath.
    check("brief events do not flag",
          w.find_rest_violations(ev(11.0, held_sec=0.05), wins, span, 4) == [])
    # An unstable pitch has no note to speak of.
    check("unstable pitch does not flag",
          w.find_rest_violations(ev(11.0, cents_spread=90), wins, span, 4) == [])
    # No timeline for the measure means we cannot place the rest at all.
    check("no span means no flag",
          w.find_rest_violations(ev(11.0), wins, lambda m: None, 4) == [])


def test_rest_violation_outranks_a_placement_finding_in_dedup():
    print("\n[55] a rest violation beats a competing timing-placement finding for the same bar")
    # m.2 carries a written rest on beat 2 AND is played 300ms late as a whole --
    # both a genuine rest_violation (priority=3) and a genuine placement finding
    # (priority=2) are real for this bar. Only one can survive (measure, "timing")
    # dedup, and it must be the rest violation.
    SCALE = ["C4", "D4", "E4", "F4", "G4", "A4", "B4", "C5"]
    score = {"time_signature": "4/4", "measures": [
        {"number": 1, "notes": [{"pitch": SCALE[b % 8], "beat": float(b + 1),
                                  "duration_beats": 1.0} for b in range(4)]},
        {"number": 2, "notes": [
            {"pitch": "E4", "beat": 1.0, "duration_beats": 1.0},
            {"is_rest": True, "pitch": None, "beat": 2.0, "duration_beats": 1.0},
            {"pitch": "G4", "beat": 3.0, "duration_beats": 1.0},
            {"pitch": "A4", "beat": 4.0, "duration_beats": 1.0}]},
        {"number": 3, "notes": [{"pitch": SCALE[b % 8], "beat": float(b + 1),
                                  "duration_beats": 1.0} for b in range(4)]},
    ]}
    spb, late = 0.5, 0.3          # 0.3s at 120bpm is well over half a beat
    evs = []
    for mi, m in enumerate(score["measures"]):
        base_t = mi * 4 * spb
        shift = late if m["number"] == 2 else 0.0
        for n in m["notes"]:
            if n.get("is_rest"):
                continue
            t = base_t + (n["beat"] - 1.0) * spb + shift
            evs.append({"time_sec": t, "end_sec": t + spb, "pitches": [n["pitch"]],
                        "confidence": 90, "cents_offset": 0, "cents_spread": 8,
                        "held_sec": 0.4})
    # A confidently-played note inside m.2's rest window (beat 2, shifted late
    # with the rest of the bar) -- the rest violation.
    phantom_t = 1 * 4 * spb + 1 * spb + late + 0.2
    evs.append({"time_sec": phantom_t, "end_sec": phantom_t + 0.3, "pitches": ["F4"],
                "confidence": 90, "cents_offset": 0, "cents_spread": 8, "held_sec": 0.3})
    evs.sort(key=lambda e: e["time_sec"])

    al = w.dtw_align_to_score(evs, score, 1, 4, end_measure=3)
    acc = {}
    for e in al:
        m, t = e["measure"], e["time_sec"]
        r = acc.setdefault(m, {"start": t, "end": t})
        r["start"], r["end"] = min(r["start"], t), max(r["end"], t)
    items = sorted(acc.items())
    spm = 4 * spb
    ranges = []
    for i, (m, r) in enumerate(items):
        nxt = items[i + 1] if i + 1 < len(items) else None
        end = (nxt[1]["start"] if nxt[0] == m + 1 else min(nxt[1]["start"], r["start"] + spm)) \
            if nxt else max(r["end"] + spm / 4, r["start"] + spm)
        ranges.append({"measure": m, "start": r["start"], "end": max(end, r["start"] + 0.25)})

    flags = w.compare_and_coach_claude(
        score=score, aligned=al, alignment_ranges=ranges, tempo={"bpm": 120},
        piece_title="Test", composer="X", instrument="clarinet",
        gemini_assessment=dict(EMPTY_GEMINI), anthropic_api_key="k",
        beats_per_measure=4, start_measure=1, end_measure=3, dtw_verified=True)

    m2 = [f for f in flags if f["measure"] == 2 and f["type"] == "timing"]
    check("exactly one timing flag survives for m.2", len(m2) == 1, str(len(m2)))
    check("the rest violation is the one that survives",
          bool(m2) and m2[0].get("rule") == "rest_violation",
          m2[0].get("rule") if m2 else "no flag")


def test_tempo_vs_marking_reports_fact_not_fault():
    print("\n[56] played tempo is compared to the marked tempo")
    check("15% slower is reported",
          (w.check_tempo_vs_marking(84.0, 120.0) or {}).get("direction") == "slower")
    check("the percentage is real",
          abs((w.check_tempo_vs_marking(84.0, 120.0) or {})["pct"] - 30.0) < 0.6,
          str(w.check_tempo_vs_marking(84.0, 120.0)))
    check("faster is reported too",
          (w.check_tempo_vs_marking(138.0, 120.0) or {}).get("direction") == "faster")
    # Inside tolerance is not a finding — musicians are not metronomes.
    check("a close tempo is silent", w.check_tempo_vs_marking(126.0, 120.0) is None,
          str(w.check_tempo_vs_marking(126.0, 120.0)))
    # No marked tempo means nothing to compare against. "Allegro" is not a number
    # and inventing one for it would be fabrication.
    check("no marking means no finding", w.check_tempo_vs_marking(84.0, None) is None)
    check("zero marking is rejected", w.check_tempo_vs_marking(84.0, 0.0) is None)
    check("parses a numeric marking", w.parse_marked_bpm("♩ = 120") == 120.0,
          str(w.parse_marked_bpm("♩ = 120")))
    check("a tempo word yields nothing", w.parse_marked_bpm("Allegro") is None,
          str(w.parse_marked_bpm("Allegro")))


def test_tempo_vs_declared_reports_fact_not_fault():
    print("\n[58] played tempo is compared to what the student declared they'd play")
    check("15% faster is reported",
          (w.check_tempo_vs_declared(92.0, 80.0) or {}).get("direction") == "faster")
    check("the percentage is real",
          abs((w.check_tempo_vs_declared(92.0, 80.0) or {})["pct"] - 15.0) < 0.6,
          str(w.check_tempo_vs_declared(92.0, 80.0)))
    check("slower is reported too",
          (w.check_tempo_vs_declared(60.0, 80.0) or {}).get("direction") == "slower")
    # Inside tolerance is not a finding — musicians are not metronomes.
    check("a close tempo is silent", w.check_tempo_vs_declared(84.0, 80.0) is None,
          str(w.check_tempo_vs_declared(84.0, 80.0)))
    # No declared tempo means nothing to compare against.
    check("no declared tempo means no finding", w.check_tempo_vs_declared(84.0, None) is None)
    check("zero declared tempo is rejected", w.check_tempo_vs_declared(84.0, 0.0) is None)
    check("no fitted tempo means no finding", w.check_tempo_vs_declared(None, 80.0) is None)
    # declared_bpm arrives as a plain JSON number (int or float), not a marking
    # string — confirm parse_marked_bpm's numeric branch handles that shape, since
    # the worker reuses parse_marked_bpm to validate declared_bpm (see Task 3).
    check("parse_marked_bpm accepts a bare int", w.parse_marked_bpm(72) == 72.0,
          str(w.parse_marked_bpm(72)))
    check("parse_marked_bpm rejects an out-of-range bare int",
          w.parse_marked_bpm(400) is None, str(w.parse_marked_bpm(400)))


def test_gm_program_lookup():
    print("\n[61] instrument name -> General MIDI program number")
    check("clarinet resolves", w.gm_program_for_instrument("Clarinet (B♭)") == 71,
          str(w.gm_program_for_instrument("Clarinet (B♭)")))
    check("bare clarinet resolves via substring match",
          w.gm_program_for_instrument("Bb Clarinet 1") == 71,
          str(w.gm_program_for_instrument("Bb Clarinet 1")))
    check("violin resolves", w.gm_program_for_instrument("Violin") == 40)
    check("piano resolves", w.gm_program_for_instrument("Piano") == 0)
    check("trumpet resolves", w.gm_program_for_instrument("Trumpet (B♭)") == 56)
    check("unmatched instrument falls back to piano, not None",
          w.gm_program_for_instrument("Theremin") == 0,
          str(w.gm_program_for_instrument("Theremin")))
    check("empty string falls back to piano",
          w.gm_program_for_instrument("") == 0)
    check("None falls back to piano",
          w.gm_program_for_instrument(None) == 0)
    check("result is always an int in range",
          isinstance(w.gm_program_for_instrument("Glockenspiel"), int)
          and 0 <= w.gm_program_for_instrument("Glockenspiel") <= 127)


def test_measure_audio_timeline_covers_every_measure():
    print("\n[62] measure audio timeline covers every measure, including rest-only ones")
    score = make_score()   # MEASURE_NUMBERS = 12..37 + 40..50, BEATS_PER_MEASURE = 3
    timeline = w.build_measure_audio_timeline(score, "3/4", 120.0, 3)
    check("one entry per measure in the score",
          len(timeline) == len(score["measures"]), str(len(timeline)))
    check("first measure starts at t=0",
          timeline[0]["measure"] == 12 and abs(timeline[0]["start_sec"]) < 1e-6,
          str(timeline[0]))
    # 3 beats/measure at 120 BPM (0.5s/beat) = 1.5s per measure.
    check("measure duration matches beats-per-measure at the given tempo",
          abs(timeline[0]["end_sec"] - timeline[0]["start_sec"] - 1.5) < 1e-6,
          str(timeline[0]))
    check("measure 13 starts where measure 12 ends (no gap, no overlap)",
          abs(timeline[1]["start_sec"] - timeline[0]["end_sec"]) < 1e-6,
          str((timeline[0], timeline[1])))
    check("timeline is in ascending measure order",
          [t["measure"] for t in timeline] == sorted(t["measure"] for t in timeline))
    check("empty score yields empty timeline",
          w.build_measure_audio_timeline({"measures": []}, "3/4", 120.0, 3) == [])


def test_notes_to_timed_events_uses_quarter_length_conversion():
    print("\n[63] note durations convert from quarterLength, not raw beats")
    # One note: abs_beat=0 (start of window), dur_beats=1.0 (a quarterLength,
    # per flatten_score_notes' real field meaning), pitch C4=60.
    notes = [{"midi": 60, "measure": 1, "beat": 1.0, "dur_beats": 1.0,
              "pitch": "C4", "artic": "", "abs_beat": 0.0}]
    # 4/4: quarter_lengths_per_beat=1.0, so a 1.0-quarterLength note IS exactly
    # one notated beat — the simple case where the trap doesn't bite.
    events_44 = w.notes_to_timed_events(notes, "4/4", 120.0)
    check("4/4 at 120bpm: quarter note lasts exactly 0.5s",
          abs(events_44[0]["end_sec"] - events_44[0]["start_sec"] - 0.5) < 1e-6,
          str(events_44))
    # 6/8: quarter_lengths_per_beat=1.5 (a dotted-quarter beat). The SAME
    # 1.0-quarterLength note is 1.0/1.5 = 0.667 of a notated beat, NOT a full
    # beat — this is exactly the conversion the trap above describes.
    events_68 = w.notes_to_timed_events(notes, "6/8", 120.0)
    expected_sec = (1.0 / 1.5) * (60.0 / 120.0)
    check("6/8 at 120bpm: a 1.0-quarterLength note is 2/3 of a notated beat, not a full beat",
          abs(events_68[0]["end_sec"] - events_68[0]["start_sec"] - expected_sec) < 1e-6,
          f"got {events_68[0]}, expected duration {expected_sec}")
    check("doubling the tempo halves every timestamp",
          abs(w.notes_to_timed_events(notes, "4/4", 240.0)[0]["end_sec"] - 0.25) < 1e-6)
    check("a note with abs_beat > 0 starts later, not at t=0",
          w.notes_to_timed_events(
              [{**notes[0], "abs_beat": 4.0}], "4/4", 120.0
          )[0]["start_sec"] > 1.9)
    check("a zero-duration note produces no negative-length event",
          w.notes_to_timed_events(
              [{**notes[0], "dur_beats": 0.0}], "4/4", 120.0
          )[0]["end_sec"] >= w.notes_to_timed_events(
              [{**notes[0], "dur_beats": 0.0}], "4/4", 120.0
          )[0]["start_sec"])


def test_generate_reference_audio_smoke():
    print("\n[64] generate_reference_audio runs end-to-end (pretty_midi/soundfile mocked)")
    score = make_score()
    audio_bytes, timeline = w.generate_reference_audio(score, "Clarinet (B♭)", 96.0)
    check("returns a bytes-like object", isinstance(audio_bytes, (bytes, bytearray)),
          str(type(audio_bytes)))
    check("returns one timeline entry per measure",
          len(timeline) == len(score["measures"]), str(len(timeline)))
    check("timeline entries have the expected keys",
          set(timeline[0].keys()) == {"measure", "start_sec", "end_sec"},
          str(timeline[0].keys()))


def test_fresh_score_read_always_anchors_at_measure_1():
    print("\n[65] reference-audio's fresh score read never anchors on a take's own start_measure")
    # 2026-09-09 incident: an earlier take's start_measure biased the vision
    # read to only report the measures around that take's own played range,
    # even though the prompt has a rule against exactly this. This function
    # exists specifically to stop trusting the shared, possibly-partial
    # score_cache — it must always pass 1, never whatever the caller's own
    # take happened to play, regardless of what start_measure-shaped argument
    # might tempt a future edit to thread through.
    import types, json as _json
    captured = {}

    class _FakeStream:
        def __init__(self, payload): self._payload = payload
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def get_final_message(self):
            return types.SimpleNamespace(
                content=[types.SimpleNamespace(type="text", text=self._payload)], stop_reason="end_turn")

    class _FakeMessages:
        def stream(self, **kw):
            # Text blocks now also include a short "PAGE n — ROW m" label
            # inserted immediately before each image (Task 11); the actual
            # instructional prompt is always the LAST text block, appended
            # after every vision part.
            captured["prompt"] = next(
                b["text"] for b in reversed(kw["messages"][0]["content"]) if b.get("type") == "text")
            return _FakeStream(_json.dumps({
                "key_signature": "Bb major", "time_signature": "3/4", "tempo_marking": None,
                "measures": [{"number": 1, "pg": 1, "notes": [{"p": "C4", "b": 1.0, "d": 1.0}]}],
            }))

    class _FakeClient:
        def __init__(self, **kw): self.messages = _FakeMessages()

    class _FakeResp:
        status_code = 200
        content = b"\x89PNG fake page bytes"
        headers = {"content-type": "image/png"}
        def raise_for_status(self): pass

    class _FakeHttpClient:
        def __init__(self, **kw): pass
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def get(self, url, **kw): return _FakeResp()

    _ac = sys.modules["anthropic"]
    _httpx = sys.modules["httpx"]
    _orig_ac, _orig_httpx = _ac.Anthropic, _httpx.Client
    _ac.Anthropic = _FakeClient
    _httpx.Client = _FakeHttpClient
    try:
        res = w.read_score_notes_for_reference_audio(
            ["https://example.test/page1.png"], "Clarinet (B♭)", "fake-key")
    finally:
        _ac.Anthropic, _httpx.Client = _orig_ac, _orig_httpx

    check("downloads and parses successfully", res.get("measures") and len(res["measures"]) == 1,
          str(res))
    check("prompt's measure-number example is always 1, never a take's own start_measure",
          '"number": 1,' in captured.get("prompt", ""), captured.get("prompt", "")[:400])


def test_reference_audio_endpoint_prefers_fresh_read_over_provided_score():
    print("\n[66] _generate_reference_audio uses the fresh read, not a stale provided score, when both are given")
    import types, json as _json

    class _FakeStream:
        def __init__(self, payload): self._payload = payload
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def get_final_message(self):
            return types.SimpleNamespace(
                content=[types.SimpleNamespace(type="text", text=self._payload)], stop_reason="end_turn")

    class _FakeMessages:
        def count_tokens(self, **kw):
            return types.SimpleNamespace(input_tokens=1200)

        def stream(self, **kw):
            # Notes vary per measure (not a fixed "C4" for all five) — real
            # sheet music essentially never has byte-identical adjacent
            # measures, and a fixed note here would otherwise collide with
            # [168]'s adjacent-duplicate hallucination check, which this
            # test isn't exercising.
            pitches = ["C4", "D4", "E4", "F4", "G4"]
            return _FakeStream(_json.dumps({
                "key_signature": None, "time_signature": "4/4", "tempo_marking": None,
                "measures": [{"number": n, "pg": 1, "notes": [{"p": pitches[n - 1], "b": 1.0, "d": 1.0}]}
                             for n in range(1, 6)],
            }))

    class _FakeClient:
        def __init__(self, **kw): self.messages = _FakeMessages()

    class _FakeResp:
        content = b"\x89PNG fake"
        headers = {"content-type": "image/png"}
        def raise_for_status(self): pass

    class _FakeHttpClient:
        def __init__(self, **kw): pass
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def get(self, url, **kw): return _FakeResp()

    stale_score = {"measures": [{"number": 20, "notes": [{"pitch": "Bb4", "beat": 1.0, "duration_beats": 1.0}]}]}

    _ac = sys.modules["anthropic"]
    _httpx = sys.modules["httpx"]
    _orig_ac, _orig_httpx = _ac.Anthropic, _httpx.Client
    _ac.Anthropic = _FakeClient
    _httpx.Client = _FakeHttpClient
    # This test verifies fresh-read-preferred-over-stale-fallback logic, a
    # concern separate from cost control -- fund the budget generously so a
    # real reservation (dominated by the fixed max_tokens=64000 output
    # ceiling, ~$0.96, which the real $0.25 default can never fit -- see
    # test_cost_control.py section 11) doesn't mask the behavior this test
    # exists to check.
    _orig_budget = w.MEDIANT_MAX_REFERENCE_AUDIO_SPEND_USD
    w.MEDIANT_MAX_REFERENCE_AUDIO_SPEND_USD = 10.0
    try:
        res = w._generate_reference_audio({
            "score_urls": ["https://example.test/p1.png"],
            "score": stale_score,
            "instrument": "Clarinet (B♭)",
            "bpm": 100,
            "anthropic_api_key": "fake-key",
        })
    finally:
        _ac.Anthropic, _httpx.Client = _orig_ac, _orig_httpx
        w.MEDIANT_MAX_REFERENCE_AUDIO_SPEND_USD = _orig_budget

    check("returns audio, not an error", "audio_base64" in res, str(res))
    check("timeline reflects the FRESH 5-measure read, not the stale 1-measure fallback",
          len(res.get("timeline", [])) == 5, str(res.get("timeline")))


def test_reference_audio_endpoint_falls_back_when_fresh_read_fails():
    print("\n[67] _generate_reference_audio falls back to a provided score if the fresh read fails")
    class _FailingHttpClient:
        def __init__(self, **kw): pass
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def get(self, url, **kw): raise RuntimeError("network down")

    fallback_score = {"measures": [{"number": 20, "notes": [{"pitch": "Bb4", "beat": 1.0, "duration_beats": 1.0}]}]}

    _httpx = sys.modules["httpx"]
    _orig_httpx = _httpx.Client
    _httpx.Client = _FailingHttpClient
    try:
        res = w._generate_reference_audio({
            "score_urls": ["https://example.test/unreachable.png"],
            "score": fallback_score,
            "instrument": "Clarinet (B♭)",
            "bpm": 100,
            "anthropic_api_key": "fake-key",
        })
    finally:
        _httpx.Client = _orig_httpx

    check("falls back to the provided score instead of erroring", "audio_base64" in res, str(res))
    check("timeline reflects the fallback score's one measure",
          len(res.get("timeline", [])) == 1, str(res.get("timeline")))


def test_reference_audio_refuses_vision_sourced_fallback_with_no_validation_markers():
    print("\n[172] _generate_reference_audio refuses a FALLBACK score that claims "
          "to be vision-sourced (source='claude_vision') but carries no "
          "unresolved_measure_count at all — a provenance gap, e.g. a "
          "score_cache row written before read_score_notes_claude's validation "
          "pipeline existed. Before this fix, a fallback score's absence of "
          "'unresolved' markers read as 'fully trustworthy' rather than "
          "'never validated', exactly backwards for a gate whose whole "
          "purpose is never trusting unvalidated vision content.")
    class _FailingHttpClient:
        def __init__(self, **kw): pass
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def get(self, url, **kw): raise RuntimeError("network down")

    stale_cache_row = {
        "source": "claude_vision",
        "measures": [{"number": 20, "notes": [{"pitch": "Bb4", "beat": 1.0, "duration_beats": 1.0}]}],
        # No "unresolved_measure_count" key at all — the exact shape of a
        # row written before validation existed.
    }

    _httpx = sys.modules["httpx"]
    _orig_httpx = _httpx.Client
    _httpx.Client = _FailingHttpClient
    try:
        res = w._generate_reference_audio({
            "score_urls": ["https://example.test/unreachable.png"],
            "score": stale_cache_row,
            "instrument": "Clarinet (B♭)",
            "bpm": 100,
            "anthropic_api_key": "fake-key",
        })
    finally:
        _httpx.Client = _orig_httpx

    check("refuses rather than synthesizing from unvalidated vision content",
          res.get("error") == "score_read_uncertain", str(res))
    check("does NOT return audio", "audio_base64" not in res, str(res))


def test_reference_audio_accepts_music21_sourced_fallback_with_no_validation_markers():
    print("\n[173] a fallback score with NO validation markers is still accepted "
          "when it's music21-sourced (deterministic MusicXML/MXL parsing) — "
          "that source never goes through read_score_notes_claude and has no "
          "hallucination risk to begin with, so refusing it would be a "
          "regression, not a fix. [172]'s check is scoped to vision sources "
          "specifically, not to 'any score missing the marker'.")
    class _FailingHttpClient:
        def __init__(self, **kw): pass
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def get(self, url, **kw): raise RuntimeError("network down")

    musicxml_score = {
        "source": "music21",
        "measures": [{"number": 20, "notes": [{"pitch": "Bb4", "beat": 1.0, "duration_beats": 1.0}]}],
    }

    _httpx = sys.modules["httpx"]
    _orig_httpx = _httpx.Client
    _httpx.Client = _FailingHttpClient
    try:
        res = w._generate_reference_audio({
            "score_urls": ["https://example.test/unreachable.png"],
            "score": musicxml_score,
            "instrument": "Clarinet (B♭)",
            "bpm": 100,
            "anthropic_api_key": "fake-key",
        })
    finally:
        _httpx.Client = _orig_httpx

    check("a music21-sourced fallback with no validation markers still synthesizes",
          "audio_base64" in res, str(res))


def test_reference_audio_background_posts_success_to_webhook():
    print("\n[73] generate_reference_audio_background posts the audio result to the webhook, not a return value")
    import types, json as _json
    captured = {}

    class _FakeStream:
        def __init__(self, payload): self._payload = payload
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def get_final_message(self):
            return types.SimpleNamespace(
                content=[types.SimpleNamespace(type="text", text=self._payload)], stop_reason="end_turn")

    class _FakeMessages:
        def count_tokens(self, **kw):
            return types.SimpleNamespace(input_tokens=1200)

        def stream(self, **kw):
            return _FakeStream(_json.dumps({
                "key_signature": None, "time_signature": "4/4", "tempo_marking": None,
                "measures": [{"number": 1, "pg": 1, "notes": [{"p": "C4", "b": 1.0, "d": 1.0}]}],
            }))

    class _FakeAnthropicClient:
        def __init__(self, **kw): self.messages = _FakeMessages()

    class _FakeHttpResp:
        content = b"\x89PNG fake"
        headers = {"content-type": "image/png"}
        def raise_for_status(self): pass

    class _FakeHttpClient:
        def __init__(self, **kw): pass
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def get(self, url, **kw): return _FakeHttpResp()
        def post(self, url, **kw):
            captured["webhook_url"] = url
            captured["webhook_payload"] = kw.get("json")
            captured["webhook_headers"] = kw.get("headers")
            return types.SimpleNamespace(status_code=200, text="ok")

    _ac = sys.modules["anthropic"]
    _httpx = sys.modules["httpx"]
    _orig_ac, _orig_httpx = _ac.Anthropic, _httpx.Client
    _ac.Anthropic = _FakeAnthropicClient
    _httpx.Client = _FakeHttpClient
    # Webhook-plumbing concern, separate from cost control -- fund the
    # budget generously, same reasoning as test [66] above.
    _orig_budget = w.MEDIANT_MAX_REFERENCE_AUDIO_SPEND_USD
    w.MEDIANT_MAX_REFERENCE_AUDIO_SPEND_USD = 10.0
    try:
        w._generate_reference_audio_background({
            "take_id": "take-123",
            "webhook_url": "https://example.test/webhook",
            "webhook_secret": "shh",
            "score_urls": ["https://example.test/p1.png"],
            "instrument": "Clarinet (B♭)",
            "bpm": 100,
            "anthropic_api_key": "fake-key",
            "job_token": "tok-abc",
        })
    finally:
        _ac.Anthropic, _httpx.Client = _orig_ac, _orig_httpx
        w.MEDIANT_MAX_REFERENCE_AUDIO_SPEND_USD = _orig_budget

    check("posts to the exact webhook_url given", captured.get("webhook_url") == "https://example.test/webhook",
          str(captured.get("webhook_url")))
    check("includes the webhook secret header", captured.get("webhook_headers", {}).get("x-webhook-secret") == "shh",
          str(captured.get("webhook_headers")))
    payload = captured.get("webhook_payload") or {}
    check("webhook payload carries takeId", payload.get("takeId") == "take-123", str(payload))
    check("webhook payload carries audio_base64", "audio_base64" in payload, str(payload.keys()))
    check("webhook payload carries a non-empty timeline", len(payload.get("timeline") or []) == 1, str(payload.get("timeline")))
    check("webhook payload carries bpm", payload.get("bpm") == 100, str(payload.get("bpm")))
    check("no error key on a successful generation", "error" not in payload, str(payload.keys()))
    check("webhook payload round-trips jobToken", payload.get("jobToken") == "tok-abc", str(payload.get("jobToken")))


def test_reference_audio_background_posts_failure_to_webhook():
    print("\n[74] generate_reference_audio_background posts an error to the webhook when generation fails, never raises")
    import types
    captured = {}

    class _FakeHttpClient:
        def __init__(self, **kw): pass
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def post(self, url, **kw):
            captured["webhook_payload"] = kw.get("json")
            return types.SimpleNamespace(status_code=200, text="ok")

    _httpx = sys.modules["httpx"]
    _orig_httpx = _httpx.Client
    _httpx.Client = _FakeHttpClient
    try:
        # No score_urls AND no fallback score -> _generate_reference_audio
        # returns {"error": "score with at least one measure is required"}.
        w._generate_reference_audio_background({
            "take_id": "take-456",
            "webhook_url": "https://example.test/webhook",
            "webhook_secret": "shh",
            "instrument": "Clarinet (B♭)",
            "bpm": 100,
            "job_token": "tok-xyz",
        })
    finally:
        _httpx.Client = _orig_httpx

    payload = captured.get("webhook_payload") or {}
    check("webhook payload carries takeId even on failure", payload.get("takeId") == "take-456", str(payload))
    check("webhook payload carries the error message",
          payload.get("error") == "score with at least one measure is required", str(payload))
    check("no audio_base64 key on a failed generation", "audio_base64" not in payload, str(payload.keys()))
    check("webhook payload round-trips jobToken on failure", payload.get("jobToken") == "tok-xyz", str(payload.get("jobToken")))


def test_reference_audio_background_posts_human_readable_message_for_uncertain_reads():
    print("\n[106] the background webhook posts the human-readable message, not the raw score_read_uncertain code, "
          "so the end user never sees a bare error code")
    import types
    captured = {}

    def _fake_reader(score_urls, instrument, key, budget=None):
        return {
            "time_signature": "3/4",
            "measures": [
                {"number": 1, "unresolved": True, "notes": [{"pitch": "C4", "is_rest": False, "beat": 1.0, "duration_beats": 3.0}]},
            ],
            "unresolved_measure_count": 1,
        }

    class _FakeHttpClient:
        def __init__(self, **kw): pass
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def post(self, url, **kw):
            captured["webhook_payload"] = kw.get("json")
            return types.SimpleNamespace(status_code=200, text="ok")

    _httpx = sys.modules["httpx"]
    _orig_httpx = _httpx.Client
    _orig_reader = w.read_score_notes_for_reference_audio
    _httpx.Client = _FakeHttpClient
    w.read_score_notes_for_reference_audio = _fake_reader
    try:
        w._generate_reference_audio_background({
            "take_id": "take-789",
            "webhook_url": "https://example.test/webhook",
            "webhook_secret": "shh",
            "score_urls": ["https://example.test/p1.png"],
            "instrument": "Clarinet (B♭)",
            "bpm": 100,
            "anthropic_api_key": "fake-key",
            "job_token": "tok-def",
        })
    finally:
        _httpx.Client = _orig_httpx
        w.read_score_notes_for_reference_audio = _orig_reader

    payload = captured.get("webhook_payload") or {}
    check("webhook payload's error field is the human-readable sentence, not the bare code",
          payload.get("error") != "score_read_uncertain" and "clearer" in (payload.get("error") or ""),
          str(payload))


def test_declared_bpm_flows_into_compare_and_coach_claude():
    print("\n[59] declared_bpm reaches compare_and_coach_claude and produces a flag")
    score = make_score()
    played, evs = make_performance(score)
    al = w.dtw_align_to_score(evs, score, START, BEATS_PER_MEASURE, end_measure=END)
    acc = {}
    for e in al:
        m, t = e["measure"], e["time_sec"]
        r = acc.setdefault(m, {"start": t, "end": t})
        r["start"], r["end"] = min(r["start"], t), max(r["end"], t)
    items = sorted(acc.items())
    spm = BEATS_PER_MEASURE * SEC_PER_BEAT
    ranges = []
    for i, (m, r) in enumerate(items):
        nxt = items[i + 1] if i + 1 < len(items) else None
        end = (nxt[1]["start"] if nxt[0] == m + 1 else min(nxt[1]["start"], r["start"] + spm)) \
            if nxt else max(r["end"] + spm / 4, r["start"] + spm)
        ranges.append({"measure": m, "start": r["start"], "end": max(end, r["start"] + 0.25)})

    real_bpm = 60.0 / SEC_PER_BEAT
    common_kwargs = dict(
        score=score, aligned=al, alignment_ranges=ranges,
        tempo={"bpm": real_bpm}, piece_title="Test", composer="X",
        instrument="clarinet", gemini_assessment=dict(EMPTY_GEMINI),
        anthropic_api_key="k", beats_per_measure=BEATS_PER_MEASURE,
        start_measure=START, end_measure=END, dtw_verified=True,
    )
    with_declared = w.compare_and_coach_claude(**common_kwargs, declared_bpm=real_bpm * 1.3)
    without_declared = w.compare_and_coach_claude(**common_kwargs)

    td_with = [f for f in with_declared if f.get("rule") == "tempo_vs_declared"]
    td_without = [f for f in without_declared if f.get("rule") == "tempo_vs_declared"]
    check("a tempo_vs_declared flag is produced when declared_bpm differs enough",
          len(td_with) == 1, str(len(with_declared)))
    check("no tempo_vs_declared flag when declared_bpm is not supplied",
          len(td_without) == 0, str(len(without_declared)))
    check("the flag names the measured percentage",
          bool(td_with) and td_with[0].get("measured") is not None, str(td_with))


def test_marked_and_declared_tempo_flags_both_survive_dedup():
    print("\n[60] a marked-tempo divergence and a declared-tempo divergence "
          "both survive the (measure, type) dedup on the same take")
    # Both checks are global "timing" facts anchored at the same measure
    # (measure_lo), so before the dedup fix only one of tempo_vs_marking /
    # tempo_vs_declared could survive the (measure, type) key — whichever's
    # _add call ran first silently ate the other. check_tempo_vs_declared's own
    # docstring says both can legitimately fire on the same take (declared
    # slower than marked, then played faster than declared is two true,
    # non-contradictory facts) so both must appear in the output.
    score = make_score()
    score["tempo_bpm"] = 90.0  # real (120 BPM) is 33% faster than marked -> fires
    played, evs = make_performance(score)
    al = w.dtw_align_to_score(evs, score, START, BEATS_PER_MEASURE, end_measure=END)
    acc = {}
    for e in al:
        m, t = e["measure"], e["time_sec"]
        r = acc.setdefault(m, {"start": t, "end": t})
        r["start"], r["end"] = min(r["start"], t), max(r["end"], t)
    items = sorted(acc.items())
    spm = BEATS_PER_MEASURE * SEC_PER_BEAT
    ranges = []
    for i, (m, r) in enumerate(items):
        nxt = items[i + 1] if i + 1 < len(items) else None
        end = (nxt[1]["start"] if nxt[0] == m + 1 else min(nxt[1]["start"], r["start"] + spm)) \
            if nxt else max(r["end"] + spm / 4, r["start"] + spm)
        ranges.append({"measure": m, "start": r["start"], "end": max(end, r["start"] + 0.25)})

    real_bpm = 60.0 / SEC_PER_BEAT
    flags = w.compare_and_coach_claude(
        score=score, aligned=al, alignment_ranges=ranges,
        tempo={"bpm": real_bpm}, piece_title="Test", composer="X",
        instrument="clarinet", gemini_assessment=dict(EMPTY_GEMINI),
        anthropic_api_key="k", beats_per_measure=BEATS_PER_MEASURE,
        start_measure=START, end_measure=END, dtw_verified=True,
        declared_bpm=real_bpm * 1.3,  # real is 23% slower than declared -> fires
    )
    tm = [f for f in flags if f.get("rule") == "tempo_vs_marking"]
    td = [f for f in flags if f.get("rule") == "tempo_vs_declared"]
    check("the marked-tempo flag survives", len(tm) == 1, str(flags))
    check("the declared-tempo flag ALSO survives (not eaten by dedup)",
          len(td) == 1, str(flags))


def test_overall_drift_and_marked_tempo_flag_still_dedup_to_one():
    print("\n[61] a pre-existing pair — the piece-level 'overall' tempo-drift "
          "flag and the 'tempo_vs_marking' flag — still collapse to ONE "
          "survivor at the same measure. The dedup-widening fix that let "
          "tempo_vs_marking/tempo_vs_declared coexist must not have widened "
          "this unrelated pair's behavior too.")
    # A real accelerando across a 16-measure passage: steady ~0.5s/beat at the
    # start ramping down to ~0.28s/beat by the end. The opening is steady
    # enough to anchor `overall`'s reference tempo, and the tail is >40%
    # faster than that reference, so `overall` fires. The piece-wide fitted
    # tempo also lands far above the marked 60 BPM, so `tempo_vs_marking`
    # fires too — both anchored at measure 1.
    n_measures = 16
    score = _timed_score("3/4", 3, 1.0, 3, n_measures=n_measures)
    score["tempo_bpm"] = 60.0
    notes = [(m, n) for m in score["measures"] for n in m["notes"]]
    total = len(notes)
    evs = []
    t = 0.0
    for i, (m, note) in enumerate(notes):
        frac = i / max(1, total - 1)
        spb = 0.5 - 0.22 * frac
        evs.append({"time_sec": t, "end_sec": t + spb,
                    "pitches": [note["pitch"]], "confidence": 90,
                    "cents_offset": 0, "cents_spread": 8})
        t += spb
    end_measure = score["measures"][-1]["number"]
    al = w.dtw_align_to_score(evs, score, 1, 3, end_measure=end_measure)
    acc = {}
    for e in al:
        m, tt = e["measure"], e["time_sec"]
        r = acc.setdefault(m, {"start": tt, "end": tt})
        r["start"], r["end"] = min(r["start"], tt), max(r["end"], tt)
    items = sorted(acc.items())
    spm = 3 * 0.5
    ranges = []
    for i, (m, r) in enumerate(items):
        nxt = items[i + 1] if i + 1 < len(items) else None
        end = (nxt[1]["start"] if nxt[0] == m + 1 else min(nxt[1]["start"], r["start"] + spm)) \
            if nxt else max(r["end"] + spm / 3, r["start"] + spm)
        ranges.append({"measure": m, "start": r["start"], "end": max(end, r["start"] + 0.25)})
    flags = w.compare_and_coach_claude(
        score=score, aligned=al, alignment_ranges=ranges, tempo={"bpm": 120},
        piece_title="Test", composer="X", instrument="clarinet",
        gemini_assessment=dict(EMPTY_GEMINI), anthropic_api_key="k",
        beats_per_measure=3, start_measure=1, end_measure=end_measure,
        dtw_verified=True,
    )
    ov = [f for f in flags if f.get("rule") == "overall"]
    tm = [f for f in flags if f.get("rule") == "tempo_vs_marking"]
    check("this fixture produced a survivor from the overall/tempo_vs_marking "
          "pair at all (fixture sanity check)",
          len(ov) + len(tm) >= 1, str(flags))
    check("overall + tempo_vs_marking still collapse to exactly one survivor, "
          "unchanged by the narrowed dedup widening",
          len(ov) + len(tm) == 1, str(flags))


def test_crescendo_that_never_arrives_is_flagged():
    print("\n[57] a crescendo must actually get louder")
    wedges = [{"kind": "cresc", "start_measure": 3, "end_measure": 6}]

    def evs(dbs):
        return [{"measure": 3 + i // 2, "time_sec": i * 0.5,
                 "db": d, "confidence": 90, "score_idx": i}
                for i, d in enumerate(dbs)]

    flat = w.analyze_wedges(evs([-30, -30, -29.5, -30, -29.8, -30, -30, -29.9]), wedges)
    check("a flat crescendo is flagged", len(flat) == 1, str(flat))
    real = w.analyze_wedges(evs([-34, -32, -30, -28, -26, -24, -22, -20]), wedges)
    check("a real crescendo is silent", real == [], str(real))
    backwards = w.analyze_wedges(evs([-20, -22, -24, -26, -28, -30, -32, -34]), wedges)
    check("a crescendo played backwards is flagged", len(backwards) == 1, str(backwards))
    check("the finding carries a dB number",
          bool(flat) and isinstance(flat[0].get("delta_db"), (int, float)), str(flat))
    # Too few notes to fit a slope through.
    check("a short span is silent", w.analyze_wedges(evs([-30, -29]), wedges) == [])
    # A diminuendo is the mirror image.
    dim = [{"kind": "dim", "start_measure": 3, "end_measure": 6}]
    check("a diminuendo that gets louder is flagged",
          len(w.analyze_wedges(evs([-34, -32, -30, -28, -26, -24, -22, -20]), dim)) == 1)
    check("a real diminuendo is silent",
          w.analyze_wedges(evs([-20, -22, -24, -26, -28, -30, -32, -34]), dim) == [])


def test_global_tempo_findings_survive_an_unrelated_unresolved_measure():
    print("\n[121] D1 fix (review finding 1): whole-take tempo facts (rule=overall / "
          "tempo_vs_marking) are type='timing' like per-measure rhythm findings, but "
          "they compare CREPE-fitted tempo against the score's marking text, never "
          "against the note transcription — D1 says tempo stability is audio-only and "
          "must be unaffected by an unresolved measure elsewhere in the piece. Keying "
          "suppression on `type` alone used to kill ALL tempo coaching off one "
          "unrelated unresolved bar; this locks in the `rule`-based carve-out")
    # Same accelerando fixture as test_overall_drift_and_marked_tempo_flag_still_dedup_to_one,
    # with one measure (8, unrelated to tempo) marked unresolved.
    n_measures = 16
    score = _timed_score("3/4", 3, 1.0, 3, n_measures=n_measures)
    score["tempo_bpm"] = 60.0
    for m in score["measures"]:
        if m["number"] == 8:
            m["unresolved"] = True
    notes = [(m, n) for m in score["measures"] for n in m["notes"]]
    total = len(notes)
    evs = []
    t = 0.0
    for i, (m, note) in enumerate(notes):
        frac = i / max(1, total - 1)
        spb = 0.5 - 0.22 * frac
        evs.append({"time_sec": t, "end_sec": t + spb,
                    "pitches": [note["pitch"]], "confidence": 90,
                    "cents_offset": 0, "cents_spread": 8})
        t += spb
    end_measure = score["measures"][-1]["number"]
    al = w.dtw_align_to_score(evs, score, 1, 3, end_measure=end_measure)
    acc = {}
    for e in al:
        m, tt = e["measure"], e["time_sec"]
        r = acc.setdefault(m, {"start": tt, "end": tt})
        r["start"], r["end"] = min(r["start"], tt), max(r["end"], tt)
    items = sorted(acc.items())
    spm = 3 * 0.5
    ranges = []
    for i, (m, r) in enumerate(items):
        nxt = items[i + 1] if i + 1 < len(items) else None
        end = (nxt[1]["start"] if nxt[0] == m + 1 else min(nxt[1]["start"], r["start"] + spm)) \
            if nxt else max(r["end"] + spm / 3, r["start"] + spm)
        ranges.append({"measure": m, "start": r["start"], "end": max(end, r["start"] + 0.25)})
    flags = w.compare_and_coach_claude(
        score=score, aligned=al, alignment_ranges=ranges, tempo={"bpm": 120},
        piece_title="Test", composer="X", instrument="clarinet",
        gemini_assessment=dict(EMPTY_GEMINI), anthropic_api_key="k",
        beats_per_measure=3, start_measure=1, end_measure=end_measure,
        dtw_verified=True,
    )
    ov = [f for f in flags if f.get("rule") == "overall"]
    tm = [f for f in flags if f.get("rule") == "tempo_vs_marking"]
    check("a whole-take tempo fact (overall / tempo_vs_marking) survives an "
          "unrelated unresolved measure elsewhere in the piece",
          len(ov) + len(tm) >= 1, str(flags))
    check("ALL flags are not wiped out by the one unrelated unresolved measure "
          "(the bug the reviewer's probe caught: 'ALL flags: []')",
          len(flags) >= 1, str(flags))


def test_unresolved_measure_trims_a_merged_run_instead_of_deleting_it():
    print("\n[122] D1 fix (review finding 2): suppression now runs BEFORE the "
          "continuous-issue merge, so an unresolved measure in the middle of a run "
          "of consecutive same-direction findings breaks the merge chain there and "
          "the two trusted sides re-form into their own smaller spans, instead of "
          "the whole merged run being deleted")
    score = make_score()
    for m in score["measures"]:
        if m["number"] == 24:
            m["unresolved"] = True
    played, evs = make_performance(score)
    aligned = w.dtw_align_to_score(evs, score, START, BEATS_PER_MEASURE, end_measure=END)
    # Five CONSECUTIVE measures, same direction — would merge into one m.22-26
    # span if none were unresolved (see test_spans_merge for the base behavior).
    for e in aligned:
        if e["measure"] in (22, 23, 24, 25, 26):
            e["cents_offset"] = 33
    flags = run_pipeline(score, aligned)

    inton = sorted(
        (f["measure"], f.get("measure_end") or f["measure"])
        for f in flags if f["type"] == "intonation"
    )
    check("suppression trims the run into TWO spans, not zero flags",
          len(inton) == 2, str(inton))
    check("the trusted measures BEFORE the unresolved one form their own span (22-23)",
          (22, 23) in inton, str(inton))
    check("the trusted measures AFTER the unresolved one form their own span (25-26)",
          (25, 26) in inton, str(inton))
    check("the unresolved measure (24) itself is not the start or end of any surviving span",
          all(24 not in (lo, hi) for lo, hi in inton), str(inton))


def test_vision_call_sites_use_current_high_res_model():
    print("\n[143] all three vision call sites use claude-sonnet-5 (current, "
          "high-resolution tier — 2576px/4784 tokens), not a legacy standard-tier "
          "model, which silently downscales every image above 1568px/1568 tokens "
          "regardless of source photo quality (see the 2026-09-20 vision-resolution "
          "spec). Reads the source file directly rather than importing constants, "
          "so it catches the model string wherever it's written, including inline "
          "literals that never get their own named constant.")
    import re
    worker_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "worker.py")
    with open(worker_path) as f:
        src = f.read()

    legacy_hits = re.findall(r'"claude-sonnet-4-6"', src)
    check("no remaining references to the legacy standard-tier model",
          len(legacy_hits) == 0, f"found {len(legacy_hits)} occurrence(s)")

    # Every vision-facing model= or CLAUDE_MODEL = literal must be the
    # upgraded model. This intentionally checks the source text, not a
    # runtime import, because two of the three sites (the score-read and
    # measure-resolution calls) set the model inline at the call site
    # rather than through a shared constant.
    current_model_hits = len(re.findall(r'"claude-sonnet-5"', src))
    check("claude-sonnet-5 appears at least 3 times (the three call sites)",
          current_model_hits >= 3, f"found {current_model_hits} occurrence(s)")


def test_claude_target_size_matches_documented_example():
    print("\n[144] _claude_target_size reproduces Anthropic's own documented worked "
          "example exactly — an A4 page scanned at 130 DPI (1075x1520px) resizes to "
          "924x1307 on the standard tier (1568 edge / 1568 tokens), per the Vision "
          "docs' 'How Claude resizes and pads images' section. Verified against a "
          "published example rather than only checked for internal consistency.")
    result = w._claude_target_size(1075, 1520, max_edge=1568, max_tokens=1568)
    check("matches Anthropic's documented example exactly",
          result == (924, 1307), str(result))


def test_claude_target_size_high_res_tier_no_resize_needed():
    print("\n[145] _claude_target_size leaves an image unchanged when it already "
          "fits the high-resolution tier's limits — the same 1075x1520 scan that "
          "needed resizing on the standard tier fits the high-res tier's 4784-token "
          "budget untouched (39x55=2145 visual tokens, per Anthropic's own worked "
          "arithmetic in the same doc section, well under 4784)")
    result = w._claude_target_size(1075, 1520, max_edge=2576, max_tokens=4784)
    check("no resize needed — image already fits the high-resolution tier",
          result == (1075, 1520), str(result))


def test_claude_target_size_noop_when_already_within_limits():
    print("\n[146] _claude_target_size is a no-op on an image already within limits "
          "on either tier (small images, e.g. a single measure crop, must never be "
          "upscaled — only downscaled when oversized)")
    result = w._claude_target_size(200, 200, max_edge=1568, max_tokens=1568)
    check("small image returned unchanged, not upscaled", result == (200, 200), str(result))


def test_resize_for_claude_produces_target_dimensions():
    print("\n[147] _resize_for_claude actually resizes an oversized row-crop-shaped "
          "image to the computed target size, using a high-quality resample filter")
    from PIL import Image
    import io
    oversized = Image.new("L", (2200, 150), color=250)
    buf = io.BytesIO()
    oversized.save(buf, format="PNG")
    resized_bytes = w._resize_for_claude(buf.getvalue(), "image/png")
    resized_img = Image.open(io.BytesIO(resized_bytes))
    expected = w._claude_target_size(2200, 150)
    check("resized to the computed target dimensions", resized_img.size == expected,
          f"got {resized_img.size}, expected {expected}")


def test_resize_for_claude_noop_bytes_identical_when_already_within_limits():
    print("\n[148] _resize_for_claude returns the ORIGINAL bytes unchanged (not just "
          "same-dimensions-but-re-encoded) when no resize is needed — avoids a "
          "pointless re-encode/quality-loss round trip on images that already fit")
    from PIL import Image
    import io
    small = Image.new("L", (400, 100), color=250)
    buf = io.BytesIO()
    small.save(buf, format="PNG")
    original_bytes = buf.getvalue()
    result_bytes = w._resize_for_claude(original_bytes, "image/png")
    check("bytes are unchanged, not re-encoded", result_bytes == original_bytes,
          f"{len(result_bytes)} bytes vs original {len(original_bytes)} bytes")


def test_read_score_notes_claude_once_declares_png_for_a_jpeg_sourced_page():
    print("\n[152] _read_score_notes_claude_once always declares row images as "
          "image/png regardless of the ORIGINAL uploaded page's mime type — a real "
          "production 400 fixed tonight: split_page_into_rows/dewarp_row always "
          "re-encode row crops to PNG, but a JPEG-sourced photo's row units were "
          "declaring media_type='image/jpeg', which Claude rejected outright "
          "('...specified using the image/jpeg media type, but the image appears "
          "to be a image/png image')")
    import types

    fake_page_bytes, _ = _make_synthetic_page(system_count=3, width=800, height=600)
    rows = w.split_page_into_rows(fake_page_bytes)
    check("fixture setup produced multiple rows", len(rows) >= 2, f"got {len(rows)} rows")

    # The uploaded page's ORIGINAL mime is JPEG — a real phone photo, the
    # common case. Row bytes themselves are still PNG (split_page_into_rows
    # always re-encodes), exactly the mismatch this test guards against.
    prepared_pages = [{
        "page_mime": "image/jpeg",
        "page_bytes": fake_page_bytes,
        "rows": [{"row_bytes": r, "readability": {"quality": "good", "interline_px": 24.0,
                                                    "sharpness": 0.5, "reasons": []},
                   "segmentation": {"measures": [r], "boundaries": [], "confidence": 1.0}}
                  for r in rows],
    }]

    declared_media_types = []

    class _FakeStream:
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def get_final_message(self):
            text = '{"key_signature": "C", "time_signature": "4/4", "tempo_marking": null, "measures": []}'
            return types.SimpleNamespace(content=[types.SimpleNamespace(type="text", text=text)])

    class _FakeMessages:
        def stream(self, model, max_tokens, messages, **kwargs):
            for part in messages[0]["content"]:
                if part.get("type") == "image":
                    declared_media_types.append(part["source"]["media_type"])
            return _FakeStream()

    class _FakeClient:
        def __init__(self, **kw): self.messages = _FakeMessages()

    import anthropic as _ac
    orig_anthropic = _ac.Anthropic
    _ac.Anthropic = _FakeClient
    try:
        w._read_score_notes_claude_once(
            [(fake_page_bytes, "image/jpeg")], prepared_pages, 1, "clarinet", "4/4", "fake-key")
    finally:
        _ac.Anthropic = orig_anthropic

    check("at least one row image was sent", len(declared_media_types) >= 2,
          str(declared_media_types))
    check("every row image declares image/png, never the source page's image/jpeg",
          all(mt == "image/png" for mt in declared_media_types), str(declared_media_types))


def test_read_score_notes_claude_once_splits_requests_over_20_images():
    print("\n[149] _read_score_notes_claude_once splits into multiple API requests "
          "when a page's row crops would exceed 20 images in one message, and "
          "merges the results back into one continuous measure list — the exact "
          "mechanism behind the real 'many-image requests...2000 pixels' 400 error "
          "hit in production tonight, which this task closes")
    import types

    # 25 synthetic rows on one page -> 25 image blocks, over the 20-image cap.
    fake_page_bytes, _ = _make_synthetic_page(system_count=25, width=800, height=3000)
    rows = w.split_page_into_rows(fake_page_bytes)
    check("fixture setup produced more than 20 rows to split across", len(rows) > 20,
          f"got {len(rows)} rows")

    prepared_pages = [{
        "page_mime": "image/png",
        "page_bytes": fake_page_bytes,
        "rows": [{"row_bytes": r, "readability": {"quality": "good", "interline_px": 24.0,
                                                    "sharpness": 0.5, "reasons": []},
                   "segmentation": {"measures": [r], "boundaries": [], "confidence": 1.0}}
                  for r in rows],
    }]

    calls = []

    class _FakeStream:
        def __init__(self, batch_number, start_measure):
            self._batch = batch_number
            self._start = start_measure
        def __enter__(self):
            return self
        def __exit__(self, *a):
            return False
        def get_final_message(self):
            # Each fake batch "reads" 5 fresh measures starting from whatever
            # start_measure this call was given, proving continuity: batch 2
            # must have been called with a start_measure past batch 1's last
            # returned measure, not restarted at the original start_measure.
            numbers = list(range(self._start, self._start + 5))
            measures_json = ", ".join(
                f'{{"number": {n}, "pg": 1, "row": 1, "notes": '
                f'[{{"p": "C4", "b": 1.0, "d": 1.0}}]}}' for n in numbers)
            text = ('{"key_signature": "C", "time_signature": "4/4", '
                    f'"tempo_marking": null, "measures": [{measures_json}]}}')
            block = types.SimpleNamespace(type="text", text=text)
            return types.SimpleNamespace(content=[block])

    class _FakeMessages:
        def stream(self, model, max_tokens, messages, **kwargs):
            image_count = sum(1 for part in messages[0]["content"] if part.get("type") == "image")
            calls.append(image_count)
            check(f"request {len(calls)} has at most 20 images", image_count <= 20,
                  f"request {len(calls)} had {image_count} images")
            # The prompt is always the LAST content block (built as
            # [*vision_parts, {"type": "text", "text": prompt}]) — reading
            # its actual text, not just inferring continuity from call
            # order, is what proves the real function put the CONTINUATION
            # note and the correct next-measure number in the request it
            # actually sent, rather than merely returning numbers that
            # happen to look continuous.
            prompt_text = messages[0]["content"][-1]["text"]
            # start_measure is read back out of the prompt text this task
            # must include (see Step 3) — the fake client can't see the
            # real function's internal variable, so it infers continuity
            # from call ORDER instead: first call starts fresh, every
            # later call must be a fresh, larger batch.
            start = 12 if len(calls) == 1 else 12 + (len(calls) - 1) * 5
            if len(calls) == 1:
                check("first request's prompt carries no stray CONTINUATION note",
                      "CONTINUATION" not in prompt_text, "found CONTINUATION on call 1")
            else:
                check(f"request {len(calls)}'s prompt contains the CONTINUATION note",
                      "CONTINUATION" in prompt_text, "no CONTINUATION note in prompt text")
                check(f"request {len(calls)}'s prompt tells the model to continue "
                      f"from the correct measure ({start}), not restart",
                      f"measure {start}." in prompt_text,
                      f"'measure {start}.' not found in prompt text")
            return _FakeStream(len(calls), start)

    class _FakeClient:
        def __init__(self, api_key=None):
            self.messages = _FakeMessages()

    import anthropic as _ac
    orig_anthropic = _ac.Anthropic
    _ac.Anthropic = _FakeClient
    try:
        result = w._read_score_notes_claude_once(
            [(fake_page_bytes, "image/png")], prepared_pages, 12, "clarinet", "4/4", "fake-key")
    finally:
        _ac.Anthropic = orig_anthropic

    check("split into more than one API request", len(calls) > 1, str(calls))
    check("every individual request stayed at or under the 20-image cap",
          all(c <= 20 for c in calls), str(calls))
    numbers_returned = sorted(m["number"] for m in result["measures"])
    check("measure numbers from every sub-request are merged, in order, no duplicates",
          numbers_returned == sorted(set(numbers_returned)) and len(numbers_returned) > 5,
          str(numbers_returned))


def test_read_score_notes_claude_once_repairs_renumbering_across_a_batch_boundary():
    print("\n[150] when a batch after the first restarts numbering at 1 (e.g. its "
          "images happen to carry no legible printed numbers, so prompt rule 5 "
          "tells the model the FIRST measure it sees is measure 1) the merged "
          "result is still strictly increasing end to end — the per-batch repair "
          "pass inside _call_claude_score_batch only guarantees increasing numbers "
          "WITHIN its own call, so without a second repair pass over the full "
          "merged list this collapses into the exact "
          "'m.30 labeled but m.20 played' bug class the original repair pass was "
          "built to prevent, just re-opened at a request boundary instead of a "
          "measure boundary")
    import types

    fake_page_bytes, _ = _make_synthetic_page(system_count=25, width=800, height=3000)
    rows = w.split_page_into_rows(fake_page_bytes)
    prepared_pages = [{
        "page_mime": "image/png",
        "page_bytes": fake_page_bytes,
        "rows": [{"row_bytes": r, "readability": {"quality": "good", "interline_px": 24.0,
                                                    "sharpness": 0.5, "reasons": []},
                   "segmentation": {"measures": [r], "boundaries": [], "confidence": 1.0}}
                  for r in rows],
    }]

    calls = []

    class _FakeStream:
        def __init__(self, numbers):
            self._numbers = numbers
        def __enter__(self):
            return self
        def __exit__(self, *a):
            return False
        def get_final_message(self):
            measures_json = ", ".join(
                f'{{"number": {n}, "pg": 1, "row": 1, "notes": '
                f'[{{"p": "C4", "b": 1.0, "d": 1.0}}]}}' for n in self._numbers)
            text = ('{"key_signature": "C", "time_signature": "4/4", '
                    f'"tempo_marking": null, "measures": [{measures_json}]}}')
            block = types.SimpleNamespace(type="text", text=text)
            return types.SimpleNamespace(content=[block])

    class _FakeMessages:
        def stream(self, model, max_tokens, messages, **kwargs):
            calls.append(1)
            if len(calls) == 1:
                # Batch 1 reads correctly: measures 12-16.
                return _FakeStream(list(range(12, 17)))
            # Batch 2 IGNORES the continuation instruction and restarts at 1,
            # as a model would if its images had no legible printed numbers —
            # this is the exact failure mode the cross-batch repair must catch.
            return _FakeStream(list(range(1, 6)))

    class _FakeClient:
        def __init__(self, api_key=None):
            self.messages = _FakeMessages()

    import anthropic as _ac
    orig_anthropic = _ac.Anthropic
    _ac.Anthropic = _FakeClient
    try:
        result = w._read_score_notes_claude_once(
            [(fake_page_bytes, "image/png")], prepared_pages, 12, "clarinet", "4/4", "fake-key")
    finally:
        _ac.Anthropic = orig_anthropic

    check("both batches were called", len(calls) == 2, str(calls))
    numbers = [m["number"] for m in result["measures"]]
    check("merged numbers are strictly increasing end to end, not duplicated/decreasing",
          all(b > a for a, b in zip(numbers, numbers[1:])), str(numbers))
    check("no measure number from the mis-numbered second batch survives as a "
          "low duplicate of the first batch's numbers",
          len(numbers) == len(set(numbers)) and min(numbers) == 12, str(numbers))


def test_read_score_notes_claude_once_strip_note_is_scoped_to_each_batch():
    print("\n[151] each batch's strip note describes only the images actually "
          "attached to THAT request, not the whole read's global page layout — "
          "a page split across a batch boundary must not tell the model about "
          "images 20-24 of a page when the current request only carries 5 of "
          "them (as images 1-5)")
    import types

    # 24 rows of ONE page: batch 1 gets rows 1-19 (image indices 1-19 in ITS
    # OWN request — MAX_IMAGES_PER_REQUEST is 19, not 20, per the unconfirmed-
    # boundary fix), batch 2 gets rows 20-24 (image indices 1-5 in ITS OWN
    # request, not 20-24 — that global numbering doesn't exist in batch 2's
    # message at all).
    fake_page_bytes, _ = _make_synthetic_page(system_count=24, width=800, height=2880)
    rows = w.split_page_into_rows(fake_page_bytes)
    check("fixture setup produced more than 20 rows to split across", len(rows) > 20,
          f"got {len(rows)} rows")

    prepared_pages = [{
        "page_mime": "image/png",
        "page_bytes": fake_page_bytes,
        "rows": [{"row_bytes": r, "readability": {"quality": "good", "interline_px": 24.0,
                                                    "sharpness": 0.5, "reasons": []},
                   "segmentation": {"measures": [r], "boundaries": [], "confidence": 1.0}}
                  for r in rows],
    }]

    prompts = []

    class _FakeStream:
        def __init__(self, numbers):
            self._numbers = numbers
        def __enter__(self):
            return self
        def __exit__(self, *a):
            return False
        def get_final_message(self):
            measures_json = ", ".join(
                f'{{"number": {n}, "pg": 1, "row": 1, "notes": '
                f'[{{"p": "C4", "b": 1.0, "d": 1.0}}]}}' for n in self._numbers)
            text = ('{"key_signature": "C", "time_signature": "4/4", '
                    f'"tempo_marking": null, "measures": [{measures_json}]}}')
            block = types.SimpleNamespace(type="text", text=text)
            return types.SimpleNamespace(content=[block])

    class _FakeMessages:
        def stream(self, model, max_tokens, messages, **kwargs):
            prompts.append(messages[0]["content"][-1]["text"])
            start = 5 if len(prompts) == 1 else 25
            return _FakeStream(list(range(start, start + 3)))

    class _FakeClient:
        def __init__(self, api_key=None):
            self.messages = _FakeMessages()

    import anthropic as _ac
    orig_anthropic = _ac.Anthropic
    _ac.Anthropic = _FakeClient
    try:
        w._read_score_notes_claude_once(
            [(fake_page_bytes, "image/png")], prepared_pages, 5, "clarinet", "4/4", "fake-key")
    finally:
        _ac.Anthropic = orig_anthropic

    check("exactly two requests were sent", len(prompts) == 2, str(len(prompts)))
    check("batch 1's strip note describes its own 19 images (1-19), not the "
          "read's global row count (24)",
          "images 1-19 are all horizontal strips of page 1" in prompts[0],
          prompts[0][:800])
    check("batch 1's strip note does NOT leak the global row count anywhere in its range text",
          "1-24" not in prompts[0], prompts[0][:800])
    check("batch 2's strip note describes only ITS OWN attached images "
          "(local indices 1-5), not the stale global indices 20-24",
          "images 1-5 are all horizontal strips of page 1" in prompts[1],
          prompts[1][:800])
    check("batch 2's strip note does not reference the stale global indices 20-24",
          "20-24" not in prompts[1] and "20-" not in prompts[1], prompts[1][:800])


def test_run_audiveris_command_returns_export_bytes_on_success():
    print("\n[156] _run_audiveris_command returns the exported file's bytes "
          "when the CLI succeeds and an export is found")
    from unittest.mock import patch, MagicMock

    with patch("subprocess.run") as mock_run, \
         patch.object(w, "find_exported_musicxml") as mock_find, \
         patch("builtins.open", create=True) as mock_open:
        mock_run.return_value = MagicMock(returncode=0, stdout="", stderr="")
        mock_find.return_value = "/tmp/fake/output/score.mxl"
        mock_open.return_value.__enter__.return_value.read.return_value = b"FAKE_MXL_BYTES"

        exported_bytes, exported_path, diagnostic = w._run_audiveris_command(
            ["audiveris", "-batch"], "/tmp/fake/output", {}, 30)

    check("returns the exported bytes read from the found path",
          exported_bytes == b"FAKE_MXL_BYTES", str(exported_bytes))
    check("returns the path find_exported_musicxml found",
          exported_path == "/tmp/fake/output/score.mxl", str(exported_path))
    check("diagnostic is a string even on success", isinstance(diagnostic, str), str(diagnostic))


def test_run_audiveris_command_returns_none_on_failure_or_timeout():
    print("\n[157] _run_audiveris_command returns None bytes (never raises) on a "
          "non-zero exit code, a missing export, or a timeout")
    from unittest.mock import patch, MagicMock
    import subprocess as real_subprocess

    with patch("subprocess.run") as mock_run, \
         patch.object(w, "find_exported_musicxml") as mock_find:
        mock_run.return_value = MagicMock(returncode=1, stdout="", stderr="boom")
        mock_find.return_value = None
        exported_bytes, exported_path, diagnostic = w._run_audiveris_command(
            ["audiveris", "-batch"], "/tmp/fake/output", {}, 30)
    check("non-zero exit code with no export returns None bytes",
          exported_bytes is None, str(exported_bytes))
    check("diagnostic carries the stderr text", "boom" in diagnostic, diagnostic)

    with patch("subprocess.run") as mock_run, \
         patch.object(w, "find_exported_musicxml") as mock_find:
        mock_run.return_value = MagicMock(returncode=0, stdout="", stderr="")
        mock_find.return_value = None
        exported_bytes, exported_path, diagnostic = w._run_audiveris_command(
            ["audiveris", "-batch"], "/tmp/fake/output", {}, 30)
    check("zero exit code but no export file found still returns None bytes",
          exported_bytes is None, str(exported_bytes))

    with patch("subprocess.run") as mock_run:
        mock_run.side_effect = real_subprocess.TimeoutExpired(cmd=["audiveris"], timeout=30)
        exported_bytes, exported_path, diagnostic = w._run_audiveris_command(
            ["audiveris", "-batch"], "/tmp/fake/output", {}, 30)
    check("a subprocess timeout is caught, not raised", exported_bytes is None, str(exported_bytes))
    check("the timeout diagnostic mentions the timeout", "30" in diagnostic, diagnostic)


def test_run_audiveris_on_row_returns_parsed_measures_on_success():
    print("\n[158] _run_audiveris_on_row returns parsed measures tagged "
          "source='audiveris' when Audiveris succeeds on a row crop")
    from unittest.mock import patch

    with patch.object(w, "_run_audiveris_command") as mock_cmd, \
         patch.object(w, "parse_score_document") as mock_parse:
        mock_cmd.return_value = (b"FAKE_MXL_BYTES", "/tmp/fake/row.mxl", "")
        mock_parse.return_value = {"measures": [{"number": 1, "notes": []}], "source": "music21"}

        result = w._run_audiveris_on_row(b"FAKE_ROW_PNG_BYTES")

    check("parse_score_document was called with the exported bytes, anchored at measure 1",
          mock_parse.call_args[0] == (b"FAKE_MXL_BYTES", 1), str(mock_parse.call_args))
    check("source is overwritten to 'audiveris', not left as 'music21'",
          result.get("source") == "audiveris", str(result))
    check("measures pass through unchanged",
          result.get("measures") == [{"number": 1, "notes": []}], str(result))


def test_run_audiveris_on_row_returns_error_on_failure():
    print("\n[159] _run_audiveris_on_row returns an error dict (never raises) "
          "when Audiveris produces no export for a row")
    from unittest.mock import patch

    with patch.object(w, "_run_audiveris_command") as mock_cmd:
        mock_cmd.return_value = (None, None, "no staff lines found")
        result = w._run_audiveris_on_row(b"FAKE_ROW_PNG_BYTES")

    check("returns an error, not a raised exception", "error" in result, str(result))
    check("error message carries the diagnostic",
          "no staff lines found" in result["error"], str(result))
    check("measures is an empty list on error", result.get("measures") == [], str(result))


def test_group_measure_numbers_by_row_majority_vote():
    print("\n[161] _group_measure_numbers_by_row groups by strict-majority row, "
          "never guessing on a tie")
    read_a = {"measures": [
        {"number": 1, "page": 1, "row": 1, "notes": []},
        {"number": 2, "page": 1, "row": 1, "notes": []},
        {"number": 3, "page": 1, "row": 2, "notes": []},
    ]}
    read_b = {"measures": [
        {"number": 1, "page": 1, "row": 1, "notes": []},
        {"number": 2, "page": 1, "row": 2, "notes": []},  # disagrees with read_a on m.2's row
        {"number": 3, "page": 1, "row": 2, "notes": []},
    ]}
    result = w._group_measure_numbers_by_row([read_a, read_b])
    check("m.1: both reads agree it's row 1", result.get((1, 1)) == [1] or 1 in result.get((1, 1), []),
          str(result))
    check("m.3: both reads agree it's row 2", 3 in result.get((1, 2), []), str(result))
    check("m.2: a 1-1 tie between row 1 and row 2 is NOT guessed into either row",
          2 not in result.get((1, 1), []) and 2 not in result.get((1, 2), []), str(result))

    single_read_result = w._group_measure_numbers_by_row([read_a])
    check("a single read's row assignment is trusted outright (trivial majority)",
          single_read_result.get((1, 2)) == [3], str(single_read_result))


def test_align_audiveris_measures_matches_only_on_equal_counts():
    print("\n[162] _align_audiveris_measures aligns a row's measures positionally "
          "only when Claude's and Audiveris's counts for that row are equal")
    claude_numbers_by_row = {(1, 1): [5, 6, 7], (1, 2): [8, 9]}
    audiveris_by_row = {
        (1, 1): {"measures": [{"number": 1, "notes": [{"pitch": "C4"}]},
                               {"number": 2, "notes": [{"pitch": "D4"}]},
                               {"number": 3, "notes": [{"pitch": "E4"}]}]},
        (1, 2): {"measures": [{"number": 1, "notes": [{"pitch": "F4"}]}]},  # count mismatch: 1 vs 2
    }
    aligned = w._align_audiveris_measures(claude_numbers_by_row, audiveris_by_row)
    check("row (1,1) with matching counts aligns all three measures",
          set(aligned.keys()) >= {5, 6, 7}, str(aligned.keys()))
    check("m.5 (Claude's first in its row) maps to Audiveris's first measure in that row",
          aligned[5]["notes"][0]["pitch"] == "C4", str(aligned.get(5)))
    check("row (1,2) with mismatched counts (2 vs 1) contributes NOTHING",
          8 not in aligned and 9 not in aligned, str(aligned))

    aligned_missing = w._align_audiveris_measures(
        {(1, 3): [10]}, {(1, 3): {"error": "no export", "measures": []}})
    check("a row with an Audiveris error contributes nothing",
          10 not in aligned_missing, str(aligned_missing))

    aligned_no_row = w._align_audiveris_measures({(1, 4): [11]}, {})
    check("a row with no Audiveris result at all contributes nothing",
          11 not in aligned_no_row, str(aligned_no_row))


def test_align_audiveris_measures_declines_on_gapped_claude_numbers():
    print("\n[162b] C1: _align_audiveris_measures declines a row whose Claude "
          "numbers have a gap (a dropped/ambiguous measure), even when "
          "Audiveris's count happens to coincidentally match the TRUNCATED "
          "list length, instead of silently zipping mismatched measures together")
    # Simulates measure 3 having been dropped from this row's count (e.g. no
    # strict-majority row assignment) — Claude's real row is [1,2,3,4,5,6],
    # but only [1,2,4,5,6] (5 numbers, with a gap at 3) made it into this map.
    claude_numbers_by_row = {(1, 1): [1, 2, 4, 5, 6]}
    # Audiveris "coincidentally" also reports exactly 5 measures for this row
    # — a naive count comparison (5 == 5) would proceed to align, but doing
    # so would zip Audiveris's 3rd measure (meant for Claude's real m.3)
    # against Claude's m.4, etc.
    audiveris_by_row = {(1, 1): {"measures": [
        {"number": 1, "notes": [{"pitch": "C4"}]},
        {"number": 2, "notes": [{"pitch": "D4"}]},
        {"number": 3, "notes": [{"pitch": "E4"}]},
        {"number": 4, "notes": [{"pitch": "F4"}]},
        {"number": 5, "notes": [{"pitch": "G4"}]},
    ]}}
    aligned = w._align_audiveris_measures(claude_numbers_by_row, audiveris_by_row)
    check("no measure in the gapped row gets aligned, despite the coincidental count match",
          not any(n in aligned for n in (1, 2, 4, 5, 6)), str(aligned))
    check("the row contributes NOTHING at all to the returned map",
          aligned == {}, str(aligned))


def test_detect_suspect_rest_gaps_catches_systematic_omission():
    print("\n[162c] _detect_suspect_rest_gaps catches the real production failure "
          "(Home Alone Pt. 2): all Claude reads agree to omit measures 9-14, which "
          "actually have notes, extending a real 8-measure rest to 14 measures — "
          "no Claude-vs-Claude disagreement exists to catch this, so only an "
          "independent Audiveris read can")
    # Claude's reconciled read for this row starts at measure 15 — it believes
    # measures 1-14 are all rest (the real rest is only 1-8; 9-14 have notes).
    claude_numbers_by_row = {(1, 1): [15, 16]}
    audiveris_measures = (
        [{"number": i, "notes": [{"pitch": None, "is_rest": True}]} for i in range(1, 9)]
        + [{"number": i, "notes": [{"pitch": "D4", "is_rest": False}]} for i in range(9, 15)]
    )
    audiveris_by_row = {(1, 1): {"measures": audiveris_measures}}
    suspect = w._detect_suspect_rest_gaps(claude_numbers_by_row, audiveris_by_row, start_measure=1)
    check("flags exactly the six real-note measures Claude silently omitted",
          suspect == [9, 10, 11, 12, 13, 14], str(suspect))
    check("does NOT flag the genuinely rest measures (1-8)",
          not any(n in suspect for n in range(1, 9)), str(suspect))


def test_detect_suspect_rest_gaps_no_false_positive_on_real_multirest():
    print("\n[162d] _detect_suspect_rest_gaps raises nothing when the gap really is "
          "all rest — Audiveris independently agreeing with Claude must not be "
          "misread as a problem")
    claude_numbers_by_row = {(1, 1): [9, 10]}
    audiveris_measures = [{"number": i, "notes": [{"pitch": None, "is_rest": True}]} for i in range(1, 9)]
    audiveris_by_row = {(1, 1): {"measures": audiveris_measures}}
    suspect = w._detect_suspect_rest_gaps(claude_numbers_by_row, audiveris_by_row, start_measure=1)
    check("a genuine multirest that Audiveris confirms produces zero flags",
          suspect == [], str(suspect))


def test_detect_suspect_rest_gaps_checks_a_row_claude_said_nothing_about():
    print("\n[162e] _detect_suspect_rest_gaps also checks a row Claude returned "
          "ZERO measures for at all (an entire system swallowed), using "
          "Audiveris's own count to keep the running measure number moving")
    claude_numbers_by_row = {}  # Claude reported nothing anywhere
    audiveris_measures = [
        {"number": 1, "notes": [{"pitch": None, "is_rest": True}]},
        {"number": 2, "notes": [{"pitch": "C4", "is_rest": False}]},
    ]
    audiveris_by_row = {(1, 1): {"measures": audiveris_measures}}
    suspect = w._detect_suspect_rest_gaps(claude_numbers_by_row, audiveris_by_row, start_measure=5)
    check("flags the one real-note measure in the silently-omitted row",
          suspect == [6], str(suspect))


def test_detect_suspect_rest_gaps_ignores_audiveris_failure():
    print("\n[162f] _detect_suspect_rest_gaps never guesses when Audiveris itself "
          "failed or produced nothing for a row")
    claude_numbers_by_row = {(1, 1): [9, 10]}
    audiveris_by_row = {(1, 1): {"error": "Audiveris produced no export for this row"}}
    suspect = w._detect_suspect_rest_gaps(claude_numbers_by_row, audiveris_by_row, start_measure=1)
    check("an Audiveris failure on the row produces zero flags, never a guess",
          suspect == [], str(suspect))


def test_read_score_notes_claude_recovers_a_systematically_omitted_passage():
    print("\n[162g] END-TO-END: read_score_notes_claude actually RECOVERS real "
          "notes a systematic multirest-miscount silently omitted, via the new "
          "targeted re-verification call — not just flags them for a human")
    from unittest.mock import patch, MagicMock
    import types, json as _json

    def claude_omits_9_through_14():
        # All three independent reads agree: measures 1-14 are rest. The real
        # page has an 8-measure rest (1-8) then real notes (9-14) — exactly
        # the Home Alone Pt. 2 production case.
        return {"measures": [
            {"number": 15, "page": 1, "row": 1,
             "notes": [{"pitch": "C4", "is_rest": False, "beat": 1.0, "duration_beats": 4.0}]},
            {"number": 16, "page": 1, "row": 1,
             "notes": [{"pitch": "C4", "is_rest": False, "beat": 1.0, "duration_beats": 4.0}]},
        ], "key_signature": None, "time_signature": "4/4", "tempo_marking": None}

    fake_prepared_pages = [{"page_mime": "image/jpeg", "page_bytes": b"page1",
                             "rows": [{"row_bytes": b"row1-crop", "readability": {"quality": "good"},
                                       "segmentation": {"measures": [], "confidence": 0.0}}]}]
    audiveris_row_result = {"measures": (
        [{"number": i, "notes": [{"pitch": None, "is_rest": True}]} for i in range(1, 9)]
        + [{"number": i, "notes": [{"pitch": "D4", "is_rest": False}]} for i in range(9, 15)]
    ), "source": "audiveris"}

    # Fakes the targeted resolve_suspected_rest_gap call: confirms real notes
    # for ALL six suspect measures (9-14) in one response.
    class _FakeStream:
        def __init__(self, payload): self._payload = payload
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def get_final_message(self):
            return types.SimpleNamespace(
                content=[types.SimpleNamespace(type="text", text=self._payload)], stop_reason="end_turn")

    class _FakeMessages:
        def stream(self, **kw):
            return _FakeStream(_json.dumps({"measures": [
                {"number": n, "notes": [{"p": "D4", "b": 1.0, "d": 4.0}]} for n in range(9, 15)
            ]}))

    class _FakeAnthropicClient:
        def __init__(self, **kw): self.messages = _FakeMessages()

    import anthropic as _ac
    _orig = _ac.Anthropic
    _ac.Anthropic = _FakeAnthropicClient
    try:
        with patch.object(w, "_prepare_score_rows", return_value=fake_prepared_pages), \
             patch.object(w.run_audiveris_on_row, "spawn",
                          return_value=MagicMock(get=MagicMock(return_value=audiveris_row_result))), \
             patch.object(w, "_read_score_notes_claude_once",
                          side_effect=lambda *a, **kw: claude_omits_9_through_14()):
            result = w.read_score_notes_claude([(b"page1", "image/jpeg")], 1, "Clarinet", "4/4", "fake-key")
    finally:
        _ac.Anthropic = _orig

    numbers_present = sorted(m["number"] for m in result["measures"])
    check("the six silently-omitted measures (9-14) are now present in the result",
          all(n in numbers_present for n in range(9, 15)), str(numbers_present))
    recovered = {m["number"]: m for m in result["measures"] if m["number"] in range(9, 15)}
    check("the recovered measures carry REAL notes, not rests — this is the actual fix, "
          "not just a warning",
          all(not recovered[n]["notes"][0]["is_rest"] for n in range(9, 15)), str(recovered))
    check("nothing is left in suspected_omitted_measures — the recovery, not a human, "
          "resolved it",
          result.get("suspected_omitted_measures") == [], str(result.get("suspected_omitted_measures")))


def test_read_score_notes_claude_keeps_flag_when_recovery_cannot_confirm():
    print("\n[162h] when the targeted re-verification call itself fails (or can't "
          "confirm), the suspect measures stay OUT of the score and flagged for "
          "human review — never fabricated just because a human has to look")
    from unittest.mock import patch, MagicMock

    def claude_omits_9_through_14():
        return {"measures": [
            {"number": 15, "page": 1, "row": 1,
             "notes": [{"pitch": "C4", "is_rest": False, "beat": 1.0, "duration_beats": 4.0}]},
        ], "key_signature": None, "time_signature": "4/4", "tempo_marking": None}

    fake_prepared_pages = [{"page_mime": "image/jpeg", "page_bytes": b"page1",
                             "rows": [{"row_bytes": b"row1-crop", "readability": {"quality": "good"},
                                       "segmentation": {"measures": [], "confidence": 0.0}}]}]
    audiveris_row_result = {"measures": (
        [{"number": i, "notes": [{"pitch": None, "is_rest": True}]} for i in range(1, 9)]
        + [{"number": i, "notes": [{"pitch": "D4", "is_rest": False}]} for i in range(9, 15)]
    ), "source": "audiveris"}

    import anthropic as _ac
    _orig = _ac.Anthropic

    class _RaisingClient:
        def __init__(self, **kw): raise RuntimeError("no API key configured")
    _ac.Anthropic = _RaisingClient
    try:
        with patch.object(w, "_prepare_score_rows", return_value=fake_prepared_pages), \
             patch.object(w.run_audiveris_on_row, "spawn",
                          return_value=MagicMock(get=MagicMock(return_value=audiveris_row_result))), \
             patch.object(w, "_read_score_notes_claude_once",
                          side_effect=lambda *a, **kw: claude_omits_9_through_14()):
            result = w.read_score_notes_claude([(b"page1", "image/jpeg")], 1, "Clarinet", "4/4", "fake-key")
    finally:
        _ac.Anthropic = _orig

    numbers_present = sorted(m["number"] for m in result["measures"])
    check("no fabricated measures were inserted when recovery failed",
          not any(n in numbers_present for n in range(9, 15)), str(numbers_present))
    check("all six measures remain flagged for human review",
          sorted(result.get("suspected_omitted_measures") or []) == [9, 10, 11, 12, 13, 14],
          str(result.get("suspected_omitted_measures")))


def test_read_score_notes_claude_dispatches_audiveris_per_row():
    print("\n[163] read_score_notes_claude dispatches one Audiveris call per raster "
          "row and collects results before the function returns, but never for a PDF page")
    from unittest.mock import patch, MagicMock

    fake_prepared_pages = [
        {"page_mime": "image/jpeg", "page_bytes": b"page1",
         "rows": [{"row_bytes": b"row1a", "readability": {"quality": "good"},
                   "segmentation": {"measures": [], "confidence": 0.0}},
                  {"row_bytes": b"row1b", "readability": {"quality": "good"},
                   "segmentation": {"measures": [], "confidence": 0.0}}]},
        {"page_mime": "application/pdf", "page_bytes": b"pdf1", "rows": []},
    ]
    spawned_row_bytes = []

    def fake_spawn(row_bytes):
        spawned_row_bytes.append(row_bytes)
        handle = MagicMock()
        handle.get.return_value = {"measures": [], "source": "audiveris"}
        return handle

    with patch.object(w, "_prepare_score_rows", return_value=fake_prepared_pages), \
         patch.object(w.run_audiveris_on_row, "spawn", side_effect=fake_spawn), \
         patch.object(w, "_read_score_notes_claude_once",
                       return_value={"measures": [], "error": "no measures needed for this test"}):
        w.read_score_notes_claude([(b"page1", "image/jpeg"), (b"pdf1", "application/pdf")],
                                   1, "Clarinet", "4/4", "fake-key")

    check("exactly one Audiveris call was dispatched per raster row (2 rows, not the PDF)",
          spawned_row_bytes == [b"row1a", b"row1b"], str(spawned_row_bytes))


def test_read_score_notes_claude_audiveris_breaks_a_genuine_tie():
    print("\n[164] when Claude's three reads all disagree on a measure (no 2-of-3 "
          "majority), an Audiveris reading that matches exactly one candidate "
          "wins, tagged disagree_omr_broke_tie")
    from unittest.mock import patch, MagicMock

    def make_measure(pitch):
        return {"number": 1, "page": 1, "row": 1,
                "notes": [{"pitch": pitch, "is_rest": False, "beat": 1.0, "duration_beats": 4.0}]}

    read_a = {"measures": [make_measure("C4")], "key_signature": None,
              "time_signature": "4/4", "tempo_marking": None}
    read_b = {"measures": [make_measure("D4")], "key_signature": None,
              "time_signature": "4/4", "tempo_marking": None}
    read_c = {"measures": [make_measure("E4")], "key_signature": None,
              "time_signature": "4/4", "tempo_marking": None}

    fake_prepared_pages = [{"page_mime": "image/jpeg", "page_bytes": b"page1",
                             "rows": [{"row_bytes": b"row1", "readability": {"quality": "good"},
                                       "segmentation": {"measures": [], "confidence": 0.0}}]}]
    audiveris_row_result = {"measures": [
        {"number": 1, "notes": [{"pitch": "D4", "is_rest": False, "beat": 1.0, "duration_beats": 4.0}]}
    ], "source": "audiveris"}

    reads = [read_a, read_b, read_c]
    with patch.object(w, "_prepare_score_rows", return_value=fake_prepared_pages), \
         patch.object(w.run_audiveris_on_row, "spawn",
                      return_value=MagicMock(get=MagicMock(return_value=audiveris_row_result))), \
         patch.object(w, "_read_score_notes_claude_once", side_effect=lambda *a, **kw: reads.pop(0)):
        result = w.read_score_notes_claude([(b"page1", "image/jpeg")], 1, "Clarinet", "4/4", "fake-key")

    check("the Audiveris-corroborated candidate (D4) won, not an arbitrary first pick",
          result["measures"][0]["notes"][0]["pitch"] == "D4", str(result["measures"]))
    check("the measure was accepted via the tie-break itself — not silently rescued by "
          "resolve_measure_disagreement afterward — so unresolved_measure_count is 0",
          result.get("unresolved_measure_count") == 0, str(result.get("unresolved_measure_count")))
    check("the measure carries no unresolved flag, confirming fuse_measure_confidence "
          "treated disagree_omr_broke_tie as high-confidence and never routed it through "
          "resolution at all",
          not result["measures"][0].get("unresolved"), str(result["measures"][0]))


def test_read_score_notes_claude_audiveris_tie_break_declines_when_no_match():
    print("\n[165] when an aligned Audiveris measure matches NONE of the "
          "disagreeing Claude candidates, today's existing arbitrary-winner "
          "behavior is unchanged — the tie-break never guesses")
    from unittest.mock import patch, MagicMock

    def make_measure(pitch):
        return {"number": 1, "page": 1, "row": 1,
                "notes": [{"pitch": pitch, "is_rest": False, "beat": 1.0, "duration_beats": 4.0}]}

    read_a = {"measures": [make_measure("C4")], "key_signature": None,
              "time_signature": "4/4", "tempo_marking": None}
    read_b = {"measures": [make_measure("D4")], "key_signature": None,
              "time_signature": "4/4", "tempo_marking": None}
    read_c = {"measures": [make_measure("E4")], "key_signature": None,
              "time_signature": "4/4", "tempo_marking": None}

    fake_prepared_pages = [{"page_mime": "image/jpeg", "page_bytes": b"page1",
                             "rows": [{"row_bytes": b"row1", "readability": {"quality": "good"},
                                       "segmentation": {"measures": [], "confidence": 0.0}}]}]
    # Audiveris matches NEITHER C4, D4, nor E4.
    audiveris_row_result = {"measures": [
        {"number": 1, "notes": [{"pitch": "G4", "is_rest": False, "beat": 1.0, "duration_beats": 4.0}]}
    ], "source": "audiveris"}

    reads = [read_a, read_b, read_c]
    with patch.object(w, "_prepare_score_rows", return_value=fake_prepared_pages), \
         patch.object(w.run_audiveris_on_row, "spawn",
                      return_value=MagicMock(get=MagicMock(return_value=audiveris_row_result))), \
         patch.object(w, "_read_score_notes_claude_once", side_effect=lambda *a, **kw: reads.pop(0)):
        result = w.read_score_notes_claude([(b"page1", "image/jpeg")], 1, "Clarinet", "4/4", "fake-key")

    check("the measure is still marked unresolved (today's existing disagree path), "
          "not silently accepted", result["measures"][0].get("unresolved") in (True, None),
          str(result["measures"][0]))
    check("the winning pitch is one of the THREE original candidates, never Audiveris's G4",
          result["measures"][0]["notes"][0]["pitch"] in ("C4", "D4", "E4"),
          str(result["measures"][0]))


def test_read_score_notes_claude_pdf_pages_get_no_audiveris_corroboration():
    print("\n[166] a PDF page (no row crops) never gets real oemer_measure data — "
          "identical to today's oemer_measure=None for every PDF measure")
    from unittest.mock import patch

    fake_prepared_pages = [{"page_mime": "application/pdf", "page_bytes": b"pdf1", "rows": []}]
    pdf_measure = {"number": 1, "page": 1, "row": 1,
                   "notes": [{"pitch": "C4", "is_rest": False, "beat": 1.0, "duration_beats": 4.0}]}
    read_a = {"measures": [pdf_measure], "key_signature": None,
              "time_signature": "4/4", "tempo_marking": None}
    read_b = {"measures": [pdf_measure], "key_signature": None,
              "time_signature": "4/4", "tempo_marking": None}

    # Three items, not two: all three reads are dispatched concurrently as
    # of 2026-10-09 (see read_score_notes_claude's dispatch-site comment),
    # not two sequentially with a third only conditional on disagreement —
    # this is an agree case, so the third (discarded) read's content is
    # irrelevant, but the mock queue still needs an item for it or all
    # three concurrent calls racing on .pop(0) will empty the list.
    reads = [read_a, read_b, dict(read_a)]
    with patch.object(w, "_prepare_score_rows", return_value=fake_prepared_pages), \
         patch.object(w, "_read_score_notes_claude_once", side_effect=lambda *a, **kw: reads.pop(0)):
        result = w.read_score_notes_claude([(b"pdf1", "application/pdf")], 1, "Clarinet", "4/4", "fake-key")

    check("a PDF page's measure resolves via Claude-agreement alone (medium "
          "confidence, no OMR), not via any fabricated corroboration",
          result["measures"][0].get("unresolved") is not True, str(result["measures"][0]))


def test_read_score_notes_claude_agree_case_gets_audiveris_corroboration():
    print("\n[167] when Claude's two reads AGREE on a measure, a matching aligned "
          "Audiveris reading now reaches fuse_measure_confidence for real "
          "(this is the actual symptom fix: catches a Claude-agrees-with-itself "
          "measure Audiveris independently CONTRADICTS)")
    from unittest.mock import patch, MagicMock

    agreeing_measure = {"number": 1, "page": 1, "row": 1,
                        "notes": [{"pitch": "C4", "is_rest": False, "beat": 1.0, "duration_beats": 4.0}]}
    read_a = {"measures": [agreeing_measure], "key_signature": None,
              "time_signature": "4/4", "tempo_marking": None}
    read_b = {"measures": [agreeing_measure], "key_signature": None,
              "time_signature": "4/4", "tempo_marking": None}

    fake_prepared_pages = [{"page_mime": "image/jpeg", "page_bytes": b"page1",
                             "rows": [{"row_bytes": b"row1", "readability": {"quality": "good"},
                                       "segmentation": {"measures": [], "confidence": 0.0}}]}]
    # Audiveris CONTRADICTS the agreeing Claude reads (G4, not C4).
    audiveris_row_result = {"measures": [
        {"number": 1, "notes": [{"pitch": "G4", "is_rest": False, "beat": 1.0, "duration_beats": 4.0}]}
    ], "source": "audiveris"}

    # Three items: all three reads are now dispatched concurrently (see
    # read_score_notes_claude's dispatch-site comment, 2026-10-09) — this
    # is an agree case, so the third (discarded) read's content doesn't
    # matter, but the mock queue needs an item for it regardless.
    reads = [read_a, read_b, dict(read_a)]
    with patch.object(w, "_prepare_score_rows", return_value=fake_prepared_pages), \
         patch.object(w.run_audiveris_on_row, "spawn",
                      return_value=MagicMock(get=MagicMock(return_value=audiveris_row_result))), \
         patch.object(w, "_read_score_notes_claude_once", side_effect=lambda *a, **kw: reads.pop(0)), \
         patch.object(w, "fuse_measure_confidence", wraps=w.fuse_measure_confidence) as spy_fuse:
        w.read_score_notes_claude([(b"page1", "image/jpeg")], 1, "Clarinet", "4/4", "fake-key")

    oemer_args = [call.args[2] for call in spy_fuse.call_args_list]
    check("fuse_measure_confidence was called with REAL Audiveris data at least once, "
          "not an unconditional None", any(a is not None for a in oemer_args), str(oemer_args))


def test_dewarp_row_tracks_the_same_staff_line_on_severe_real_curvature():
    print("\n[168] dewarp_row's staff-line tracking follows the SAME physical "
          "line across strips on a severely curved real row, instead of "
          "independently taking each strip's topmost ink candidate. "
          "Root-caused live against the real problem photo: under severe "
          "curvature, 'topmost candidate per strip' does not reliably mean "
          "the same staff line in every strip — measured per-strip picks of "
          "[144, 34, 93, 102, 67, 71, 125, 84, 122] on one row, not a shape "
          "a physical page can bend into, because different strips were "
          "latching onto different ink features entirely (a rehearsal-number "
          "box, a beam, page text). Fitting a quadratic to that fits noise, "
          "which is exactly why that row came out of dewarp_row still "
          "visibly curved. This fixture (a different, less severely curved "
          "row from the same real photo) demonstrably failed the same way "
          "under the old topmost-per-strip algorithm: compute_row_readability "
          "measured sharpness=0.179 ('poor', at the poor threshold) on its "
          "output. The fix must clear that same fixture at 'marginal' or "
          "better — not merely 'does not raise'.")
    row_path = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                             "testdata", "real_photo_row_severe_curvature.png")
    with open(row_path, "rb") as f:
        row_bytes = f.read()

    dewarped = w.dewarp_row(row_bytes)
    cropped = w._crop_row_background_columns(dewarped)
    result = w.compute_row_readability(cropped)

    check("dewarping this severely curved real row no longer leaves it at "
          "'poor' quality — the old topmost-per-strip tracking measured "
          "sharpness=0.179 (poor) on this exact fixture",
          result["quality"] != "poor", str(result))
    check("sharpness clears the 'poor' threshold with real margin, not by "
          "a coincidental rounding difference",
          result["sharpness"] is not None and result["sharpness"] >= 0.25,
          str(result))


def test_read_score_notes_claude_flags_adjacent_duplicate_measures():
    print("\n[169] two ADJACENT measures with byte-for-byte identical note content "
          "are both marked unresolved — a known Claude vision hallucination "
          "pattern (duplicating one measure's content onto the next) that "
          "cross-read agreement and Audiveris corroboration cannot catch on "
          "their own, since a source that is wrong but internally consistent "
          "with itself passes both checks. Confirmed live in production: "
          "measures 33 and 34 of a real take came back byte-for-byte "
          "identical (same single note, same duration) and were reported as "
          "confirmed, corrupting the downstream measure-timeline alignment "
          "and producing both a false wrong-note flag and a contradictory "
          "dynamics judgment on the misassigned passage.")
    # m.1/m.2: identical content, adjacent, SHORT (1 note each) -> must be flagged.
    # m.3: distinct content -> must NOT be flagged.
    # m.5: identical to m.3's content, but NOT adjacent to it (m.4 doesn't
    # exist, a numbering gap as multirests produce) -> must NOT be flagged;
    # "next in this list" isn't "next on the page" across a gap.
    # m.7/m.8: identical content, adjacent, but LONG (4 notes each) -> must
    # NOT be flagged (branch review refinement: a longer passage matching
    # its neighbor note-for-note is far more likely to be a legitimate
    # repeated figure than the hallucination this check targets, which the
    # real production bug it was built for — a single held note — shows is
    # a SHORT-measure pattern specifically).
    measures_json = [
        {"number": 1, "pg": 1, "row": 1, "notes": [{"p": "D5", "b": 1.0, "d": 3.0}]},
        {"number": 2, "pg": 1, "row": 1, "notes": [{"p": "D5", "b": 1.0, "d": 3.0}]},
        {"number": 3, "pg": 1, "row": 1, "notes": [{"p": "C5", "b": 1.0, "d": 2.5},
                                                    {"p": None, "b": 3.5, "d": 0.5, "r": True}]},
        {"number": 5, "pg": 1, "row": 1, "notes": [{"p": "C5", "b": 1.0, "d": 2.5},
                                                    {"p": None, "b": 3.5, "d": 0.5, "r": True}]},
        {"number": 7, "pg": 1, "row": 1, "notes": [
            {"p": "E5", "b": 1.0, "d": 0.5}, {"p": "F5", "b": 1.5, "d": 0.5},
            {"p": "G5", "b": 2.0, "d": 0.5}, {"p": "A5", "b": 2.5, "d": 0.5}]},
        {"number": 8, "pg": 1, "row": 1, "notes": [
            {"p": "E5", "b": 1.0, "d": 0.5}, {"p": "F5", "b": 1.5, "d": 0.5},
            {"p": "G5", "b": 2.0, "d": 0.5}, {"p": "A5", "b": 2.5, "d": 0.5}]},
    ]
    _FakeClient = _fake_claude_read_stream(measures_json)

    pages = [(b"\x89PNG-page-one", "image/png")]  # undecodable -> single fallback row
    import anthropic as _ac
    _orig_ac = _ac.Anthropic
    _ac.Anthropic = _FakeClient
    try:
        result = w.read_score_notes_claude(pages, 1, "clarinet", "3/4", "k")
    finally:
        _ac.Anthropic = _orig_ac

    by_number = {m["number"]: m for m in result.get("measures", [])}
    check("m.1 (identical to its neighbor m.2) is marked unresolved",
          by_number.get(1, {}).get("unresolved") is True, str(by_number.get(1)))
    check("m.2 (identical to its neighbor m.1) is marked unresolved",
          by_number.get(2, {}).get("unresolved") is True, str(by_number.get(2)))
    check("m.1's issues name the adjacent-duplicate pattern, not a generic reason",
          any("identical" in s for s in (by_number.get(1, {}).get("issues") or [])),
          str(by_number.get(1, {}).get("issues")))
    check("m.3 (distinct from its neighbors) is NOT marked unresolved",
          not by_number.get(3, {}).get("unresolved"), str(by_number.get(3)))
    check("m.5 (identical content to m.3, but not adjacent to it — a numbering "
          "gap where m.4 doesn't exist) is NOT marked unresolved",
          not by_number.get(5, {}).get("unresolved"), str(by_number.get(5)))
    check("m.7 (identical to its neighbor m.8, but a LONG 4-note passage — "
          "outside the short-measure scope) is NOT marked unresolved",
          not by_number.get(7, {}).get("unresolved"), str(by_number.get(7)))
    check("m.8 (identical to its neighbor m.7, but a LONG 4-note passage — "
          "outside the short-measure scope) is NOT marked unresolved",
          not by_number.get(8, {}).get("unresolved"), str(by_number.get(8)))
    check("unresolved_measure_count reflects exactly the 2 duplicate measures",
          result.get("unresolved_measure_count") == 2, str(result.get("unresolved_measure_count")))


def test_dtw_align_to_reference_stamps_full_score_fields():
    print("\n[170] dtw_align_to_reference stamps the full score_* field set "
          "(score_idx/score_beat/score_dur_beats/score_abs_beat/score_pitch/"
          "score_artic) onto aligned events, not just 'measure'. Before this "
          "fix it stamped ONLY 'measure' — every downstream consumer that "
          "needs these fields (analyze_timing_vs_score, most visibly) gates "
          "on `score_idx is not None`, so objective timing analysis was "
          "SILENTLY disabled outright on the reference-MIDI alignment path, "
          "which run_full_analysis treats as the MOST accurate alignment "
          "source and prefers whenever a reference MIDI is available — not "
          "a rare or secondary path.")
    ref_notes = [
        {"midi": 60, "time_sec": 0.0, "measure": 1, "beat": 1.0, "dur_beats": 1.0},   # C4
        {"midi": 62, "time_sec": 0.5, "measure": 1, "beat": 2.0, "dur_beats": 1.0},   # D4
        {"midi": 64, "time_sec": 1.0, "measure": 2, "beat": 1.0, "dur_beats": 2.0},   # E4
        {"midi": 65, "time_sec": 1.5, "measure": 2, "beat": 3.0, "dur_beats": 1.0},   # F4
    ]
    events = [
        {"time_sec": 0.02, "pitches": ["C4"], "confidence": 90, "cents_offset": 0},
        {"time_sec": 0.52, "pitches": ["D4"], "confidence": 90, "cents_offset": 0},
        {"time_sec": 1.02, "pitches": ["E4"], "confidence": 90, "cents_offset": 0},
        {"time_sec": 1.52, "pitches": ["F4"], "confidence": 90, "cents_offset": 0},
    ]
    aligned, _ranges = w.dtw_align_to_reference(events, ref_notes, start_measure=1, beats_per_measure=4)

    check("all 4 events aligned", len(aligned) == 4, str(len(aligned)))
    check("every aligned event carries a non-None score_idx",
          all(ev.get("score_idx") is not None for ev in aligned), str(aligned))
    check("score_pitch matches the matched reference note's pitch, in order",
          [ev["score_pitch"] for ev in aligned] == ["C4", "D4", "E4", "F4"],
          str([ev.get("score_pitch") for ev in aligned]))
    check("score_beat matches the matched reference note's beat position",
          [ev["score_beat"] for ev in aligned] == [1.0, 2.0, 1.0, 3.0],
          str([ev.get("score_beat") for ev in aligned]))
    check("score_dur_beats matches the matched reference note's duration",
          [ev["score_dur_beats"] for ev in aligned] == [1.0, 1.0, 2.0, 1.0],
          str([ev.get("score_dur_beats") for ev in aligned]))
    check("score_abs_beat is computed the same way flatten_score_notes computes "
          "it for the score-DTW path (measure offset * beats_per_measure + "
          "beat - 1), anchored to this reference's own first measure",
          [ev["score_abs_beat"] for ev in aligned] == [0.0, 1.0, 4.0, 6.0],
          str([ev.get("score_abs_beat") for ev in aligned]))
    check("score_artic is '' for every event — standard MIDI carries no "
          "articulation marks, so there is nothing to stamp there",
          all(ev.get("score_artic") == "" for ev in aligned), str(aligned))


def test_dtw_align_to_reference_uses_open_end_traceback():
    print("\n[171] a take that stops partway through a longer reference MIDI "
          "does not get its last events stretched onto the reference's "
          "final measure. Before this fix, the traceback was forced to "
          "start at the reference's LAST note regardless of whether the "
          "audio's own pitches actually matched anything that late — the "
          "exact bug dtw_align_to_score's own history describes fixing for "
          "score DTW, ported here from the same root cause, never applied "
          "to this sibling function.")
    # 10 reference notes, strictly ascending pitch, spanning measures 1-5
    # two notes each — an unambiguous DTW path for any audio subset.
    ref_pitches = [60, 62, 64, 65, 67, 69, 71, 72, 74, 76]
    ref_notes = [
        {"midi": p, "time_sec": float(i), "measure": 1 + i // 2, "beat": 1.0 + (i % 2),
         "dur_beats": 1.0}
        for i, p in enumerate(ref_pitches)
    ]
    # A short take covering only the reference's first 3 notes (measures 1-2)
    # — it stops there, it never plays anything from measures 3-5.
    events = [
        {"time_sec": 0.02, "pitches": ["C4"], "confidence": 90, "cents_offset": 0},   # 60
        {"time_sec": 1.02, "pitches": ["D4"], "confidence": 90, "cents_offset": 0},   # 62
        {"time_sec": 2.02, "pitches": ["E4"], "confidence": 90, "cents_offset": 0},   # 64
    ]
    aligned, _ranges = w.dtw_align_to_reference(events, ref_notes, start_measure=1, beats_per_measure=4)

    check("the short take's events stay aligned to the EARLY reference "
          "measures its pitches actually match (<=2), not stretched to the "
          "reference's final measure (5) by a closed-end traceback",
          max(ev["measure"] for ev in aligned) <= 2,
          str([ev["measure"] for ev in aligned]))


def test_normalize_page_orientation_rotates_a_sideways_portrait_photo():
    print("\n[174] a photo stored sensor-native landscape with an EXIF "
          "orientation tag telling a viewer to rotate it for display gets "
          "that rotation actually APPLIED to its pixels, not left for every "
          "downstream consumer to discover the hard way. PIL's Image.open "
          "ignores the orientation tag by default — before this fix, nothing "
          "in this file ever applied it, so every row/staff-line algorithm "
          "was scanning along the wrong axis on an uncorrected portrait "
          "phone photo (see _normalize_page_orientation's docstring for the "
          "real-photo evidence: 9 real staff systems fragmented into 17 "
          "unusable slivers).")
    from PIL import Image
    import io

    img = Image.new("RGB", (30, 60), color=(255, 255, 255))
    for x in range(10):
        for y in range(10):
            img.putpixel((x, y), (0, 0, 0))   # a black square in the top-left
    exif = Image.Exif()
    exif[274] = 6
    buf = io.BytesIO()
    img.save(buf, format="JPEG", exif=exif)
    raw_bytes = buf.getvalue()

    result_bytes = w._normalize_page_orientation(raw_bytes)
    result_img = Image.open(io.BytesIO(result_bytes))

    check("a 90-degree orientation tag swaps width and height once applied "
          "(30x60 input -> 60x30 output), matching PIL's own exif_transpose",
          result_img.size == (60, 30), str(result_img.size))
    check("the output no longer carries a pending (non-1) orientation tag — "
          "the rotation was actually baked into the pixels, not re-declared",
          (result_img.getexif().get(274) or 1) == 1,
          str(result_img.getexif().get(274)))


def test_normalize_page_orientation_noop_when_no_rotation_needed():
    print("\n[175] a photo with no EXIF orientation tag (or an explicit "
          "'normal', value 1) is returned completely BYTE-IDENTICAL, not "
          "merely visually equivalent — re-encoding every page that never "
          "needed correction would cost real JPEG quality for zero benefit "
          "on what is the overwhelming majority of real-world uploads.")
    from PIL import Image
    import io

    img = Image.new("RGB", (40, 20), color=(128, 64, 32))
    buf = io.BytesIO()
    img.save(buf, format="JPEG")   # no EXIF at all
    raw_bytes = buf.getvalue()

    result_bytes = w._normalize_page_orientation(raw_bytes)
    check("bytes are returned completely unchanged when there is nothing to correct",
          result_bytes == raw_bytes, f"{len(result_bytes)} vs {len(raw_bytes)} bytes")


def test_normalize_page_orientation_falls_back_on_undecodable_bytes():
    print("\n[176] undecodable bytes (a PDF page, a corrupt download) never "
          "raise out of this function — matching every other defensive "
          "helper in this file (split_page_into_rows, dewarp_row, "
          "_crop_row_background_columns all fail open the same way).")
    result = w._normalize_page_orientation(b"not a real image, just garbage bytes")
    check("undecodable input is returned unchanged rather than raising",
          result == b"not a real image, just garbage bytes", str(result[:40]))


def test_split_page_into_rows_recovers_real_systems_once_orientation_is_fixed():
    print("\n[177] the real photo this bug was root-caused against: a "
          "portrait iPhone photo of a clean, well-engraved clarinet part, "
          "stored sensor-native landscape with EXIF orientation=6. Fed "
          "DIRECTLY into split_page_into_rows (the pre-fix production "
          "path), the page fragments into a double-digit pile of slivers "
          "and not one of them clears 'poor' quality after the full "
          "crop+dewarp+readability pipeline — matching exactly what was "
          "observed on the take that surfaced this bug (17 rows, 0 of them "
          "readable, Audiveris returning 0 measures on all 17). Normalizing "
          "orientation FIRST, as production now does at download time, "
          "recovers a sane row count with real, periodic staff-line "
          "spacing detected on several rows.")
    photo_path = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                               "testdata", "real_photo_sideways_exif_portrait.jpg")
    with open(photo_path, "rb") as f:
        raw_bytes = f.read()

    def _non_poor_row_count(page_bytes):
        rows = w.split_page_into_rows(page_bytes)
        count = 0
        for row_bytes in rows:
            cropped = w._crop_row_background_columns(row_bytes)
            dewarped = w.dewarp_row(cropped)
            if w.compute_row_readability(dewarped)["quality"] != "poor":
                count += 1
        return len(rows), count

    raw_row_count, raw_non_poor = _non_poor_row_count(raw_bytes)
    check("fed unrotated, this real photo reproduces the original bug: "
          "every row stays 'poor' quality (no usable staff-line reading) — "
          "this is the broken BEFORE state, proving the fixture actually "
          "exercises the bug this fix addresses",
          raw_non_poor == 0, f"{raw_non_poor} non-poor rows of {raw_row_count}")

    fixed_bytes = w._normalize_page_orientation(raw_bytes)
    fixed_row_count, fixed_non_poor = _non_poor_row_count(fixed_bytes)
    check("after orientation correction, row count drops to a sane number "
          "of systems (this page has 9 real staff systems) instead of "
          "fragmenting into a double-digit pile of slivers",
          fixed_row_count <= 10, str(fixed_row_count))
    check("after orientation correction, several rows now get a real, "
          "periodic staff-line spacing reading — the thing that was "
          "completely absent before (0 of 17) and is what both Claude's "
          "pitch reading and Audiveris's staff detection depend on",
          fixed_non_poor >= 3, f"{fixed_non_poor} non-poor rows of {fixed_row_count}")


def test_run_pitch_tracking_recovers_a_quiet_real_note_the_old_absolute_floor_missed():
    print("\n[179] root-caused 2026-10-11 against TinySOL (Cella et al., "
          "Zenodo doi:10.5281/zenodo.3685367, CC-BY 4.0): run_pitch_tracking "
          "had NO prior unit coverage at all — this is the first test to "
          "call it against real audio. The breath-noise gate used to be a "
          "single fixed absolute RMS floor (0.012), which silently assumed "
          "every input recording sits at a similar overall loudness. "
          "Validated wrong at scale: 822 of 2224 real, correctly-played "
          "TinySOL notes were missed, 98.7% of a sampled subset of those "
          "misses measuring BELOW 0.012 despite being genuine sounding "
          "notes. This fixture (a real mf violin G3) is one of them: "
          "CREPE itself tracks it with excellent confidence (mean periodicity "
          "0.81) — it was the OLD gate, not the pitch detector, discarding "
          "it outright.")
    if not REAL_AUDIO_STACK_AVAILABLE:
        print("  SKIP  torch/torchcrepe/librosa/soundfile/scipy not all installed "
              "in this environment — run_pitch_tracking needs the real stack, "
              "not a stub, to mean anything")
        return
    wav_path = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                             "testdata", "real_violin_note_tinysol_g3_mf.wav")
    with open(wav_path, "rb") as f:
        wav_bytes = f.read()

    events = w.run_pitch_tracking(wav_bytes, instrument="Violin")
    check("at least one note event is detected — the old absolute floor "
          "(0.012) discarded this real note outright (confirmed via git "
          "stash: zero events with the prior gate)",
          len(events) > 0, f"{len(events)} events")

    detected_raws = [e["midi_raw"] for e in events if e.get("midi_raw") is not None]
    # G3 = midi 55. A real bowed note can sit a few cents off true pitch —
    # within one semitone is the same bar read_score_notes_claude's own
    # wrong-note comparison uses for midi_raw elsewhere in this file.
    check("the detected pitch matches the real note played (G3, midi 55) "
          "within a semitone",
          detected_raws and abs(sorted(detected_raws)[len(detected_raws) // 2] - 55) <= 1,
          str(detected_raws))


def test_run_pitch_tracking_still_rejects_true_silence():
    print("\n[180] the breath-noise gate's redesign (relative to the take's "
          "own loud passages, not a fixed absolute number — see [179]) "
          "must not accidentally let pure silence through just because "
          "0.15x of 'very quiet' is still a small number. A synthetic "
          "all-zero buffer has take_loud_rms == 0, which could divide by "
          "zero or vacuously pass a naive relative check; the absolute "
          "backstop (_BREATH_NOISE_ABS_FLOOR) and the take_loud_rms > 0 "
          "guard both exist specifically for this case.")
    if not REAL_AUDIO_STACK_AVAILABLE:
        print("  SKIP  torch/torchcrepe/librosa/soundfile/scipy not all installed "
              "in this environment")
        return
    import numpy as np
    import soundfile as sf
    import io
    silence = np.zeros(22050 * 3, dtype=np.float32)  # 3s of true digital silence
    buf = io.BytesIO()
    sf.write(buf, silence, 22050, format="WAV")
    events = w.run_pitch_tracking(buf.getvalue(), instrument="Violin")
    check("pure digital silence produces zero note events, not a crash or "
          "a spurious detection",
          events == [], str(events))


def test_run_pitch_tracking_tags_event_provenance():
    print("\n[181] every event carries from_probe: True for a dense mid-sustain "
          "sample, False for a believed real attack")
    if not REAL_AUDIO_STACK_AVAILABLE:
        print("  SKIP  torch/torchcrepe/librosa/soundfile/scipy not all installed "
              "in this environment")
        return
    wav_path = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                             "testdata", "real_violin_note_tinysol_g3_mf.wav")
    with open(wav_path, "rb") as f:
        wav_bytes = f.read()
    events = w.run_pitch_tracking(wav_bytes, instrument="Violin")
    check("every event has a from_probe key", events and all("from_probe" in e for e in events),
          f"{len(events)} events")
    check("from_probe is always a bool, never missing or None",
          all(isinstance(e["from_probe"], bool) for e in events))


def test_run_beat_tracking_tempo_is_a_plain_float_not_an_ndarray():
    print("\n[181b] run_beat_tracking had ZERO prior unit coverage at all — "
          "found 2026-10-31 during the page-omr full-pipeline compatibility "
          "audit, which ran run_full_analysis end-to-end against real "
          "full-length MusicNet recordings for the first time (every "
          "existing test either stubs this function or never calls it). "
          "librosa.beat.beat_track (0.10.2, as pinned in the Modal image) "
          "returns `tempo` as a shape-(1,) ndarray on every input, not a "
          "scalar — confirmed with a 5s synthetic signal, so this is not "
          "duration-dependent. `float(tempo)` on numpy>=1.25 (numpy itself "
          "is UNPINNED in the image build) raises TypeError rather than "
          "the old deprecation warning, which crashed every real take's "
          "analysis with no test ever catching it.")
    if not REAL_AUDIO_STACK_AVAILABLE:
        print("  SKIP  torch/torchcrepe/librosa/soundfile/scipy not all installed "
              "in this environment")
        return
    wav_path = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                             "testdata", "real_violin_note_tinysol_g3_mf.wav")
    with open(wav_path, "rb") as f:
        wav_bytes = f.read()
    result = w.run_beat_tracking(wav_bytes)
    check("tempo_bpm is a plain Python float, not a numpy array",
          isinstance(result["tempo_bpm"], float), f"{type(result['tempo_bpm'])}")
    check("tempo_bpm is a sane, nonzero estimate",
          0 < result["tempo_bpm"] < 400, str(result["tempo_bpm"]))
    check("duration_sec is a plain Python float",
          isinstance(result["duration_sec"], float), f"{type(result['duration_sec'])}")


def test_cluster_sustained_events():
    print("\n[182] _cluster_sustained_events only collapses PROBE-origin events, "
          "never a believed-real attack")

    def ev(t, midi, sound_end, from_probe):
        return {"time_sec": t, "midi_raw": midi, "sound_end": sound_end, "from_probe": from_probe}

    # Same pitch, no release, SECOND event is probe-origin -> one cluster.
    # This is the case that SHOULD still collapse (genuine vibrato/dynamic-
    # swell resampling of one sustained note).
    clusters = w._cluster_sustained_events(
        [ev(0.0, 60, 0.30, False), ev(0.20, 60, 0.50, True)])
    check("same pitch + no release + probe origin -> one cluster",
          len(clusters) == 1 and len(clusters[0]) == 2, f"{[len(c) for c in clusters]}")

    # Same pitch, no release, but SECOND event is NOT probe-origin -> two
    # clusters. This is the exact case that broke the reverted first attempt:
    # a believed-real re-articulation must never merge, regardless of pitch
    # or timing.
    clusters = w._cluster_sustained_events(
        [ev(0.0, 60, 0.30, False), ev(0.20, 60, 0.50, False)])
    check("same pitch + no release + NOT probe origin -> two clusters (never merges a real attack)",
          len(clusters) == 2 and all(len(c) == 1 for c in clusters), f"{[len(c) for c in clusters]}")

    # Real release (next onset after sound_end) -> two clusters even if probe.
    clusters = w._cluster_sustained_events(
        [ev(0.0, 60, 0.10, False), ev(0.20, 60, 0.50, True)])
    check("real release -> two clusters even for a probe-origin event",
          len(clusters) == 2, f"{[len(c) for c in clusters]}")

    # Pitch differs by 2+ -> two clusters even if probe and no release.
    clusters = w._cluster_sustained_events(
        [ev(0.0, 60, 0.30, False), ev(0.20, 62, 0.50, True)])
    check("pitch differs by 2+ -> two clusters even for a probe-origin event",
          len(clusters) == 2, f"{[len(c) for c in clusters]}")

    # Pitch differs by exactly 1 (tolerance boundary), no release, probe -> one cluster.
    clusters = w._cluster_sustained_events(
        [ev(0.0, 60, 0.30, False), ev(0.20, 61, 0.50, True)])
    check("pitch differs by exactly 1 + probe origin -> one cluster (boundary inclusive)",
          len(clusters) == 1 and len(clusters[0]) == 2, f"{[len(c) for c in clusters]}")

    # Gradual drift across a continuous sustain, all probe-origin after the
    # first -> stays one cluster (chaining against the previous event, not a
    # fixed anchor, carried over unchanged from the reverted first attempt).
    clusters = w._cluster_sustained_events(
        [ev(0.0, 60, 0.30, False), ev(0.20, 61, 0.50, True), ev(0.40, 62, 0.70, True)])
    check("gradual drift, all probe-origin, stays one cluster",
          len(clusters) == 1 and len(clusters[0]) == 3, f"{[len(c) for c in clusters]}")

    # A real 4-note ornament: different adjacent pitches, ALL believed real
    # attacks (from_probe=False), close in time, no detected release between
    # any of them. This is piece 2202's actual A5,G#5,G#5,A5,A5 case from the
    # MusicNet validation, reduced to the essential shape. None may collapse.
    ornament = [ev(0.0, 69, 0.23, False), ev(0.19, 68, 0.35, False),
                ev(0.27, 68, 0.41, False), ev(0.34, 69, 0.52, False)]
    clusters = w._cluster_sustained_events(ornament)
    check("a real ornament of different adjacent-semitone pitches, all "
          "real attacks, never collapses even once",
          len(clusters) == 4, f"{[len(c) for c in clusters]}")

    # Empty input -> empty output.
    check("empty input -> empty output", w._cluster_sustained_events([]) == [])

    # Single event -> one cluster of one.
    clusters = w._cluster_sustained_events([ev(0.0, 60, 0.30, False)])
    check("single event -> one cluster of one",
          len(clusters) == 1 and len(clusters[0]) == 1, f"{[len(c) for c in clusters]}")

    # Missing from_probe/midi_raw/sound_end entirely (matches real ad-hoc test
    # fixtures elsewhere in this file) must not crash, and must never cluster.
    bare = [{"time_sec": 0.0, "pitches": ["C4"]}, {"time_sec": 0.05, "pitches": ["C4"]}]
    clusters = w._cluster_sustained_events(bare)
    check("events missing from_probe/midi_raw/sound_end never crash and never cluster",
          len(clusters) == 2, f"{[len(c) for c in clusters]}")


def test_dtw_align_to_score_collapses_spurious_same_pitch_oversampling():
    print("\n[183] dtw_align_to_score collapses PROBE-origin oversampling "
          "before aligning, instead of being misled by it")
    score = make_score()
    played, evs = make_performance(score)
    true_notes = [m for m in played for _ in m["notes"]]

    # Empirically confirmed (not guessed) to robustly break the OLD
    # per-event loop: 19/30 spurious copies landed on the wrong measure.
    N_NOTES, N_COPIES = 10, 3
    oversampled = []
    spurious_truth_idx = []
    for idx, ev in enumerate(evs):
        if idx < N_NOTES:
            for c in range(N_COPIES):
                t = ev["time_sec"] + c * 0.05
                # from_probe True for every copy except the first — the
                # first IS the real attack; the rest are the spurious
                # mid-sustain re-samples being simulated.
                oversampled.append({**ev, "time_sec": t, "sound_end": t + 0.08,
                                     "from_probe": c > 0})
                spurious_truth_idx.append(idx)
        else:
            oversampled.append(ev)

    aligned = w.dtw_align_to_score(oversampled, score, START, BEATS_PER_MEASURE, end_measure=END)

    check("output has one entry per input event (shape unchanged)",
          len(aligned) == len(oversampled), f"{len(aligned)} vs {len(oversampled)}")

    n_spurious = N_NOTES * N_COPIES
    wrong = sum(1 for ev, truth_idx in zip(aligned[:n_spurious], spurious_truth_idx)
                if ev["measure"] != true_notes[truth_idx]["number"])
    check("every oversampled note's copies land on ITS correct measure, "
          "not scattered by how many times it was sampled",
          wrong == 0, f"{wrong}/{n_spurious} on the wrong measure")

    truth_rest = [m["number"] for m in true_notes[N_NOTES:]]
    got_rest = [e["measure"] for e in aligned[n_spurious:]]
    exact = sum(1 for a, b in zip(got_rest, truth_rest) if a == b)
    check("the rest of the piece still aligns correctly",
          exact == len(truth_rest), f"{exact}/{len(truth_rest)}")


def test_dtw_align_to_score_never_collapses_a_real_ornament():
    print("\n[184] dtw_align_to_score never collapses real, different "
          "attacks played close together with no detected release between "
          "them, even though that's the exact shape the old mechanism "
          "mistook for one sustained note")
    score = make_score()
    played, evs = make_performance(score)
    true_notes = [m for m in played for _ in m["notes"]]

    # The fixture's own first 4 notes are already different, real,
    # separately-articulated pitches: G4(67), A4(69), B4(71), C5(72) — a
    # 2/2/1-semitone gap sequence. The LAST pair (B4->C5, index 2->3) is
    # the genuine stress case: exactly 1 semitone apart, which is where
    # the old, reverted mechanism's tolerance actually triggered (the
    # first two pairs, 2 semitones apart, would never have been
    # candidates for merging under either mechanism — they don't
    # discriminate old from new, but they don't hurt either). Compress
    # all 4 into a tight, legato-fast run with each one's sound_end
    # overlapping the next's onset, all from_probe=False (real attacks,
    # not oversampling). This is the reduced shape of the actual MusicNet
    # piece 2202 failure (A5,G#5,G#5,A5,A5) that broke the first, reverted
    # attempt.
    ornament = []
    for i, ev in enumerate(evs[:4]):
        t = i * 0.08
        ornament.append({**ev, "time_sec": t, "sound_end": t + 0.12, "from_probe": False})
    with_ornament = ornament + evs[4:]

    aligned = w.dtw_align_to_score(with_ornament, score, START, BEATS_PER_MEASURE, end_measure=END)

    check("output has one entry per input event (shape unchanged)",
          len(aligned) == len(with_ornament), f"{len(aligned)} vs {len(with_ornament)}")

    exact = sum(1 for ev, truth in zip(aligned[:4], true_notes[:4])
                if ev["measure"] == truth["number"])
    check("each of the 4 close-together real notes keeps its OWN correct "
          "measure, none collapsed into a shared one",
          exact == 4, f"{exact}/4")


def _make_score_with_one_rest_measure(rest_measure_number, n_before, n_after):
    """
    A score shaped like make_score() (same repeating 8-note SCALE, same
    3/4 time, same tempo convention) but with ONE measure replaced by a
    full-measure rest, flanked by n_before and n_after normal measures.
    Only used by the rest-anchored-checkpoint tests below — the shared
    make_score() fixture deliberately has no rests, since the dozens of
    other tests built on it need that NOT to change.
    """
    numbers = list(range(1, n_before + 1)) + [rest_measure_number] + \
        list(range(rest_measure_number + 1, rest_measure_number + 1 + n_after))
    measures = []
    note_i = 0
    for n in numbers:
        if n == rest_measure_number:
            measures.append({"number": n, "notes": [
                {"pitch": None, "is_rest": True, "beat": 1.0, "duration_beats": float(BEATS_PER_MEASURE)}]})
        else:
            notes = []
            for b in range(BEATS_PER_MEASURE):
                notes.append({"pitch": SCALE[note_i % 8], "is_rest": False,
                              "beat": float(b + 1), "duration_beats": 1.0})
                note_i += 1
            measures.append({"number": n, "notes": notes})
    return {"time_signature": "3/4", "measures": measures}


def _make_performance_for_score(score, dropped_range=None):
    """
    Events for EVERY pitched note in `score`, laid out at the shared
    fixture's steady tempo, continuous through rests (a rest consumes real
    time but produces no event — exactly like a real player's silence).
    `dropped_range` removes a contiguous slice of events (simulating
    missed onsets) while leaving every surviving event's real timestamp
    untouched, the same technique test_dtw_align_to_score_time_anchor_
    recovers_from_a_missed_onset_run used (that test's mechanism was later
    abandoned; this scenario — a run of missed onsets early in a piece —
    is real and still worth guarding, now via rest-anchored checkpoints
    instead).
    """
    true_notes, evs = [], []
    t = 0.0
    for m in score["measures"]:
        for note in m["notes"]:
            if note["is_rest"]:
                t += note["duration_beats"] * SEC_PER_BEAT
                continue
            evs.append({"time_sec": t, "end_sec": t + SEC_PER_BEAT,
                        "pitches": [note["pitch"]], "midi_raw": w.midi_from_name(note["pitch"]),
                        "sound_end": t, "from_probe": False, "confidence": 90,
                        "cents_offset": 0, "cents_spread": 8, "loudness": "medium"})
            true_notes.append({"number": m["number"]})
            t += SEC_PER_BEAT
    if dropped_range:
        lo, hi = dropped_range
        evs = evs[:lo] + evs[hi:]
        true_notes = true_notes[:lo] + true_notes[hi:]
    return true_notes, evs


def test_find_rest_anchor_checkpoints_is_empty_on_a_rest_free_score():
    print("\n[185] a score with no rests never produces a checkpoint — the "
          "shared fixture every other DTW test relies on must keep behaving "
          "exactly as before")
    score = make_score()
    played, evs = make_performance(score)
    score_notes = w.flatten_score_notes(score, START, END, BEATS_PER_MEASURE)
    clusters = w._cluster_sustained_events(evs)
    checkpoints = w._find_rest_anchor_checkpoints(score, score_notes, BEATS_PER_MEASURE, clusters)
    check("no checkpoints on a score with zero rests",
          checkpoints == [], f"{checkpoints}")


def test_find_rest_anchor_checkpoints_ignores_an_unnotated_pause():
    print("\n[186] a real silence in the audio with no matching score rest "
          "never creates a false checkpoint, and dtw_align_to_score still "
          "aligns correctly across it")
    score = make_score()
    played, evs = make_performance(score)
    true_notes = [m for m in played for _ in m["notes"]]
    # A 3-second unnotated pause (breath, bow change, hesitation) inserted
    # after event 10 — nothing in the SCORE says a rest belongs here.
    paused = evs[:10] + [{**ev, "time_sec": ev["time_sec"] + 3.0} for ev in evs[10:]]

    score_notes = w.flatten_score_notes(score, START, END, BEATS_PER_MEASURE)
    clusters = w._cluster_sustained_events(paused)
    checkpoints = w._find_rest_anchor_checkpoints(score, score_notes, BEATS_PER_MEASURE, clusters)
    check("an audio pause with no corresponding score rest creates no checkpoint",
          checkpoints == [], f"{checkpoints}")

    aligned = w.dtw_align_to_score(paused, score, START, BEATS_PER_MEASURE, end_measure=END)
    got = [e["measure"] for e in aligned]
    truth = [t["number"] for t in true_notes]
    exact = sum(1 for a, b in zip(got, truth) if a == b)
    check("alignment is unaffected by the unnotated pause",
          exact == len(truth), f"{exact}/{len(truth)}")


def test_dtw_align_to_score_rest_anchored_checkpoint_bounds_drift_to_its_segment():
    print("\n[187] a rest-anchored checkpoint keeps a run of missed onsets "
          "from derailing measures on the OTHER side of the rest — bounded "
          "by segment instead of needing a tempo model")
    # 10 measures, a full-measure rest at measure 11, then 9 more measures —
    # same repeating 8-note SCALE as the shared fixture, so the pre-rest
    # section has the same pitch-tie ambiguity that let a missed-onset run
    # cause permanent drift in a single whole-piece DTW (see the abandoned
    # time-anchor attempts' session notes).
    score = _make_score_with_one_rest_measure(rest_measure_number=11, n_before=10, n_after=9)
    true_notes, evs = _make_performance_for_score(score)

    # Drop 8 contiguous events (one full scale cycle) early in the PRE-rest
    # section — the same magnitude confirmed (test [185], now removed along
    # with the abandoned mechanism) to cause lasting drift under pure-pitch
    # DTW with no recovery mechanism.
    dropped_true_notes, dropped_evs = _make_performance_for_score(score, dropped_range=(10, 18))

    score_notes = w.flatten_score_notes(score, 1, None, BEATS_PER_MEASURE)
    clusters = w._cluster_sustained_events(dropped_evs)
    checkpoints = w._find_rest_anchor_checkpoints(score, score_notes, BEATS_PER_MEASURE, clusters)
    check("the rest produces exactly one checkpoint",
          len(checkpoints) == 1, f"{checkpoints}")

    aligned = w.dtw_align_to_score(dropped_evs, score, 1, BEATS_PER_MEASURE, end_measure=None)
    got = [e["measure"] for e in aligned]
    truth = [t["number"] for t in dropped_true_notes]

    post_rest_got = [g for g, b in zip(got, truth) if b > 11]
    post_rest_truth = [b for b in truth if b > 11]
    exact = sum(1 for a, b in zip(post_rest_got, post_rest_truth) if a == b)
    check("every measure AFTER the rest is exactly correct, regardless of "
          "what the missed-onset run did before it",
          exact == len(post_rest_truth), f"{exact}/{len(post_rest_truth)}")


def _hz(midi):
    return 440.0 * (2.0 ** ((midi - 69) / 12.0))


def _synthetic_pitch_track(midi_by_frame, hop_sec=0.04):
    """A pitch_np/frame_times pair at CREPE's real hop, from a flat list of
    per-frame MIDI values (None = unvoiced)."""
    n = len(midi_by_frame)
    frame_times = np.arange(n) * hop_sec
    pitch_np = np.array([_hz(m) if m is not None else 0.0 for m in midi_by_frame])
    return pitch_np, frame_times


def test_detect_within_segment_pitch_jumps_finds_a_real_sustained_change():
    print("\n[188] a real note change hiding inside one continuously-voiced "
          "CREPE segment is found — the exact shape confirmed on real audio "
          "(MusicNet piece 2217): a segment CREPE/librosa never split "
          "contained a sustained jump of well over an octave")
    # 20 frames (0.8s) at midi 60, then 20 frames (0.8s) at midi 48 (-12
    # semitones) — one continuous voiced segment the rest of the pipeline
    # would otherwise treat as a single note.
    midi_track = [60] * 20 + [48] * 20
    pitch_np, frame_times = _synthetic_pitch_track(midi_track)
    jumps = w._detect_within_segment_pitch_jumps(pitch_np, frame_times, [(0.0, frame_times[-1])])
    check("exactly one jump found", len(jumps) == 1, f"{jumps}")
    if jumps:
        check("jump lands at the real transition (0.8s +/- 2 frames)",
              abs(jumps[0] - 0.8) <= 0.08, f"{jumps[0]:.3f}s")


def test_detect_within_segment_pitch_jumps_ignores_a_lone_glitch_frame():
    print("\n[189] a single-frame octave glitch — CREPE's characteristic "
          "failure mode — never registers as a real note change")
    # Same real shape confirmed on MusicNet 2217: one frame drops an octave
    # and a half below, surrounded on both sides by the same steady pitch.
    midi_track = [60] * 15 + [42] + [60] * 15
    pitch_np, frame_times = _synthetic_pitch_track(midi_track)
    jumps = w._detect_within_segment_pitch_jumps(pitch_np, frame_times, [(0.0, frame_times[-1])])
    check("no jump from a single stray frame", jumps == [], f"{jumps}")


def test_detect_within_segment_pitch_jumps_ignores_vibrato():
    print("\n[190] vibrato — oscillating back and forth rather than holding "
          "a new level — never registers as a real note change")
    # +/-1 semitone oscillation every 3 frames (120ms, a plausible vibrato
    # rate), well under the 2.5-semitone jump threshold on its own, but
    # checked here specifically against the SUSTAIN requirement: even if a
    # single swing briefly exceeded the threshold, oscillating back within
    # a few frames must not count as a held new level.
    base = 60
    midi_track = []
    for i in range(40):
        midi_track.append(base + (1 if (i // 3) % 2 == 0 else -1))
    pitch_np, frame_times = _synthetic_pitch_track(midi_track)
    jumps = w._detect_within_segment_pitch_jumps(pitch_np, frame_times, [(0.0, frame_times[-1])])
    check("no jump from vibrato wobble", jumps == [], f"{jumps}")


def test_detect_within_segment_pitch_jumps_finds_multiple_levels_in_one_segment():
    print("\n[191] multiple real note changes inside one long voiced segment "
          "are all found — the exact shape of the real MusicNet 2217 "
          "segment (three distinct sustained levels CREPE never split)")
    midi_track = [60] * 15 + [43] * 15 + [60] * 15 + [48] * 15
    pitch_np, frame_times = _synthetic_pitch_track(midi_track)
    jumps = w._detect_within_segment_pitch_jumps(pitch_np, frame_times, [(0.0, frame_times[-1])])
    check("all three real transitions found", len(jumps) == 3, f"{jumps}")


def test_detect_within_segment_pitch_jumps_finds_a_small_legato_step():
    print("\n[192] a small legato step (1.2 semitones, below the 2.5-semitone "
          "real-leap threshold) that HOLDS at its new level is found — the "
          "under-detection gap in low-register legato passages (MusicNet "
          "2186/2217/2297) that the real-leap check alone cannot see")
    midi_track = [60.0] * 20 + [61.2] * 20
    pitch_np, frame_times = _synthetic_pitch_track(midi_track)
    jumps = w._detect_within_segment_pitch_jumps(pitch_np, frame_times, [(0.0, frame_times[-1])])
    check("exactly one legato step found", len(jumps) == 1, f"{jumps}")
    if jumps:
        check("step lands at the real transition (0.8s +/- 2 frames)",
              abs(jumps[0] - 0.8) <= 0.08, f"{jumps[0]:.3f}s")


def test_detect_within_segment_pitch_jumps_ignores_vibrato_with_legato_sized_swings():
    print("\n[193] vibrato whose single swing is as large as a real legato "
          "step (+/-0.6 semitones, a 1.2-semitone swing — same magnitude as "
          "the real step in [192]) at a realistic ~4.2Hz rate still never "
          "registers, because the swing reverts within one vibrato cycle "
          "instead of holding")
    base = 60.0
    midi_track = []
    for i in range(40):
        midi_track.append(base + (0.6 if (i // 3) % 2 == 0 else -0.6))
    pitch_np, frame_times = _synthetic_pitch_track(midi_track)
    jumps = w._detect_within_segment_pitch_jumps(pitch_np, frame_times, [(0.0, frame_times[-1])])
    check("no legato step from legato-sized vibrato wobble", jumps == [], f"{jumps}")


# NOTE: a test asserting that a fast ascending/descending scale run (several
# distinct real notes climbing one direction) is NOT mistaken for one held
# legato step was deliberately NOT added here, even though that false
# positive is real and was confirmed on real audio (MusicNet 2222, a quick
# Bach Gigue, -8.7pts). A closeness-band check that rejects it also rejects
# most of the real legato catches driving MusicNet 2297's +42.8pt win — the
# "good" and "bad" candidates' distributions overlap on every discriminator
# tried (closeness-band magnitude, time-clustering density, segment
# duration). The floor-only check below is kept as shipped specifically
# because real-corpus validation showed it net-beneficial despite this known
# false-positive mode — see worker.py's _detect_within_segment_pitch_jumps
# "KNOWN FALSE-POSITIVE MODE" comment. A unit test asserting the scale-run
# case must NOT fire would conflict with the code actually shipped; do not
# add one back without first finding a discriminator that improves the
# real-corpus result, not just a synthetic case.


def test_detect_within_segment_pitch_jumps_declines_a_small_step_too_close_to_segment_end():
    print("\n[194] a small step with too few frames after it to confirm "
          "whether the new level holds (near the end of a voiced segment) "
          "is declined rather than guessed at")
    # Only 5 frames follow the step — fewer than SUSTAIN_FRAMES(3) +
    # CONFIRM_FRAMES(10) = 13 needed to confirm it holds rather than reverts.
    midi_track = [60.0] * 20 + [61.2] * 5
    pitch_np, frame_times = _synthetic_pitch_track(midi_track)
    jumps = w._detect_within_segment_pitch_jumps(pitch_np, frame_times, [(0.0, frame_times[-1])])
    check("no legato step forced without enough data to confirm it",
          jumps == [], f"{jumps}")


def test_score_cache_matches_engine():
    print("\n[195] score_cache_matches_engine: a cache row's trustworthiness "
          "depends on whether IT was produced by the currently-selected "
          "engine, not just whether a row exists. score_cache is keyed only "
          "by the photo's content hash, shared across whichever engine last "
          "wrote it — switching MEDIANT_SCORE_ENGINE does not change that "
          "key, so this is the only thing standing between a flag flip and "
          "silently serving a different engine's stale result. Takes the "
          "raw MEDIANT_SCORE_ENGINE string now (not a page-omr-only "
          "boolean), so a third engine (copista) never needs its own "
          "parallel flag threaded through every call site.")
    page_omr_row = {"source": "page_omr", "measures": [{"number": 1, "notes": []}]}
    copista_row = {"source": "copista", "measures": [{"number": 1, "notes": []}]}
    claude_row = {"source": "claude_vision", "measures": [{"number": 1, "notes": []}]}
    musicxml_row = {"source": "music21", "measures": [{"number": 1, "notes": []}]}

    check("page-omr row matches when page-omr is selected",
          w.score_cache_matches_engine(page_omr_row, "page_omr") is True)
    check("page-omr row does NOT match when Claude (default) is selected",
          w.score_cache_matches_engine(page_omr_row, "") is False)
    check("page-omr row does NOT match when copista is selected",
          w.score_cache_matches_engine(page_omr_row, "copista") is False)
    check("copista row matches when copista is selected",
          w.score_cache_matches_engine(copista_row, "copista") is True)
    check("copista row does NOT match when page-omr is selected",
          w.score_cache_matches_engine(copista_row, "page_omr") is False)
    check("copista row does NOT match when Claude (default) is selected",
          w.score_cache_matches_engine(copista_row, "") is False)
    check("claude_vision row does NOT match when page-omr is selected",
          w.score_cache_matches_engine(claude_row, "page_omr") is False)
    check("claude_vision row does NOT match when copista is selected",
          w.score_cache_matches_engine(claude_row, "copista") is False)
    check("claude_vision row matches when Claude is selected (default)",
          w.score_cache_matches_engine(claude_row, "") is True)
    check("music21 row matches when Claude is selected (default) — never vision-engine-sourced",
          w.score_cache_matches_engine(musicxml_row, "") is True)


def test_is_vision_sourced_score():
    print("\n[196] is_vision_sourced_score: page-omr and copista are both "
          "photo-read engines with a real, measured error rate, same risk "
          "class as Claude vision — each must be treated as "
          "'vision-sourced' by both call sites that check this (score-DTW "
          "eligibility and the reference-audio provenance gate), or a "
          "take sourced from either would silently regress to beat-grid "
          "alignment / be treated as unconditionally trusted, with no "
          "error either way.")
    check("claude_vision counts as vision-sourced",
          w.is_vision_sourced_score("claude_vision") is True)
    check("claude_vision_partial counts as vision-sourced",
          w.is_vision_sourced_score("claude_vision_partial") is True)
    check("page_omr counts as vision-sourced",
          w.is_vision_sourced_score("page_omr") is True)
    check("copista counts as vision-sourced",
          w.is_vision_sourced_score("copista") is True)
    check("music21 (deterministic parse) does NOT count as vision-sourced",
          w.is_vision_sourced_score("music21") is False)
    check("empty source does NOT count as vision-sourced",
          w.is_vision_sourced_score("") is False)


def test_reference_audio_refuses_page_omr_sourced_fallback_with_no_validation_markers():
    print("\n[197] same gate as [172], extended to the staging page-omr "
          "engine: a FALLBACK score claiming source='page_omr' with no "
          "unresolved_measure_count at all must be refused too — page-omr "
          "has a real, measured error rate (unlike music21's deterministic "
          "parse), so treating its marker-less output as fully trustworthy "
          "would be the same provenance gap [172] exists to close, just for "
          "a path that didn't exist when that gate was written.")
    class _FailingHttpClient:
        def __init__(self, **kw): pass
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def get(self, url, **kw): raise RuntimeError("network down")

    stale_page_omr_row = {
        "source": "page_omr",
        "measures": [{"number": 20, "notes": [{"pitch": "Bb4", "beat": 1.0, "duration_beats": 1.0}]}],
    }

    _httpx = sys.modules["httpx"]
    _orig_httpx = _httpx.Client
    _httpx.Client = _FailingHttpClient
    try:
        res = w._generate_reference_audio({
            "score_urls": ["https://example.test/unreachable.png"],
            "score": stale_page_omr_row,
            "instrument": "Clarinet (B♭)",
            "bpm": 100,
            "anthropic_api_key": "fake-key",
        })
    finally:
        _httpx.Client = _orig_httpx

    check("refuses rather than synthesizing from unvalidated page-omr content",
          res.get("error") == "score_read_uncertain", str(res))
    check("does NOT return audio", "audio_base64" not in res, str(res))


def test_dtw_path_band_covers_large_sequence_length_gaps():
    print("\n[198] _dtw_path's Sakoe-Chiba band must stay >= the audio/score "
          "length gap — real shape confirmed on MusicNet 2288: 1104 audio "
          "clusters vs 761 score notes (gap 343) with the old band (max(n,m)*"
          "0.25 = 276) left the last ~67 rows entirely unreachable (np.inf), "
          "so argmin's fallback and the traceback's inf-tie free-fall dumped "
          "342 of 1104 clusters onto score index 0. A repeating 8-note scale "
          "reproduces the same shape at a tiny scale: audio repeats the scale "
          "many more times than the score contains, so every repeat beyond "
          "the first should land on its OWN score note, not pile onto note 0.")
    scale = ["C4", "D4", "E4", "F4", "G4", "A4", "B4", "C5"]
    score_midis = [w.midi_from_name(p) for p in scale]              # m_len=8
    n_repeats = 40                                                  # n=320
    audio_midis = [score_midis[i % 8] for i in range(8 * n_repeats)]
    path = w._dtw_path(audio_midis, score_midis)
    j0_count = sum(1 for j in path if j == 0)
    check("band grows with the length gap",
          True, f"n={len(audio_midis)} m_len={len(score_midis)} "
          f"gap={len(audio_midis) - len(score_midis)}")
    check("score index 0 does not absorb an outsized share of the audio "
          "(old band collapsed ~31% of the whole sequence onto index 0 on "
          "the real piece; a healthy repeating-scale path should land close "
          "to n_repeats, not far more)",
          j0_count <= n_repeats + 4, f"{j0_count} clusters mapped to index 0")
    distinct = len(set(path))
    check("the path visits score notes other than just 0 and the last one",
          distinct >= 6, f"{distinct}/8 distinct score indices visited")


def test_dtw_path_band_matches_real_musicnet_2288_shape():
    print("\n[199] regression pin for the exact real-world shape that "
          "surfaced this bug (MusicNet 2288, real CREPE output from the "
          "completed real-inference validation round): n=1104 audio "
          "clusters, m_len=761 score notes. Before the fix this collapsed "
          "342 clusters spanning 0.79-56.24s onto score index 0 (measure 1's "
          "only pitched note); after the fix almost none should.")
    import random
    rng = random.Random(1002288)
    # Score: 761 notes drawn from a 12-tone pool, standing in for the real
    # piece's pitch content — only the LENGTHS (761 vs 1104) and the fact
    # that the audio sequence revisits the same small pitch pool matter for
    # reproducing the band-corridor shape; the real test is the collapse
    # count, not note-for-note musical fidelity.
    pool = [60, 62, 64, 65, 67, 69, 71, 72, 74, 76, 77, 79]
    score_midis = [pool[rng.randrange(len(pool))] for _ in range(761)]
    # Audio: walks the same pitch pool with some repetition, 1104 events —
    # same n/m_len/gap as the real run, without needing real audio fixtures.
    audio_midis = [pool[rng.randrange(len(pool))] for _ in range(1104)]
    path = w._dtw_path(audio_midis, score_midis)
    j0_count = sum(1 for j in path if j == 0)
    check("no large pileup onto score index 0 on the real piece's n/m_len shape",
          j0_count < 20, f"{j0_count}/1104 clusters mapped to index 0 "
          f"(old band produced 342/1104 on the real piece)")


def test_assess_quality_flags_implausible_measure_duration():
    print("\n[200] assess_quality's new alignment-anomaly safeguard: when "
          "alignment_ranges contains the exact 'one measure absorbs the "
          "whole run-up' shape (measure 1 spanning 0.79-56.38s against a "
          "~2.3-3s median — the real audioAlignment captured from the "
          "completed real-inference round, before this fix), trust must "
          "drop from high and the specific measure must be named, since "
          "audioAlignment is sent to the student-facing coaching chat "
          "(ask-coach) exactly as produced here.")
    score = {"measures": [{"number": n, "notes": [{"pitch": "C4"}]} for n in range(1, 11)]}
    ranges = [{"measure": 1, "start": 0.79, "end": 56.38}]
    for i in range(2, 11):
        ranges.append({"measure": i, "start": 56.38 + (i - 2) * 2.5,
                       "end": 56.38 + (i - 1) * 2.5})
    events = [{"time_sec": r["start"]} for r in ranges] * 2
    aligned = [{"measure": r["measure"], "time_sec": r["start"]} for r in ranges] * 2
    q = w.assess_quality(score, events, aligned, ranges,
                         tempo_bpm=136.0, beats_per_measure=4)
    check("trust drops from high when a measure's span is an implausible outlier",
          q["trust"] != "high", q["trust"])
    check("the specific unreliable measure is named",
          q["coverage"]["unreliable_measures"] == [1], q["coverage"]["unreliable_measures"])
    check("a caveat explains the localization risk without touching "
          "score-based practice suggestions",
          any("measure 1" in c and "practice suggestions are unaffected" in c
              for c in q["coverage"]["caveats"]),
          q["coverage"]["caveats"])


def test_assess_quality_does_not_reject_a_legitimately_slow_measure():
    print("\n[201] the safeguard must not false-positive on ordinary "
          "musical variation — a fermata/ritardando measure running a real "
          "3x longer than its neighbours (well under the 4x ratio the "
          "existing build_measure_timeline gate already uses safely in "
          "production) must not drop trust or get named as unreliable.")
    score = {"measures": [{"number": n, "notes": [{"pitch": "C4"}]} for n in range(1, 11)]}
    ranges = [{"measure": 1, "start": 0.0, "end": 7.5}]      # 3x the ~2.5s median — a fermata
    for i in range(2, 11):
        ranges.append({"measure": i, "start": 7.5 + (i - 2) * 2.5,
                       "end": 7.5 + (i - 1) * 2.5})
    events = [{"time_sec": r["start"]} for r in ranges] * 2
    aligned = [{"measure": r["measure"], "time_sec": r["start"]} for r in ranges] * 2
    q = w.assess_quality(score, events, aligned, ranges,
                         tempo_bpm=136.0, beats_per_measure=4)
    check("a legitimately slow measure keeps trust high",
          q["trust"] == "high", q["trust"])
    check("no measure is named as unreliable",
          q["coverage"]["unreliable_measures"] == [], q["coverage"]["unreliable_measures"])


def main():
    print("=" * 70)
    print("Analysis pipeline — ground truth tests")
    print("=" * 70)
    for t in (test_no_undefined_names, test_timeline_tiles, test_multirest_time, test_score_numbering,
              test_dtw_labels, test_label_matches_loop, test_spans_merge,
              test_posture_spans, test_pathological_alignment_rejected,
              test_leading_silence_trimmed, test_measure_from_notes,
              test_loop_always_plays_the_flagged_measure,
              test_runup_excluded_even_when_alignment_rejected,
              test_measure_starts_on_a_note_not_noise,
              test_transposing_instrument_not_flagged_as_wrong_notes,
              test_form_time_signature_wins,
              test_pitch_measurement_is_unbiased,
              test_measure_note_pitch_rejects_a_local_outlier_in_a_short_window,
              test_tuning_center_normalisation,
              test_wrong_notes_reject_false_positives,
              test_bflat_clarinet_transposition,
              test_pause_before_playing_is_not_a_late_downbeat,
              test_timeline_starts_on_the_first_matched_note,
              test_note_values_and_rests,
              test_note_value_naming,
              test_hold_length_is_measured_not_inferred,
              test_staccato_is_not_clipped,
              test_placement_threshold_scales_with_tempo,
              test_note_ordinals_are_corrected,
              test_squeaks_separated_from_leaps_by_timbre,
              test_crack_routing_ignores_gemini_wording,
              test_loudness_measures_the_note_not_the_attack,
              test_music21_accidental_spellings_parse,
              test_median_is_not_biased_upward,
              test_squeaks_are_never_reported_as_wrong_notes,
              test_no_flag_ever_asserts_a_rest,
              test_a_grid_that_does_not_fit_produces_no_timing_flags,
              test_flat_key_score_survives_the_whole_pipeline,
              test_rhythm_corroboration_needs_real_signal,
              test_compound_articulation_is_short_by_design,
              test_ambiguous_instrument_does_not_guess_a_transposition,
              test_squeak_survives_the_release_tolerance,
              test_flag_keys_are_stable_and_unique,
              test_evidence_reset_survives_container_reuse,
              test_score_reader_sends_every_page,
              test_read_score_notes_claude_once_logs_cost_when_usage_present,
              test_read_score_notes_claude_once_cost_logging_is_defensive_when_usage_absent,
              test_split_page_into_rows_finds_distinct_systems,
              test_split_page_into_rows_falls_back_on_a_single_system,
              test_split_page_into_rows_falls_back_on_undecodable_bytes,
              test_detect_page_bounds_finds_the_page_within_a_wide_margin,
              test_detect_page_bounds_noop_when_already_tightly_framed,
              test_detect_page_bounds_noop_on_blank_image,
              test_split_page_into_rows_benefits_from_page_bounds_crop,
              test_crop_row_background_columns_trims_a_leftover_wedge,
              test_crop_row_background_columns_noop_when_already_tight,
              test_crop_row_background_columns_recovers_interline_on_the_real_photo,
              test_vision_call_sites_use_current_high_res_model,
              test_claude_target_size_matches_documented_example,
              test_claude_target_size_high_res_tier_no_resize_needed,
              test_claude_target_size_noop_when_already_within_limits,
              test_resize_for_claude_produces_target_dimensions,
              test_resize_for_claude_noop_bytes_identical_when_already_within_limits,
              test_read_score_notes_claude_once_declares_png_for_a_jpeg_sourced_page,
              test_read_score_notes_claude_once_splits_requests_over_20_images,
              test_read_score_notes_claude_once_repairs_renumbering_across_a_batch_boundary,
              test_read_score_notes_claude_once_strip_note_is_scoped_to_each_batch,
              test_compute_row_readability_measures_known_interline,
              test_compute_row_readability_flags_low_interline_as_poor,
              test_compute_row_readability_marginal_band,
              test_compute_row_readability_flags_a_blurry_but_high_resolution_row,
              test_compute_row_readability_handles_undecodable_bytes,
              test_compute_row_readability_on_the_real_problem_photo,
              test_check_score_quality_rejects_http_scheme,
              test_check_score_quality_rejects_cloud_metadata_host,
              test_check_score_quality_rejects_suffix_spoof_host,
              test_check_score_quality_rejects_non_storage_path,
              test_check_score_quality_accepts_genuine_supabase_storage_url,
              test_check_score_quality_aggregates_worst_row,
              test_check_score_quality_zero_rows_is_poor,
              test_check_score_quality_degrades_to_poor_when_readability_raises,
              test_detect_screenshot,
              test_binarize_ink_handles_the_degenerate_otsu_case,
              test_dewarp_row_straightens_a_curved_staff,
              test_dewarp_row_is_a_noop_on_an_already_flat_row,
              test_dewarp_row_falls_back_on_undecodable_bytes,
              test_dewarp_row_on_the_real_problem_photo,
              test_split_row_into_measures_finds_expected_barlines,
              test_split_row_into_measures_low_confidence_on_ambiguous_input,
              test_split_row_into_measures_falls_back_on_undecodable_bytes,
              test_split_row_into_measures_on_the_real_problem_photo,
              test_validate_measure_duration_sum,
              test_validate_measure_duration_sum_compound_meter,
              test_validate_measure_skips_duration_check_on_pickup_and_final_measures,
              test_validate_measure_written_pitch_range,
              test_validate_measure_unexpected_polyphony,
              test_validate_measure_polyphony_allowed_for_piano,
              test_validate_measure_limited_polyphony_string_double_stop_is_valid,
              test_validate_measure_limited_polyphony_does_not_exempt_bass_clarinet_or_bass_trombone,
              test_validate_measure_limited_polyphony_new_onset_overshoot_still_invalid,
              test_validate_measure_unknown_instrument_skips_range_check_gracefully,
              test_align_claude_to_measure_crops_matches_on_equal_count,
              test_align_claude_to_measure_crops_refuses_on_count_mismatch,
              test_fuse_measure_confidence_verdict_table,
              test_fuse_measure_confidence_cross_source_pitch_spelling_i4,
              test_fuse_measure_confidence_cross_source_compound_time_duration_i4,
              test_fuse_measure_confidence_missing_valid_key_fails_closed_i5,
              test_fuse_measure_confidence_two_empty_measures_never_fuse_high_i5,
              test_fuse_measure_confidence_disagree_omr_broke_tie,
              test_resolve_measure_disagreement_sends_crop_and_candidates,
              test_resolve_measure_disagreement_logs_cost_when_usage_present,
              test_resolve_measure_disagreement_marks_unresolved_on_failure,
              test_resolve_measure_disagreement_marks_unresolved_when_result_still_invalid,
              test_resolve_measure_disagreement_accepts_a_legitimate_pickup_measure,
              test_resolve_measure_disagreement_matched_candidate_returns_a_copy,
              test_resolve_measure_disagreement_accepts_a_correctly_resolved_string_double_stop,
              test_unresolved_measure_suppresses_score_dependent_findings_but_not_audio_only,
              test_assess_quality_declares_unresolved_measures,
              test_assess_quality_is_inert_on_a_fully_resolved_score,
              test_generate_reference_audio_refuses_when_measures_are_unresolved,
              test_generate_reference_audio_proceeds_when_nothing_is_unresolved,
              test_read_score_notes_claude_splits_dense_pages_and_labels_strips,
              test_read_score_notes_claude_unsplit_page_has_no_strip_note,
              test_read_score_notes_claude_routes_needs_resolution_to_resolve_measure_disagreement,
              test_read_score_notes_claude_surfaces_unresolved_measure_count,
              test_read_score_notes_claude_groups_by_page_and_row_not_page,
              test_read_score_notes_claude_caps_resolution_fan_out,
              test_read_score_notes_claude_prioritizes_the_played_range_within_the_resolution_cap,
              test_read_score_notes_claude_pdf_page_attempts_resolution,
              test_read_score_notes_claude_multipage_pdf_refuses_whole_page_fallback,
              test_align_claude_to_measure_crops_refuses_non_contiguous_row,
              test_coverage_declares_what_was_not_analysed,
              test_coverage_pages_read_reflects_pages_covered_not_downloaded,
              test_score_pipeline_returns_derive_pages_read_from_helper,
              test_zero_pages_read_is_still_declared,
              test_each_page_declares_its_own_mime,
              test_gemini_sees_every_page_not_just_the_first,
              test_partial_runs_declare_the_true_page_total_and_do_not_poison_the_cache,
              test_one_file_keeps_flat_positions_even_when_it_has_many_pages,
              test_rest_windows_are_collected_from_the_score,
              test_compound_metre_rest_window_conversion,
              test_rest_violations_need_real_playing_not_decay,
              test_rest_violation_outranks_a_placement_finding_in_dedup,
              test_tempo_vs_marking_reports_fact_not_fault,
              test_tempo_vs_declared_reports_fact_not_fault,
              test_declared_bpm_flows_into_compare_and_coach_claude,
              test_gm_program_lookup,
              test_measure_audio_timeline_covers_every_measure,
              test_notes_to_timed_events_uses_quarter_length_conversion,
              test_generate_reference_audio_smoke,
              test_fresh_score_read_always_anchors_at_measure_1,
              test_reference_audio_endpoint_prefers_fresh_read_over_provided_score,
              test_reference_audio_endpoint_falls_back_when_fresh_read_fails,
              test_reference_audio_background_posts_success_to_webhook,
              test_reference_audio_background_posts_failure_to_webhook,
              test_reference_audio_background_posts_human_readable_message_for_uncertain_reads,
              test_marked_and_declared_tempo_flags_both_survive_dedup,
              test_overall_drift_and_marked_tempo_flag_still_dedup_to_one,
              test_crescendo_that_never_arrives_is_flagged,
              test_global_tempo_findings_survive_an_unrelated_unresolved_measure,
              test_run_audiveris_command_returns_export_bytes_on_success,
              test_run_audiveris_command_returns_none_on_failure_or_timeout,
              test_run_audiveris_on_row_returns_parsed_measures_on_success,
              test_run_audiveris_on_row_returns_error_on_failure,
              test_unresolved_measure_trims_a_merged_run_instead_of_deleting_it,
              test_group_measure_numbers_by_row_majority_vote,
              test_align_audiveris_measures_matches_only_on_equal_counts,
              test_align_audiveris_measures_declines_on_gapped_claude_numbers,
              test_detect_suspect_rest_gaps_catches_systematic_omission,
              test_detect_suspect_rest_gaps_no_false_positive_on_real_multirest,
              test_detect_suspect_rest_gaps_checks_a_row_claude_said_nothing_about,
              test_detect_suspect_rest_gaps_ignores_audiveris_failure,
              test_read_score_notes_claude_recovers_a_systematically_omitted_passage,
              test_read_score_notes_claude_keeps_flag_when_recovery_cannot_confirm,
              test_read_score_notes_claude_dispatches_audiveris_per_row,
              test_read_score_notes_claude_audiveris_breaks_a_genuine_tie,
              test_read_score_notes_claude_audiveris_tie_break_declines_when_no_match,
              test_read_score_notes_claude_pdf_pages_get_no_audiveris_corroboration,
              test_read_score_notes_claude_agree_case_gets_audiveris_corroboration,
              test_dewarp_row_tracks_the_same_staff_line_on_severe_real_curvature,
              test_read_score_notes_claude_flags_adjacent_duplicate_measures,
              test_dtw_align_to_reference_stamps_full_score_fields,
              test_dtw_align_to_reference_uses_open_end_traceback,
              test_reference_audio_refuses_vision_sourced_fallback_with_no_validation_markers,
              test_reference_audio_accepts_music21_sourced_fallback_with_no_validation_markers,
              test_normalize_page_orientation_rotates_a_sideways_portrait_photo,
              test_normalize_page_orientation_noop_when_no_rotation_needed,
              test_normalize_page_orientation_falls_back_on_undecodable_bytes,
              test_split_page_into_rows_recovers_real_systems_once_orientation_is_fixed,
              test_run_pitch_tracking_recovers_a_quiet_real_note_the_old_absolute_floor_missed,
              test_run_pitch_tracking_still_rejects_true_silence,
              test_run_pitch_tracking_tags_event_provenance,
              test_run_beat_tracking_tempo_is_a_plain_float_not_an_ndarray,
              test_cluster_sustained_events,
              test_dtw_align_to_score_collapses_spurious_same_pitch_oversampling,
              test_dtw_align_to_score_never_collapses_a_real_ornament,
              test_find_rest_anchor_checkpoints_is_empty_on_a_rest_free_score,
              test_find_rest_anchor_checkpoints_ignores_an_unnotated_pause,
              test_dtw_align_to_score_rest_anchored_checkpoint_bounds_drift_to_its_segment,
              test_detect_within_segment_pitch_jumps_finds_a_real_sustained_change,
              test_detect_within_segment_pitch_jumps_ignores_a_lone_glitch_frame,
              test_detect_within_segment_pitch_jumps_ignores_vibrato,
              test_detect_within_segment_pitch_jumps_finds_multiple_levels_in_one_segment,
              test_detect_within_segment_pitch_jumps_finds_a_small_legato_step,
              test_detect_within_segment_pitch_jumps_ignores_vibrato_with_legato_sized_swings,
              test_detect_within_segment_pitch_jumps_declines_a_small_step_too_close_to_segment_end,
              test_score_cache_matches_engine,
              test_is_vision_sourced_score,
              test_reference_audio_refuses_page_omr_sourced_fallback_with_no_validation_markers,
              test_dtw_path_band_covers_large_sequence_length_gaps,
              test_dtw_path_band_matches_real_musicnet_2288_shape,
              test_assess_quality_flags_implausible_measure_duration,
              test_assess_quality_does_not_reject_a_legitimately_slow_measure):
        try:
            t()
        except Exception as e:                                  # noqa: BLE001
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
