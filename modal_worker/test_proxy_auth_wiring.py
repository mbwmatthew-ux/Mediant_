#!/usr/bin/env python3
"""
MEDIANT -- P0 Production Security Directive, Phase B static regression check.

Modal's requires_proxy_auth flag has no local-mock-testable runtime
behavior (it's enforced by Modal's own infrastructure, not this process),
so this is a source-level guard: confirms the three named paid-inference
entrypoints carry requires_proxy_auth=True, and that check_score_quality
(deliberately public, its own allowlist) was NOT touched. Catches an
accidental removal/regression in review, not a live auth bypass -- that
needs a real deployed check (see Phase B/C report).

Run: python3 modal_worker/test_proxy_auth_wiring.py
"""
import re
import sys
import os

ROWS = []


def check(name, expect, ok, detail=""):
    ROWS.append((name, expect, ok, detail))


src = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "worker.py")).read()

PAID_INFERENCE_ENDPOINTS = ["analyze", "analyze_async", "generate_reference_audio_async", "preview_score"]
DELIBERATELY_PUBLIC = ["check_score_quality"]

for fn_name in PAID_INFERENCE_ENDPOINTS:
    # Find the @modal.fastapi_endpoint(...) line immediately preceding
    # "def {fn_name}(" and confirm it carries requires_proxy_auth=True.
    m = re.search(
        r'@modal\.fastapi_endpoint\(([^)]*)\)\s*\ndef ' + re.escape(fn_name) + r'\(',
        src,
    )
    check(f"{fn_name}: has a fastapi_endpoint decorator immediately above its def",
          "found", m is not None, "" if m else "decorator not found directly above def")
    if m:
        check(f"{fn_name}: requires_proxy_auth=True is set",
              "requires_proxy_auth=True", "requires_proxy_auth=True" in m.group(1), m.group(1))

for fn_name in DELIBERATELY_PUBLIC:
    m = re.search(
        r'@modal\.fastapi_endpoint\(([^)]*)\)\s*\ndef ' + re.escape(fn_name) + r'\(',
        src,
    )
    check(f"{fn_name}: deliberately left public (its own allowlist protects it) -- not touched",
          "requires_proxy_auth NOT set", m is not None and "requires_proxy_auth" not in m.group(1),
          m.group(1) if m else "not found")

# ── report ──
width = max(len(r[0]) for r in ROWS) + 2
print("\n" + "=" * (width + 50))
print("PROXY-AUTH WIRING (STATIC)".ljust(width) + "EXPECTED".ljust(30) + "RESULT")
print("=" * (width + 50))
bad = 0
for name, exp, ok, detail in ROWS:
    mark = "ok  " if ok else "MISS"
    if not ok:
        bad += 1
    print(f"{name.ljust(width)}{str(exp).ljust(30)}{mark}  {detail}")
print("=" * (width + 50))
print(f"{len(ROWS) - bad}/{len(ROWS)} checks passed")
sys.exit(1 if bad else 0)
