"""
Mediant Python Worker — Modal.com deployment.

Handles two tasks:
  1. Audio transcription via CREPE (neural pitch detection, sub-semitone accuracy)
  2. Beat tracking via librosa
  3. MusicXML parsing via music21 (when a structured score is provided)

Exposes a single HTTPS endpoint:
  POST /analyze
  Body: {
    video_url: str,          # signed URL to download video/audio from
    score_url?: str,         # signed URL for MusicXML/MIDI score (optional)
    score_mime?: str,        # "application/vnd.recordare.musicxml+xml", "audio/midi", etc.
    instrument: str,
    start_measure: int,
    time_sig?: str,          # e.g. "4/4", "12/8" — hint only; music21 reads from score
  }
  Response: {
    audio: AudioResult,
    score?: ScoreResult,     # only if score_url was provided and parsed successfully
    beats: BeatResult,
    error?: str
  }
"""

import modal
import os
import threading

app = modal.App("mediant-worker")

# Staging-only, build-time-only toggle for page-omr specifically: baked
# into the image ONLY when MEDIANT_BUILD_SCORE_ENGINE=page_omr is set in
# the LOCAL shell that runs `modal deploy` (never set by deploy.sh/
# production deploys). This is distinct from the runtime
# MEDIANT_SCORE_ENGINE check inside _score_pipeline/read_score_notes_for_
# review — that one reads the deployed container's own environment,
# which this line is what actually populates for a staging deploy.
# Deliberately NOT read via Modal Secrets: every existing @app.function
# in this file takes zero `secrets=[...]`, and a secret lookup that
# doesn't exist in an environment is unnecessary risk to add to a
# decorator production also uses. Baking a plain env var into the image,
# built only for the staging deploy invocation, touches nothing
# production depends on.
#
# copista is NOT gated by this flag — see "MEDIANT — P0: Make First-Time
# Sheet-Music Analysis Affordable" (2026-11-29): copista is now the
# PRODUCTION DEFAULT score-reading engine for visual (photo/PDF) scores
# (unset MEDIANT_SCORE_ENGINE at runtime now means copista, not Claude
# vision — see _score_pipeline/read_score_notes_for_review's own fallback),
# so its install moved into the unconditional image build below, same as
# every other always-needed dependency. page-omr remains staging-only/
# experimental (never the default) and stays gated behind this flag.
_STAGING_BUILD_SCORE_ENGINE = os.environ.get("MEDIANT_BUILD_SCORE_ENGINE", "").strip().lower()

image = (
    modal.Image.debian_slim(python_version="3.11")
    .apt_install(
        "curl",
        "ca-certificates",
        "ffmpeg",
        "libsndfile1",
        "libxtst6",
        "fluidsynth",
        "fluid-soundfont-gm",
        # git/poppler-utils: needed by copista-28m/copisteria (see the
        # unconditional copista install block below, after the main
        # .pip_install chain) — "git clone" for the model repo,
        # poppler-utils per copisteria's own documented system dependency
        # (not currently exercised by this adapter's per-page-image
        # invocation, same as before). Promoted here from the old
        # staging-only conditional now that copista is the production
        # default score-reading engine for visual scores, not an opt-in
        # experiment — every build needs these now, not just a
        # specially-flagged staging one.
        "git",
        "poppler-utils",
    )
    .run_commands(
        # Audiveris converts visual scores (PDF/images) into MusicXML/MXL.
        "curl -L -o /tmp/audiveris.deb https://github.com/Audiveris/audiveris/releases/download/5.10.2/Audiveris-5.10.2-ubuntu22.04-x86_64.deb && dpkg-deb -x /tmp/audiveris.deb / && if [ -x /opt/audiveris/bin/Audiveris ]; then ln -sf /opt/audiveris/bin/Audiveris /usr/local/bin/audiveris; elif [ -x /opt/audiveris/bin/audiveris ]; then ln -sf /opt/audiveris/bin/audiveris /usr/local/bin/audiveris; else find /opt -iname '*audiveris*' -maxdepth 4; exit 1; fi && audiveris -version && rm /tmp/audiveris.deb",
        # Install torch + torchaudio CPU-only together so torchaudio doesn't pull CUDA libs
        # Major-version ceilings only. These three were the ONLY unpinned audio
        # deps, and they are the ones that actually run pitch tracking — while
        # numpy is held below 2.0 just above. A future torch that requires numpy
        # 2.x would break the image build with nothing in the source to blame it
        # on. The ceilings cannot exclude any current 2.x/0.0.x release, so they
        # change nothing today and only stop a silent major-version jump.
        "pip install 'torch<3.0' 'torchaudio<3.0' --index-url https://download.pytorch.org/whl/cpu",
        "pip install 'torchcrepe<1.0'",
    )
    .pip_install(
        # Audio processing
        "librosa==0.10.2",
        "soundfile==0.12.1",
        "numpy>=1.24,<2.0",
        "scipy>=1.10",
        # Score parsing
        "music21==9.1.0",
        # PDF → PNG rendering for Gemini (so PDF scores work the same as image scores)
        "pymupdf==1.24.11",
        # Splitting a dense photographed score page into per-system row
        # crops before sending it to Claude vision (see split_page_into_rows)
        # — pinned explicitly rather than left as an implicit transitive
        # dependency, the exact class of gap that silently broke anthropic.
        "Pillow>=10.0,<11.0",
        # Reference-audio synthesis: builds MIDI from the parsed note list and
        # renders it via the fluidsynth binary installed above. pretty_midi's
        # .fluidsynth() method does `import fluidsynth` internally — that's
        # the separate pyFluidSynth package (ctypes bindings to libfluidsynth,
        # which the apt `fluidsynth` package above provides as libfluidsynth3),
        # not pretty_midi itself. Omitting it makes .fluidsynth() raise
        # "fluidsynth() was called but pyfluidsynth is not installed." at
        # runtime — confirmed against pretty_midi 0.2.10's actual source
        # (pretty_midi/instrument.py's `try: import fluidsynth` guard) before
        # this fix, not guessed.
        "pretty_midi==0.2.10",
        "pyFluidSynth==1.3.3",
        # Utilities
        # Floor + major-version ceiling, same reasoning as the anthropic/torch
        # pins below/above: an unbounded fastapi[standard] is the exact
        # unpinned-dependency shape that silently broke anthropic on a
        # routine rebuild (2026-09-10) — closing the same gap here before it
        # bites the same way.
        "fastapi[standard]>=0.115,<1.0",
        "requests==2.31.0",
        "httpx==0.27.0",
        # AI SDKs (used in async full-pipeline)
        # Major-version ceiling only, same reasoning as the torch/torchaudio/
        # torchcrepe pins above: an unpinned "anthropic>=0.30.0" silently
        # resolved to 1.4.0 on a routine rebuild and broke
        # read_score_notes_claude's `client.messages.stream(...)` call
        # outright — "Messages.stream() got an unexpected keyword argument
        # 'temperature'" — with no code change on this side at all. (That
        # call has since dropped `temperature` entirely, for an unrelated
        # reason: claude-sonnet-5 itself rejects a non-default temperature
        # with a 400 — see _call_claude_score_batch. This SDK-pin incident
        # predates that and is about the SDK silently changing its
        # signature, not about the model.) Confirmed live (2026-09-10) via
        # Modal function logs, not guessed.
        # Every vision-based score read on a cache miss (main pipeline AND
        # reference-audio) silently failed and fell back to whatever stale
        # data existed, for however long this had been deployed.
        "anthropic>=0.30.0,<1.0.0",
    )
    .run_commands(
        # copista-28m / copisteria (modal_worker/copista_adapter.py) — the
        # DEFAULT score-reading engine for visual (photo/PDF) scores as of
        # "MEDIANT — P0: Make First-Time Sheet-Music Analysis Affordable"
        # (2026-11-29): unset MEDIANT_SCORE_ENGINE at runtime now means
        # copista, not Claude vision (see _score_pipeline/
        # read_score_notes_for_review's own fallback) — it costs Modal CPU
        # time only (no paid API call), already measured at an order of
        # magnitude below the $0.25 ceiling on real fixtures (Home Alone,
        # cello, trumpet — see this round's validation report), where a
        # from-scratch Claude-vision read of a dense page had been costing
        # $0.6-1.5+. Promoted from the old staging-only conditional
        # (previously gated behind MEDIANT_BUILD_SCORE_ENGINE) into the
        # unconditional image build: every deploy needs this venv to
        # exist now, not just an explicitly-flagged staging one.
        #
        # copisteria requires Python 3.12 — this image's base is 3.11 —
        # and declares its own unpinned numpy/torch/torchvision/
        # opencv-python, so it goes in its own venv exactly like Basic
        # Pitch's /opt/mediant-bp below (a separate interpreter, not a
        # shared install), for the same already-proven reason: this image
        # has three separate documented incidents of a shared-environment
        # install silently breaking an unrelated package (anthropic SDK,
        # torchvision ABI, transformers Dinov2 — see page-omr's own
        # staging-only block below for the full history). `uv` (not a
        # plain `python3 -m venv`, which would only ever give back THIS
        # image's own 3.11) is what provisions the actual 3.12
        # interpreter — Debian bookworm's default apt repos carry no
        # python3.12 package to install one from, and uv downloads a
        # standalone build itself.
        "pip install uv",
        "uv venv --python 3.12 /opt/mediant-copista",
        "uv pip install --python /opt/mediant-copista/bin/python3.12 "
        "torch torchvision --index-url https://download.pytorch.org/whl/cpu",
        "uv pip install --python /opt/mediant-copista/bin/python3.12 "
        "numpy pillow scipy opencv-python-headless",
        "git clone https://github.com/kobimusic/copisteria /opt/copisteria",
        "uv pip install --python /opt/mediant-copista/bin/python3.12 -e /opt/copisteria",
        # huggingface_hub runs under the MAIN image's python3 (3.11) below,
        # not the isolated copista venv — it was previously installed only
        # transitively as a page-omr dependency, which no longer holds now
        # that copista's weight download doesn't depend on page-omr being
        # built in the same image. Installed explicitly here instead of
        # relying on any other block to have pulled it in first.
        "pip install huggingface_hub",
        # Weights only (*.pt) — matches copisteria's own documented
        # `hf download ... --include "*.pt" --local-dir models`. models/
        # sits inside the cloned repo because copisteria's own pipeline
        # looks for it relative to the repository root (its README), not
        # relative to whatever directory a caller happens to run from.
        "python3 -c \"from huggingface_hub import snapshot_download; "
        "snapshot_download('kobimusic/copista-28m', local_dir='/opt/copisteria/models', "
        "allow_patterns=['*.pt'])\"",
    )
)
if _STAGING_BUILD_SCORE_ENGINE == "page_omr":
    # Only ever true for a staging deploy invocation that explicitly sets
    # MEDIANT_BUILD_SCORE_ENGINE=page_omr (see _STAGING_BUILD_SCORE_ENGINE's
    # definition above) — a production `modal deploy` never sets this, so
    # none of this block's build steps run for production's image at all.
    # MUST come before .add_local_python_source below — found live on the
    # second staging deploy attempt: Modal refuses any further build step
    # (.env included) after a local-file add unless that add uses
    # copy=True, since local-file adds are normally applied at container
    # startup, not image-build time.
    #
    # page-omr itself (the install, the torchvision force-reinstall, the
    # transformers pin, the checkpoint bake) used to run UNCONDITIONALLY
    # for every image build, including production's, even though the
    # runtime engine selection below was already gated. Found during an
    # earlier production-readiness audit (2026-10-31): the next ordinary
    # `modal deploy` to production — for any unrelated hotfix, with
    # MEDIANT_BUILD_SCORE_ENGINE never set — would have silently grown
    # production's image by page-omr's full dependency set and the 737MB
    # checkpoint, for a code path that image would never execute. Stays
    # gated here, tightened from "any truthy value" to exactly "page_omr"
    # now that copista (see the unconditional block above) is no longer
    # sharing this conditional — a production deploy that only wants
    # copista's cost benefit should never also pay page-omr's build/
    # runtime weight for a path it will never select.
    image = (
        image
        .run_commands(
            # page-omr (modal_worker/page_omr_adapter.py) — staging-only
            # alternate score-reading engine, selected via
            # MEDIANT_SCORE_ENGINE=page_omr; the production default
            # (unset) never imports this. Installed AFTER the audio/
            # utility .pip_install block above, not alongside the early
            # torch install — found live on the first real staging
            # deploy: installing page-omr before that block let its own
            # numpy/torch-adjacent pins get silently overwritten by the
            # LATER block's own numpy constraint (a reinstall, not a
            # no-op, confirmed in that deploy's build log), which broke
            # transformers' Dinov2Model import at runtime
            # ("ModuleNotFoundError: Could not import module
            # 'Dinov2Model'") even though the image built successfully —
            # a binary-ABI break, not a version-string conflict pip
            # itself would reject. Installing page-omr LAST makes it,
            # not an earlier unrelated block, the final word on every
            # package it shares a dependency with.
            #
            # Install page-omr FIRST, pin transformers SECOND — found
            # live on this deploy's third attempt: pinning transformers
            # BEFORE page-omr (as this file did until now) does not
            # stick. page-omr's own pyproject.toml only requires
            # transformers>=4.30.0, and installing it re-resolves the
            # whole dependency set, which pip is free to (and did,
            # confirmed in that build's log: "Successfully installed ...
            # transformers-5.22.1") satisfy by upgrading an
            # already-pinned, already-satisfying 4.46.3 to the newest
            # compatible release instead of leaving it alone. A pin is
            # only authoritative as the LAST command that touches a
            # package — exactly the ordering already proven to work
            # across 5 rounds of real inference in the isolated
            # validation venv (`pip install -e repo` then `pip install
            # "transformers==4.46.3"` afterward, never the reverse).
            #
            # The pin matters because transformers>=5.x silently breaks
            # `transformers.Dinov2Model` (confirmed directly in the
            # original benchmark round — the encoder collapses into a
            # repeated degenerate token regardless of input image or
            # checkpoint) — see
            # agent_workspace/PAGE_OMR_BENCHMARK_FINDINGS.md. Repo pinned
            # to the exact commit every validation number in
            # agent_workspace/PAGE_OMR_*.md was produced against.
            "pip install 'git+https://github.com/tobiashornbogen/page-omr.git@e369a44a8232ddcf0ddd915f7e07b19cdcb91b61'",
            # Found live, same deploy attempt as the transformers
            # reasoning above: page-omr's install also pulled in a
            # plain-PyPI torchvision-0.29.2 (torchvision>=0.15.0,
            # unpinned) with no relation to the CPU-specific torch+cpu
            # build installed earlier in this image — confirmed the
            # exact runtime break this caused: "RuntimeError: ...
            # operator torchvision::nms does not exist", a
            # torch/torchvision ABI mismatch (mixing a '+cpu' torch
            # build with a torchvision not built against it), not a
            # version-string conflict pip itself would reject. Same fix
            # as transformers: reinstall the whole CPU-matched
            # torch/torchaudio/torchvision trio from PyTorch's own CPU
            # index as the authoritative LAST word on the torch stack,
            # right before the transformers pin (which must stay last
            # of all — see above).
            # --force-reinstall --no-deps is required here, confirmed
            # live: without it pip printed "Requirement already
            # satisfied: torchvision<1.0 ... (0.29.2)" and left the
            # plain-PyPI build in place, since an unpinned "<1.0"
            # constraint is satisfied by ANY 0.x release regardless of
            # which index or torch build it was compiled against — a
            # version-range match, not a build match. torch/torchaudio
            # themselves are untouched (confirmed already correct:
            # "2.15.0+cpu"/"2.11.1+cpu" from the early install), so only
            # torchvision needs forcing.
            "pip install --force-reinstall --no-deps 'torchvision<1.0' --index-url https://download.pytorch.org/whl/cpu",
            "pip install 'transformers==4.46.3'",
            # Bake the checkpoint into the image at build time (staging
            # deployment plan, Option A —
            # agent_workspace/PAGE_OMR_STAGING_DEPLOYMENT_PLAN.md Section
            # 3) rather than downloading it on first request: removes
            # per-cold-start network time entirely, and avoids every
            # container independently hitting the HF Hub. huggingface_hub
            # is already installed above (as a copista dependency now,
            # previously as a page-omr one).
            "python3 -c \"from huggingface_hub import snapshot_download; "
            "snapshot_download('tobiashornbogen/page-omr-a1-kern')\"",
        )
        .env({"MEDIANT_SCORE_ENGINE": _STAGING_BUILD_SCORE_ENGINE})
    )

# Staging-only, build-time-only toggle for the MEDIANT_ANALYSIS_V2_ENABLED
# runtime path (_run_analysis_v2 below): adds partitura + parangonar (the
# score/alignment side, pure-Python-ish, no ABI pins — safe in the main
# image) plus a SEPARATE venv at /opt/mediant-bp/ for Basic Pitch.
#
# Basic Pitch is isolated in its own venv deliberately, not merely as a
# leftover from local dev: basic-pitch's own PyPI metadata conditionally
# requires `tensorflow-macos<2.15.1` on Darwin and plain
# `tensorflow<2.15.1,>=2.4.1` on Linux UNLESS installed with the `[onnx]`
# extra, which pulls `onnxruntime` instead (confirmed via basic-pitch
# 0.4.0's requires_dist on PyPI, not assumed). On macOS this container's
# local-dev counterpart actually runs via a THIRD path, CoreML
# (`coremltools`, basic-pitch's Darwin default) — confirmed directly by
# listing the installed local venv's packages (`coremltools` present, no
# tensorflow at all) and basic_pitch/inference.py's backend dispatch.
# CoreML cannot execute on any Linux container, Modal's included, so
# `[onnx]` is not a stylistic substitution — it is the only one of
# basic-pitch's own first-party backends (CoreML/TF/ONNX, all three
# serializations of the SAME trained ICASSP-2022 model, shipped together
# inside the basic-pitch wheel at basic_pitch/saved_models/icassp_2022/)
# that runs on this platform at all. This satisfies "preserve the existing
# inference code/model, do not switch runtime or model to simplify
# packaging" (MEDIANT -- AUTHORIZE STAGING IMAGE FIX AND CANARY, Task 1.4-5):
# the predict() call, preprocessing, and model weights are unchanged;
# only basic-pitch's own platform-conditional backend selection differs,
# which is unavoidable and not a Mediant packaging choice.
#
# The dedicated venv (rather than adding basic-pitch straight to the main
# pip_install block) is kept anyway, matching the directive's explicit
# instruction: this image has THREE separate documented incidents of a
# shared-environment install silently breaking an unrelated package
# (anthropic SDK, torchvision ABI, transformers Dinov2 -- see the
# page-omr block's comments above), so isolating a new, independently-
# versioned dependency behind its own interpreter is cheap insurance even
# though no currently-known version conflict forces it (basic-pitch's own
# floor-only numpy>=1.18/scipy>=1.4.1 are compatible with this image's and
# partitura/parangonar's pins either way).
_STAGING_BUILD_ANALYSIS_V2 = os.environ.get("MEDIANT_BUILD_ANALYSIS_V2", "").strip().lower()
if _STAGING_BUILD_ANALYSIS_V2:
    image = (
        image
        .pip_install(
            # Exact versions already validated this week in
            # local_e2e_integration_harness.py / _run_analysis_v2's design
            # (agent_workspace/LIMITED_STAGING_CANARY_2026-11-08.md).
            "partitura==1.9.0",
            "parangonar==3.4.1",
        )
        .run_commands(
            # Separate interpreter, not a package namespace trick -- this
            # exactly mirrors score_conditioned_error_classifier.py's local
            # BP_PY/subprocess design, so _run_analysis_v2's subprocess call
            # is unchanged code, just pointed at a container path instead of
            # a developer machine's cache dir (see MEDIANT_BP_PYTHON below).
            "python3 -m venv /opt/mediant-bp",
            "/opt/mediant-bp/bin/pip install --upgrade pip",
            "/opt/mediant-bp/bin/pip install 'basic-pitch[onnx]==0.4.0'",
        )
        # Also bakes the RUNTIME flag that run_full_analysis actually reads
        # (MEDIANT_ANALYSIS_V2_ENABLED) -- same pattern as
        # MEDIANT_BUILD_SCORE_ENGINE baking MEDIANT_SCORE_ENGINE just above.
        # Without this line a staging deploy would build all of V2's deps
        # but never actually route any request to _run_analysis_v2.
        # Production never sets MEDIANT_BUILD_ANALYSIS_V2, so this entire
        # block -- including this env bake -- is absent from every
        # production image.
        .env({"MEDIANT_BP_PYTHON": "/opt/mediant-bp/bin/python3",
              "MEDIANT_ANALYSIS_V2_ENABLED": "1"})
    )

# page_omr_adapter.py, copista_adapter.py, basic_pitch_runner.py, and
# score_practice_analysis.py are sibling modules (not pip packages), so
# they need an explicit add — `modal deploy modal_worker/worker.py` does
# not auto-mount sibling files in this Modal client version. Each of
# page_omr_adapter/copista_adapter/basic_pitch_runner is mounted
# unconditionally (each is a small module with no heavy top-level imports
# — see their own docstrings; the heavy work happens behind a lazy
# model-load or a subprocess into an isolated venv, not at import time) so
# their respective `from ... import ...` call sites never fail on
# ModuleNotFoundError even when this particular build didn't bake that
# engine's venv/checkpoint; each adapter's own existence/path check still
# gates actual execution (run_copista_page's os.path.exists on the copista
# venv, basic_pitch_runner's BP_PY check). score_practice_analysis runs
# unconditionally in the real V1 path (see analyze_score_for_practice call
# sites) and was missing from this list once — confirmed via a live canary
# deploy's pipeline_debug ("score_practice: FAILED No module named
# 'score_practice_analysis'"), not merely suspected.
# Added last (after the conditional .env above) so neither adapter module's
# import is affected by image-layer caching, and so no build step ever
# follows a local add.
image = image.add_local_python_source(
    "page_omr_adapter", "copista_adapter", "basic_pitch_runner",
    "alignment_helpers", "score_practice_analysis",
)

# ── Per-analysis paid-call budget (P0 cost-control fix, 2026-11-26) ───────────
# Root cause of a real overspend: a take whose two independent score reads
# disagreed heavily (47 vs 43 measures) drove 25 resolve_measure_disagreement
# calls -- already capped at _RESOLUTION_CALL_CAP, so the CALL COUNT was
# already bounded, but nothing bounded the DOLLAR cost, and several of those
# calls' real output ran close to their own max_tokens=2000 ceiling. Measured
# real spend on that one take: >=$1.28 in Claude calls alone, against an
# approved $0.25 cap.
#
# All four limits below are independently configurable (env var) and
# independently enforced -- a disagreement storm, an unusually large image,
# and a parallel-request race are three different failure shapes, so no
# single knob catches all of them:
#   1. Call count: MEDIANT_MAX_RESOLUTION_CALLS (resolution calls specifically;
#      the pre-existing _RESOLUTION_CALL_CAP stays as an outer ceiling).
#   2. Tokens per request: each call's own existing max_tokens/maxOutputTokens
#      ceiling, unchanged -- reused here as the worst-case output bound for
#      reservation, not modified.
#   3. Aggregate spend: MEDIANT_MAX_ANALYSIS_SPEND_USD, enforced by
#      PaidCallBudget below across every paid call in one analysis, Claude
#      and Gemini together.
#   4. Concurrency: PaidCallBudget.try_reserve is lock-protected, so two
#      threads racing for the same remaining budget can never both succeed
#      against stale state -- the check and the deduction are one atomic
#      operation, not read-then-write.
#
# Hardening pass, same day: the first version of this fix reserved input
# cost from a hand-rolled, deliberately padded ESTIMATE (num_images x
# Anthropic's documented 1568-token-per-image ceiling, or a flat 50,000
# for Gemini). That is a real worst-case bound, but it is not what the
# provider will actually charge, and $3.50 was sized specifically to
# tolerate that padding's slack -- which is itself an unsafe default: it
# authorizes roughly 14x the $0.25 the owner test was actually approved
# for, implicitly, every time this code runs. Replaced with REAL input
# counts from each provider's own (free, non-billed) token-counting
# endpoint -- Anthropic's client.messages.count_tokens, Gemini's
# :countTokens -- called with the exact messages/parts that will be sent,
# so the input side of the reservation is no longer a guess. If a count
# can't be obtained (network error, unexpected response shape), the call
# fails closed: no generation request is sent, and the caller's EXISTING
# degradation path runs (unresolved/error shape), same as an exhausted
# budget. The output side is unchanged and cannot be "counted" in
# advance by anyone -- it still reserves each call's own existing
# max_tokens/maxOutputTokens ceiling, the real worst case the API will
# ever return.
#
# $0.25 is the approved owner-test figure, not a production pricing
# target -- raising it is a separate, conscious decision (env var),
# never this code's default.
#
# Verified (test_cost_control.py, section 10, zero paid calls): at $0.25,
# with REAL counted input and the pipeline's own unchanged max_tokens
# ceilings, NEITHER path currently fits. One uncached score-batch read
# alone reserves ~$0.996 (max_tokens=64000 dominates); the cached path's
# Gemini call (~$0.10) plus the coaching call (~$0.25, max_tokens=16000)
# together exceed $0.25 too. This is not a bug to silently work around
# here (no max_tokens changes, no model swaps) -- it is the honest
# answer this hardening pass was asked to produce.
MEDIANT_MAX_ANALYSIS_SPEND_USD = float(os.environ.get("MEDIANT_MAX_ANALYSIS_SPEND_USD", "0.25"))
MEDIANT_MAX_RESOLUTION_CALLS = int(os.environ.get("MEDIANT_MAX_RESOLUTION_CALLS", "8"))

# generate_reference_audio_background's own fresh Claude-vision score read
# (read_score_notes_for_reference_audio, reached with no analysis in
# progress at all -- no take-level budget exists for it) reuses the exact
# same read_score_notes_claude/_call_claude_score_batch machinery as the
# main analysis path, at the exact same cost: the $0.996 single-batch
# reservation above applies here unchanged (same max_tokens=64000 ceiling,
# same prompt). Same conservative default as analysis -- deliberately NOT a
# bigger number sized to let it through, because there is no smaller,
# cheaper call shape for this read today (same honest "it doesn't fit"
# finding as MEDIANT_MAX_ANALYSIS_SPEND_USD's own comment, not a guess).
MEDIANT_MAX_REFERENCE_AUDIO_SPEND_USD = float(
    os.environ.get("MEDIANT_MAX_REFERENCE_AUDIO_SPEND_USD", "0.25"))

# claude-sonnet-5, standard pricing (the $2/$10 intro rate expired 2026-08-31).
CLAUDE_SONNET_5_INPUT_PER_TOKEN = 3.00 / 1_000_000
CLAUDE_SONNET_5_OUTPUT_PER_TOKEN = 15.00 / 1_000_000
# claude-haiku-5-5, standard tier pricing (<=100K-token prompts; this
# pipeline's calls are nowhere near that). Used by the coaching call only
# (see compare_and_coach_claude's CLAUDE_MODEL) -- "MEDIANT — Optimize the
# Actual Cost of Performance Analysis" (2026-11-29): a bounded, explicitly-
# approved real comparison (2 real production takes' already-evidenced
# facts, same prompt, Haiku vs. the real Sonnet output already shipped for
# those exact facts) found Haiku MORE compliant with this prompt's own
# explicit rules (no hedging language despite being told every issue is
# confirmed; titles within the stated word count; intonation titles
# correctly opening with "Sharp"/"Flat" instead of a forbidden cents
# number; far fewer notation terms not present in "observed") while
# costing roughly 40-45x less on these two real cases ($0.0007 vs. a real
# Sonnet cost of ~$0.03 on the smaller case; $0.0029 vs. ~$0.13 on the
# densest real case on file, 40 issues). Full comparison in AGENT_TASKS.md.
CLAUDE_HAIKU_5_5_INPUT_PER_TOKEN = 0.10 / 1_000_000
CLAUDE_HAIKU_5_5_OUTPUT_PER_TOKEN = 0.50 / 1_000_000
# gemini-2.5-flash, per this session's own verified research (see
# modal_worker/evaluate_gemini_crosscheck.py, same constants, same source).
GEMINI_FLASH_INPUT_PER_TOKEN = 0.30 / 1_000_000
GEMINI_FLASH_OUTPUT_PER_TOKEN = 2.50 / 1_000_000
# No hand-rolled per-image token constant here anymore (there was one,
# 1568, Anthropic's documented per-image ceiling at the standard tier) --
# whether that figure was accurate is now moot, since
# reserve_claude_call_budget counts the real input tokens for this exact
# request via Anthropic's own count_tokens endpoint instead of estimating
# from image count. Real counting is strictly better than checking a
# static assumption against reality once, so the assumption was removed
# rather than verified and kept.


class PaidCallBudget:
    """
    Thread-safe, per-analysis budget shared across every paid Claude/Gemini
    call. A call must reserve its own conservative worst-case cost BEFORE it
    is sent -- input tokens (counted or estimated) plus the request's own
    max-output-token ceiling, priced per model -- so concurrent calls can
    never jointly overspend: the check and the deduction happen under one
    lock, as a single atomic step, never a separate read followed by a
    separate write. `settle` reconciles each reservation against the real
    usage the provider returns once the call completes, releasing the
    (almost always positive) difference back to the pool; on the rare call
    where real usage exceeds the reservation, the overage is still charged,
    never silently absorbed.
    """

    def __init__(self, max_usd: float):
        self._lock = threading.Lock()
        self.max_usd = max_usd
        self._remaining_usd = max_usd
        self._spent_usd = 0.0

    def try_reserve(self, estimated_usd: float) -> bool:
        with self._lock:
            if estimated_usd > self._remaining_usd:
                return False
            self._remaining_usd -= estimated_usd
            return True

    def settle(self, reserved_usd: float, actual_usd: float) -> None:
        with self._lock:
            self._remaining_usd += (reserved_usd - actual_usd)
            self._spent_usd += actual_usd

    def remaining_usd(self) -> float:
        with self._lock:
            return self._remaining_usd

    def spent_usd(self) -> float:
        with self._lock:
            return self._spent_usd


def actual_claude_call_cost_usd(input_tokens: int, output_tokens: int,
                                 model: str = "claude-sonnet-5") -> float:
    """
    `model` defaults to claude-sonnet-5 so every PRE-EXISTING call site
    (score reads, resolution/recovery calls -- all still Sonnet) behaves
    identically without passing it. Only the coaching call (claude-haiku-5-5,
    see CLAUDE_HAIKU_5_5_INPUT_PER_TOKEN's own comment) passes a model
    explicitly. Before this, every Claude call -- regardless of which
    model it actually hit -- was priced at Sonnet's rate; that was
    harmless while only Sonnet was ever used, but would have silently
    OVERSTATED Haiku's real cost ~10-30x the moment this function started
    being called for it, hiding the real savings from both the admission
    gate and any later accounting of what a take actually costs.
    """
    if model == "claude-haiku-5-5":
        return (input_tokens * CLAUDE_HAIKU_5_5_INPUT_PER_TOKEN
                + output_tokens * CLAUDE_HAIKU_5_5_OUTPUT_PER_TOKEN)
    return (input_tokens * CLAUDE_SONNET_5_INPUT_PER_TOKEN
            + output_tokens * CLAUDE_SONNET_5_OUTPUT_PER_TOKEN)


def actual_gemini_call_cost_usd(input_tokens: int, output_tokens: int) -> float:
    return (input_tokens * GEMINI_FLASH_INPUT_PER_TOKEN
            + output_tokens * GEMINI_FLASH_OUTPUT_PER_TOKEN)


def reserve_claude_call_budget(client, model: str, messages: list, max_output_tokens: int,
                                budget: "PaidCallBudget | None") -> tuple[float, bool]:
    """
    Counts this exact request's real input tokens via Anthropic's own
    count_tokens endpoint (free, non-billed -- not the paid generation call)
    and reserves (counted input + the request's own max_output_tokens
    ceiling, the real worst case for output) against `budget`.

    Returns (reserved_usd, True) if the caller may proceed -- reconcile
    with budget.settle(reserved_usd, actual_cost) once the real call
    completes. Returns (0.0, False) if the caller must NOT send the
    request: either the count itself failed (fails closed -- an uncounted
    input is not a bounded one, so this is treated the same as "can't
    afford it", never as "assume it's fine") or the budget is exhausted.
    budget=None means no tracking is wanted at all -- always proceeds,
    exactly like the call looked before this fix existed.
    """
    if budget is None:
        return 0.0, True
    try:
        counted = client.messages.count_tokens(model=model, messages=messages)
        input_tokens = counted.input_tokens
    except Exception as e:
        print(f"[count_tokens] Claude input count failed — failing closed, no request sent: {e}")
        return 0.0, False
    reserved_usd = actual_claude_call_cost_usd(input_tokens, max_output_tokens, model=model)
    if not budget.try_reserve(reserved_usd):
        print(f"[count_tokens] budget exhausted (remaining=${budget.remaining_usd():.4f}, "
              f"this call's reservation=${reserved_usd:.4f}, counted input_tokens={input_tokens})")
        return 0.0, False
    return reserved_usd, True


def reserve_gemini_call_budget(parts: list, model: str, api_key: str, max_output_tokens: int,
                                budget: "PaidCallBudget | None") -> tuple[float, bool]:
    """
    Gemini's exact counterpart to reserve_claude_call_budget -- same
    fail-closed contract, same (reserved_usd, ok) return shape -- using
    Gemini's :countTokens endpoint (free, non-billed) on the exact
    `parts` that would be sent to :generateContent.
    """
    if budget is None:
        return 0.0, True
    import httpx
    try:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:countTokens?key={api_key}"
        with httpx.Client(timeout=30) as http_client:
            resp = http_client.post(url, json={"contents": [{"parts": parts}]})
        if not resp.is_success:
            raise RuntimeError(f"countTokens HTTP {resp.status_code}: {resp.text[:200]}")
        input_tokens = resp.json()["totalTokens"]
    except Exception as e:
        print(f"[count_tokens] Gemini input count failed — failing closed, no request sent: {e}")
        return 0.0, False
    reserved_usd = actual_gemini_call_cost_usd(input_tokens, max_output_tokens)
    if not budget.try_reserve(reserved_usd):
        print(f"[count_tokens] budget exhausted (remaining=${budget.remaining_usd():.4f}, "
              f"this call's reservation=${reserved_usd:.4f}, counted input_tokens={input_tokens})")
        return 0.0, False
    return reserved_usd, True


# ── Data types (dicts — no dataclasses so JSON-serializable naturally) ────────

MIDI_TO_NAME = [
    "C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"
]

VISUAL_SCORE_EXTENSIONS = (".pdf", ".png", ".jpg", ".jpeg", ".webp", ".tif", ".tiff")
VISUAL_SCORE_MIMES = {
    "application/pdf",
    "image/png",
    "image/jpeg",
    "image/jpg",
    "image/webp",
    "image/tiff",
    "image/heic",
    "image/heif",
}

def midi_to_scientific(midi: int) -> str:
    octave = (midi // 12) - 1
    name = MIDI_TO_NAME[midi % 12]
    return f"{name}{octave}"


def is_musicxml_score(score_mime: str, score_url: str) -> bool:
    score_mime_lower = (score_mime or "").lower()
    score_url_lower = (score_url or "").lower().split("?")[0]
    return (
        "musicxml" in score_mime_lower
        or "xml" in score_mime_lower
        or score_url_lower.endswith(".xml")
        or score_url_lower.endswith(".musicxml")
        or score_url_lower.endswith(".mxl")
    )


def is_visual_score(score_mime: str, score_url: str) -> bool:
    score_mime_lower = (score_mime or "").lower()
    score_url_lower = (score_url or "").lower().split("?")[0]
    return score_mime_lower in VISUAL_SCORE_MIMES or score_url_lower.endswith(VISUAL_SCORE_EXTENSIONS)


def page_mime_from_response(header_value: str | None, fallback_mime: str) -> str:
    """
    The media type of ONE downloaded score page, taken from its own download.

    Every page used to inherit `score_mime`, which is the type of the FIRST
    uploaded file. That was harmless while only file 0 was ever sent; now that
    every page goes into one vision request, a mixed upload (a JPEG photo plus a
    PNG screenshot, a PDF plus photos — the file input allows all of them with
    `multiple`) declared every page under the wrong type. A PNG labelled
    image/jpeg is a decode error, and JPEG bytes inside a `document` block is a
    hard 400: either one kills the whole call and yields zero measures.

    Storage returns the real type per object, so trust it — but only when it is
    a type we actually accept. Generic values like application/octet-stream, and
    the HTML of an expired-URL error page, must fall back rather than be sent on.
    """
    mime = (header_value or "").split(";")[0].strip().lower()
    if mime == "image/jpg":            # non-standard spelling; APIs want image/jpeg
        mime = "image/jpeg"
    if mime in VISUAL_SCORE_MIMES:
        return mime
    return fallback_mime


def _normalize_page_orientation(page_bytes: bytes) -> bytes:
    """
    Applies a photo's own EXIF orientation tag before anything else in this
    file ever looks at its pixels.

    Phone cameras are sensor-native landscape — a portrait photo is stored
    as landscape pixel data plus an EXIF orientation tag telling a viewer
    to rotate it for display; the pixels themselves are never physically
    rotated. PIL's Image.open() does not apply that tag, and nothing in
    this file did either, which means every row-detection and staff-line
    algorithm downstream (split_page_into_rows, dewarp_row,
    compute_row_readability, run_audiveris_on_row, even the whole-page
    image handed to Claude/Gemini) was implicitly assuming pixel rows run
    along the photo's true vertical axis. On an uncorrected portrait phone
    photo they don't — every one of those algorithms was scanning along
    the wrong axis for the overwhelming majority of real-world uploads.

    Confirmed on a real take's photo (a clean, well-engraved clarinet
    part — not a hard read for a human): uncorrected,
    split_page_into_rows fragmented 9 real staff systems into 17 unusable
    slivers (64-118px tall, several missing their own staff lines
    entirely), and Audiveris returned zero measures on every single one
    of them. Applying this fix alone, with no other change, recovered 8
    properly-bounded rows with real, periodic staff-line spacing detected
    on several — see test_split_page_into_rows_recovers_real_systems_
    once_orientation_is_fixed.

    Called ONCE, here, before a downloaded page's bytes enter `pages` —
    not inside split_page_into_rows or any other downstream function —
    so every consumer of a page's bytes sees the same correctly-oriented
    pixels without each needing its own fix.

    No-ops (returns input unchanged, never raises) whenever: the bytes
    don't decode as an image PIL can open (a PDF page, corrupt bytes —
    matching every other defensive helper in this file); or there is no
    EXIF orientation tag, or it's already 1 (normal) — avoiding a
    pointless re-encode, and any re-encode quality loss, on the
    overwhelming majority of pages that need no correction at all.
    """
    try:
        from PIL import Image, ImageOps
        import io

        img = Image.open(io.BytesIO(page_bytes))
        orientation = img.getexif().get(274)
        if orientation is None or orientation == 1:
            return page_bytes

        fixed = ImageOps.exif_transpose(img)
        fmt = (img.format or "PNG").upper()
        if fmt == "JPEG" and fixed.mode not in ("RGB", "L"):
            fixed = fixed.convert("RGB")
        buf = io.BytesIO()
        fixed.save(buf, format=fmt)
        return buf.getvalue()
    except Exception as e:
        print(f"[_normalize_page_orientation] failed, using page unchanged: {e}")
        return page_bytes


# Raw bytes we are willing to inline into a single Gemini request. base64 inflates
# by ~4/3, so 12 MiB of pages is roughly 16 MB on the wire — comfortably inside the
# ~20 MB inline-request ceiling with room for the prompt.
GEMINI_INLINE_BYTE_CAP = 12 * 1024 * 1024


def cap_inlined_pages(
    pages: list[tuple[bytes, str]], cap: int = GEMINI_INLINE_BYTE_CAP,
) -> tuple[list[tuple[bytes, str]], int]:
    """
    Trim an ordered page list to what fits in one inline request.

    Returns (kept, dropped). Order is never changed, so page N stays page N. The
    first page is kept even if it alone exceeds the cap: sending nothing is
    strictly worse than sending one page, and the request would have carried that
    page before this cap existed anyway.

    `dropped` is RETURNED rather than merely logged because the caller has to be
    able to state it in the student-facing coverage caveat. Quietly sending fewer
    pages than were uploaded and reporting nothing is precisely the defect this
    whole area exists to remove.
    """
    kept: list[tuple[bytes, str]] = []
    total = 0
    for i, (pg_bytes, pg_mime) in enumerate(pages):
        if i > 0 and total + len(pg_bytes) > cap:
            break
        kept.append((pg_bytes, pg_mime))
        total += len(pg_bytes)
    return kept, len(pages) - len(kept)


def sniff_score_kind(score_bytes: bytes, score_mime: str, score_url: str) -> str:
    """Classify score bytes as mxl, xml, visual, or unknown."""
    head = score_bytes[:64].lstrip()
    mime = (score_mime or "").lower()
    url = (score_url or "").lower().split("?")[0]
    if score_bytes[:4] == b"PK\x03\x04" or url.endswith(".mxl"):
        return "mxl"
    if head.startswith(b"<?xml") or head.startswith(b"<score-partwise") or head.startswith(b"<score-timewise"):
        return "xml"
    if is_musicxml_score(mime, url):
        return "xml"
    if head.startswith(b"%PDF"):
        return "visual"
    if score_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
        return "visual"
    if score_bytes[:3] == b"\xff\xd8\xff":
        return "visual"
    if score_bytes[:4] in (b"II*\x00", b"MM\x00*"):
        return "visual"
    if is_visual_score(mime, url):
        return "visual"
    return "unknown"


def score_suffix(score_bytes: bytes, score_mime: str, score_url: str) -> str:
    mime = (score_mime or "").lower()
    url = (score_url or "").lower().split("?")[0]
    if score_bytes[:4] == b"PK\x03\x04" or url.endswith(".mxl"):
        return ".mxl"
    if score_bytes[:64].lstrip().startswith(b"<?xml") or url.endswith((".xml", ".musicxml")):
        return ".musicxml"
    if score_bytes.startswith(b"%PDF") or "pdf" in mime or url.endswith(".pdf"):
        return ".pdf"
    if score_bytes.startswith(b"\x89PNG\r\n\x1a\n") or "png" in mime or url.endswith(".png"):
        return ".png"
    if score_bytes[:3] == b"\xff\xd8\xff" or "jpeg" in mime or "jpg" in mime or url.endswith((".jpg", ".jpeg")):
        return ".jpg"
    if "webp" in mime or url.endswith(".webp"):
        return ".webp"
    if "tiff" in mime or url.endswith((".tif", ".tiff")):
        return ".tif"
    return ".score"

def pdf_first_page_to_png(pdf_bytes: bytes, dpi: int = 150) -> bytes | None:
    """Render the first page of a PDF to a PNG image for Gemini vision input."""
    try:
        import fitz  # PyMuPDF
        doc = fitz.open(stream=pdf_bytes, filetype="pdf")
        page = doc[0]
        mat = fitz.Matrix(dpi / 72, dpi / 72)
        pix = page.get_pixmap(matrix=mat, alpha=False)
        return pix.tobytes("png")
    except Exception as e:
        print(f"[pdf_first_page_to_png] failed: {e}")
        return None


def _pdf_page_count(pdf_bytes: bytes) -> int | None:
    """
    Returns a PDF's PHYSICAL page count, or None if it can't be opened.
    Split out from _whole_page_crop_for_resolution (rather than inlined)
    for two reasons: it lets the multi-page fail-open guard there run
    BEFORE any rasterization is attempted, and it gives tests a seam to
    control page count independently of pdf_first_page_to_png's own
    rasterization behaviour.
    """
    try:
        import fitz  # PyMuPDF
        doc = fitz.open(stream=pdf_bytes, filetype="pdf")
        return doc.page_count
    except Exception as e:
        print(f"[_pdf_page_count] failed: {e}")
        return None


def _whole_page_crop_for_resolution(prepared_pages: list[dict], page_idx: int) -> bytes | None:
    """
    (I1) Last-resort fallback for resolve_measure_disagreement when neither
    a measure crop nor a row crop is available — currently: PDF pages
    (_prepare_score_rows gives them "rows": [] by design, since dewarping/
    segmentation are image-only) and raster rows whose provenance came
    back unusable (row_key is None). Previously both cases fell straight
    to "unresolved" with ZERO resolution calls attempted — the cleanest
    input this product accepts (a PDF) was refusing reference audio for
    the whole piece on a false-invalid bar with no attempt to rescue it.

    resolve_measure_disagreement hardcodes media_type "image/png" (it only
    ever received PNG crops from split_row_into_measures/dewarp_row
    before this fallback existed), so whatever we hand back here MUST be
    PNG bytes — a raw JPEG/WEBP upload or raw PDF bytes would silently
    mislabel the media type. PDFs are rasterized with PyMuPDF (already a
    pinned dependency, already used the same way in pdf_first_page_to_png
    above); raster pages are re-encoded through PIL.

    MULTI-PAGE PDFs ARE REFUSED, NOT GUESSED AT. prepared_pages has one
    entry per uploaded *file*, not per physical PDF page (Claude reads a
    multi-page PDF as one document block; see page_strip_counts in
    _read_score_notes_claude_once), so there is no per-measure record of
    which physical page a given measure printed on. Rasterizing physical
    page 1 as a stand-in for "the page" is fine for a single-page PDF (the
    common product input — a scanned/photographed page) but is a FAIL-OPEN
    for a multi-page PDF: resolve_measure_disagreement's revalidation only
    re-runs validate_measure, a deterministic check on note count/range/
    polyphony — it cannot detect "this is a musically-valid transcription
    of the WRONG page's measure." Shown a page that doesn't contain the
    disputed measure at all, the model's own documented fallback is to
    transcribe whatever IS on the page it was shown, which can pass
    revalidation and come back unresolved=False: a confidently wrong bar,
    silently promoted past the safety net. Before this whole-page fallback
    existed, such a measure would deterministically end up `unresolved`
    (an honest failure, safe under D2's whole-score refusal). Guessing
    page 1 for a multi-page PDF would make that case STRICTLY WORSE than
    doing nothing, not just coarser — so page count is checked first, and
    anything other than exactly one physical page refuses (returns None)
    before rasterizing anything, falling through to the caller's existing
    "still None -> mark unresolved" branch. Per-measure physical-page
    tracking doesn't exist yet; refusing beats guessing until it does.

    Returns None (never raises) if page_idx is out of range, the PDF has
    zero or more than one physical page, page count can't be determined,
    or rasterization/re-encoding fails.
    """
    if not (0 <= page_idx - 1 < len(prepared_pages)):
        return None
    prepared_page = prepared_pages[page_idx - 1]
    page_mime = prepared_page.get("page_mime")
    page_bytes = prepared_page.get("page_bytes")
    if not page_bytes:
        return None
    if page_mime == "application/pdf":
        page_count = _pdf_page_count(page_bytes)
        if page_count != 1:
            print(f"[_whole_page_crop_for_resolution] refusing whole-page PDF fallback: "
                  f"page_count={page_count!r} (need exactly 1) — no per-measure record of "
                  f"which physical page this measure is on, so resolving against physical "
                  f"page 1 of a multi-page PDF risks a confidently wrong bar rather than an "
                  f"honest unresolved one")
            return None
        return pdf_first_page_to_png(page_bytes)
    try:
        from PIL import Image
        import io as _io
        img = Image.open(_io.BytesIO(page_bytes)).convert("RGB")
        buf = _io.BytesIO()
        img.save(buf, format="PNG")
        return buf.getvalue()
    except Exception as e:
        print(f"[_whole_page_crop_for_resolution] failed: {e}")
        return None


# ── Core functions ─────────────────────────────────────────────────────────

def extract_audio_from_video(video_bytes: bytes, target_sr: int = 22050) -> tuple[bytes, float]:
    """Use FFmpeg to extract mono 22050 Hz WAV from any video/audio container."""
    import subprocess, tempfile, os

    with tempfile.NamedTemporaryFile(suffix=".input", delete=False) as inf:
        inf.write(video_bytes)
        in_path = inf.name

    out_path = in_path + ".wav"
    try:
        result = subprocess.run(
            [
                "ffmpeg", "-y", "-i", in_path,
                "-vn",                 # no video
                "-acodec", "pcm_s16le",
                "-ar", str(target_sr),
                "-ac", "1",            # mono
                out_path,
            ],
            capture_output=True,
            timeout=120,
        )
        if result.returncode != 0:
            raise RuntimeError(f"FFmpeg failed: {result.stderr.decode()[:500]}")

        with open(out_path, "rb") as f:
            wav_bytes = f.read()

        # Get duration from stderr output
        stderr = result.stderr.decode()
        duration = 0.0
        for line in stderr.split("\n"):
            if "Duration:" in line:
                parts = line.split("Duration:")[1].split(",")[0].strip()
                h, m, s = parts.split(":")
                duration = float(h) * 3600 + float(m) * 60 + float(s)
                break

        return wav_bytes, duration
    finally:
        os.unlink(in_path)
        if os.path.exists(out_path):
            os.unlink(out_path)


def _dedupe_times(times: list[float], min_separation: float = 0.05) -> list[float]:
    if not times:
        return []
    times = sorted(float(t) for t in times)
    deduped = [times[0]]
    for t in times[1:]:
        if t - deduped[-1] >= min_separation:
            deduped.append(t)
    return deduped


def _instrument_pitch_bounds(instrument: str) -> tuple[float, float]:
    """Return (fmin_hz, fmax_hz) for CREPE based on the instrument's playable range.
    Tighter bounds reduce false positives from out-of-range noise.
    CREPE tops out around 1975 Hz internally; violin's high E (2637 Hz) is above that
    — Gemini's audio evaluation handles the high register for violin."""
    i = instrument.lower()
    if "violin" in i:
        return 196.0, 2093.0      # G3 – C7 (CREPE ceiling; high E7 covered by Gemini)
    if "viola" in i:
        return 131.0, 2093.0      # C3 – C7
    if "cello" in i:
        return 65.0, 1047.0       # C2 – C6
    if "double bass" in i or ("bass" in i and "bassoon" not in i):
        return 41.0, 524.0        # E1 – C5
    if "flute" in i:
        return 262.0, 2093.0      # C4 – C7
    if any(x in i for x in ("oboe", "clarinet", "saxophone")):
        return 138.0, 1760.0      # C#3 – A6
    if "bassoon" in i:
        return 58.0, 698.0        # Bb1 – F5
    if "trumpet" in i:
        return 165.0, 1047.0      # E3 – C6
    if any(x in i for x in ("trombone", "french horn", "tuba", "horn")):
        return 58.0, 698.0
    if any(x in i for x in ("piano", "keyboard", "harp")):
        return 27.5, 2093.0       # A0 – C7
    return 32.70, 2093.0          # safe default covering cello–violin range


# Tuning for measure_note_pitch's local-outlier rejection — see that
# function's docstring point 4. To be calibrated against real audio
# (MusicNet 2293) before trusting these values.
_PITCH_OUTLIER_NEIGHBOR_AGREE_SEMITONES = 1.0
_PITCH_OUTLIER_SEMITONES                = 3.0
_PITCH_OUTLIER_CONF_DIP_FRACTION        = 0.7


def measure_note_pitch(hz_frames, conf_frames):
    """Reduce a note's CREPE frames to one pitch reading.

    Returns (midi_float, hz, cents_spread). Kept pure and separate from the
    event loop because intonation flags live or die on this number, and it
    needs to be testable without audio.

    Three corrections over the obvious "confidence-weighted mean of the Hz
    frames", in descending order of how much they actually matter:

    1. Measure the SUSTAINED CORE, not the whole note. Nearly every instrument
       scoops into the attack and sags on release; including those frames drags
       the reading off centre. Worth ~6¢ on a typical scooped entry — enough on
       its own to flag a note the listener hears as in tune.
    2. Take a MEDIAN, not a mean. CREPE's characteristic failure is a lone
       octave-jump frame, which a mean smears across the whole note (a single
       bad frame in 40 moves a mean ~30¢); a median ignores it outright.
    3. Average in MIDI (log) space rather than Hz. Pitch is logarithmic in
       frequency, so the Hz-mean of a symmetric vibrato sits slightly sharp of
       true centre. This one is correctness housekeeping, not a bug fix — the
       bias is only ~0.2¢ at ±40¢ vibrato and does not reach the flag
       threshold. It matters at extreme swings, and it costs nothing.
    4. Reject LOCAL outliers before trimming/median, for windows too short
       for the median alone to stay robust. Confirmed on real audio
       (MusicNet 2293, 2026-10-22): a transient CREPE misread during an
       attack (one frame reading a wrong pitch, often an octave-ish
       artifact, at moderate confidence) can still tip a WEIGHTED median
       when the window only has a handful of frames — the median rejects
       outliers by COUNT, but a confidence-weighted median can still be
       swayed by one badly-weighted frame among few. A frame is dropped
       here only if it disagrees with BOTH of its immediate neighbours in
       the same way a transient would: pitch far from where its neighbours
       already agree, AND confidence lower than either neighbour's — a
       frame that's simply part of a real, fast, multi-note passage won't
       show a confidence DIP relative to its own neighbours the way a
       genuine misread does.
    """
    import numpy as np
    hz_v   = np.asarray(hz_frames,   dtype=float)
    conf_v = np.asarray(conf_frames, dtype=float)

    if len(hz_v) >= 3:
        midi_all = 12.0 * np.log2(hz_v / 440.0) + 69.0
        keep = np.ones(len(hz_v), dtype=bool)
        for i in range(1, len(hz_v) - 1):
            neighbour_midi = np.array([midi_all[i - 1], midi_all[i + 1]])
            neighbour_conf = np.array([conf_v[i - 1], conf_v[i + 1]])
            agree = abs(neighbour_midi[0] - neighbour_midi[1]) <= _PITCH_OUTLIER_NEIGHBOR_AGREE_SEMITONES
            far_from_neighbors = min(abs(midi_all[i] - neighbour_midi[0]),
                                      abs(midi_all[i] - neighbour_midi[1])) >= _PITCH_OUTLIER_SEMITONES
            conf_dip = conf_v[i] < neighbour_conf.min() * _PITCH_OUTLIER_CONF_DIP_FRACTION
            if agree and far_from_neighbors and conf_dip:
                keep[i] = False
        if keep.sum() >= 2:  # never reject down to nothing usable
            hz_v, conf_v = hz_v[keep], conf_v[keep]

    n_v = len(hz_v)
    if n_v >= 5:
        lo = int(n_v * 0.20)
        hi = max(lo + 1, int(n_v * 0.80))
        hz_core, conf_core = hz_v[lo:hi], conf_v[lo:hi]
    else:
        hz_core, conf_core = hz_v, conf_v

    midi_frames = 12.0 * np.log2(hz_core / 440.0) + 69.0
    order = np.argsort(midi_frames)
    mf_s  = midi_frames[order]
    cw    = np.cumsum(conf_core[order] + 1e-6)
    midi_float = float(mf_s[int(np.searchsorted(cw, cw[-1] / 2.0))])
    hz         = 440.0 * (2.0 ** ((midi_float - 69.0) / 12.0))

    # How far the pitch travelled across the core, in cents (10th–90th pct).
    # A wide spread means vibrato, a slide, or an unstable note — the centre is
    # then not a trustworthy intonation reading, and callers gate on this.
    spread = (
        float((np.percentile(mf_s, 90) - np.percentile(mf_s, 10)) * 100.0)
        if len(mf_s) >= 4 else 0.0
    )
    return midi_float, hz, spread


def apply_tuning_center(events) -> float:
    """Re-express each note's cents offset relative to the take's own reference.

    `cents_offset` is measured against A=440 equal temperament. If the
    instrument is tuned to A=442, or the player simply sits a little sharp all
    the way through, then EVERY note reads sharp and we emit one intonation
    flag per measure for what is a single tuning problem.

    The median of the confident, stable notes IS this performance's reference
    pitch. Measuring each note against it is what "in tune with yourself"
    means, and it is what a teacher actually hears. The overall offset is not
    discarded — it is returned so it can be reported once, as a tuning matter,
    which is the correct granularity for it.

    Mutates each event: keeps the raw value as `cents_raw`, rewrites
    `cents_offset` to the relative one, stamps `tuning_center`.
    """
    import numpy as np
    ref = [e["cents_offset"] for e in events
           if e.get("confidence", 0) >= 50 and e.get("cents_spread", 0) <= 35]
    center = 0.0
    if len(ref) >= 8:
        # Clamped: past this the reading is likelier a bad take or an octave
        # confusion than a tuning choice, and the notes should still surface
        # individually rather than being normalised away.
        center = max(-35.0, min(35.0, float(np.median(ref))))
    for e in events:
        e["cents_raw"]     = e["cents_offset"]
        e["cents_offset"]  = round(e["cents_offset"] - center)
        e["tuning_center"] = round(center, 1)
    return center


# A squeak is SHORT. Everything else about it is corroborating evidence.
_SQUEAK_MAX_HELD = 0.30    # seconds
_SQUEAK_SPREAD   = 25      # cents of pitch instability within the note
_SQUEAK_CONF     = 70      # CREPE periodicity below this = not a clean pitch
_SQUEAK_FLATNESS = 2.0     # x the take's median flatness = noticeably noisier

# How many consecutive bad CREPE frames may occur inside a note before the walk
# calls it released. 2 frames = 80 ms at the 40 ms hop — long enough to ride out
# vibrato, a slur, or a scoop, short enough that a real staccato gap still ends
# the note.
_RELEASE_GAP_FRAMES = 2


def take_flatness_median(events: list[dict]) -> float | None:
    """
    Median spectral flatness across the take, used as each event's baseline.

    Absolute flatness is meaningless on its own — it varies by instrument, room
    and mic. What matters is whether ONE note is noisier than how this player
    sounds the rest of the time.
    """
    vals = [e["flatness"] for e in events
            if isinstance(e.get("flatness"), (int, float))]
    if len(vals) < 4:
        return None            # too little to establish a baseline
    return median(vals)


def looks_like_squeak(ev: dict, flatness_ref: float | None) -> bool | None:
    """
    Does this event carry the acoustic signature of a squeak/crack?

    Returns True/False, or **None when there is not enough data to judge** —
    the caller must decide what to do with "unknown" rather than receiving a
    False that looks like a real negative. Collapsing unknown into False is how
    a missing field silently disables a detector.

    A squeak is brief AND at least one of: pitch that will not hold still, low
    tracking confidence, or a spectrum noticeably noisier than this take's norm.
    A written leap into the high register fails every one of those.
    """
    # Brevity is judged on the UNINTERRUPTED span. `held_sec` is deliberately
    # tolerant of dropouts so the duration analysis measures how long a note
    # sounded — but a squeak IS dropouts, so held_sec makes one look sustained.
    held = ev.get("stable_sec")
    if held is None:
        held = ev.get("held_sec")
    if held is not None and float(held) > _SQUEAK_MAX_HELD:
        return False           # sustained — a high note, not a squeak

    spread   = ev.get("cents_spread")
    conf     = ev.get("confidence")
    flatness = ev.get("flatness")

    markers = []
    if isinstance(spread, (int, float)):
        markers.append(spread >= _SQUEAK_SPREAD)
    if isinstance(conf, (int, float)):
        markers.append(conf <= _SQUEAK_CONF)
    if isinstance(flatness, (int, float)) and flatness_ref:
        markers.append(flatness >= flatness_ref * _SQUEAK_FLATNESS)

    if not markers:
        return None            # nothing measurable — caller decides
    return any(markers)


def note_body_window(event_t: float, sound_end: float | None, next_t: float | None,
                     sr: int, n_samples: int,
                     attack_trim: float = 0.030, min_len: float = 0.050,
                     max_len: float = 0.500) -> tuple[int, int]:
    """
    Sample range covering the SUSTAINED BODY of a note, excluding its attack.

    Why this exists
    ---------------
    Loudness and timbre used to be measured over a fixed 100 ms window starting
    at the onset — i.e. over the attack transient, not the note. For a half note
    held two seconds we were describing the first twentieth of it.

    That put ARTICULATION inside the dynamics measurement. A hard-tongued note
    marked *p* can produce a bigger attack peak than a gently slurred note marked
    *f*, so `analyze_dynamics_vs_score`, which compares median dB between marked
    levels, could report "no contrast" — or an inversion — from two passages that
    were played at plainly different volumes. The attack says how the note was
    STARTED; the body says how loud it was PLAYED.

    Returns (start_sample, end_sample), always non-empty and in range.
    """
    start_t = event_t + attack_trim
    end_t = sound_end if (sound_end is not None and sound_end > start_t) \
        else event_t + min_len
    # Never run into the next attack — that would measure the following note.
    if next_t is not None and next_t > start_t:
        end_t = min(end_t, next_t)

    if end_t - start_t < min_len:
        # Too short to have a body separable from its attack (a grace note, a
        # squeak). Measure from the onset rather than returning nothing.
        start_t = event_t
        end_t = max(event_t + min_len, end_t)

    # A long note does not need all of itself measured, and the middle is the
    # most representative part — same reasoning as `measure_note_pitch`.
    if end_t - start_t > max_len:
        mid = (start_t + end_t) / 2.0
        start_t, end_t = mid - max_len / 2.0, mid + max_len / 2.0

    s = max(0, int(start_t * sr))
    e = min(n_samples, int(end_t * sr))

    # The last note of a take can start so close to the end of the buffer that
    # trimming its attack runs off the end. Slide the window BACKWARDS to keep a
    # usable length instead of returning a one-sample sliver — an RMS over one
    # sample is a garbage dB value, and it would feed straight into dynamics.
    need = max(1, int(min_len * sr))
    if e - s < need:
        e = min(n_samples, max(e, s + need))
        s = max(0, e - need)
    return s, e


_PITCH_JUMP_MEDIAN_FRAMES  = 3     # ~120ms at the 40ms CREPE hop — kills lone-frame octave glitches
_PITCH_JUMP_SEMITONES      = 2.5   # comfortably above typical vibrato depth, well below a real leap
_PITCH_JUMP_SUSTAIN_FRAMES = 3     # the new pitch must hold, not just blip, to count as a real attack

# A second, smaller-threshold check for real legato steps too small to clear
# _PITCH_JUMP_SEMITONES (confirmed under-detection on MusicNet 2186/2217/2297:
# CREPE's voicing never dips between two real adjacent-semitone notes in a
# low-register legato passage, so neither librosa onset detection nor the
# real-leap check above ever fires). A magnitude-only threshold this low
# would reopen the exact vibrato ambiguity _PITCH_JUMP_SEMITONES exists to
# avoid, so a small candidate step is only confirmed if the new level HOLDS
# past a full vibrato-cycle-length window rather than reverting — vibrato
# oscillates back toward its center; a real note change does not.
_LEGATO_JUMP_SEMITONES        = 1.0   # floor for a candidate small step
# Deliberately NOT a clean multiple of a typical vibrato period (~4-7Hz, i.e.
# 3.5-6.25 frames at the 40ms hop): a confirm window landing exactly one
# period later aliases back into the SAME phase as "after" and looks like a
# hold instead of a reversion. 10 frames (400ms) safely exceeds any single
# period in that range, so the window always spans into the opposite phase.
_LEGATO_CONFIRM_FRAMES        = 10
_LEGATO_REVERSION_TOLERANCE   = 0.5   # semitones of give-back still counted as "held"


def _detect_within_segment_pitch_jumps(
    pitch_np, frame_times, voiced_segments: list[tuple[float, float]],
) -> list[float]:
    """
    Finds real note changes HIDING inside one continuously-voiced CREPE
    segment — confirmed on real audio (MusicNet piece 2217) to be a genuine,
    common failure mode: a legato passage where CREPE's confidence never
    dips and librosa.onset.onset_detect never fires a transient, yet the
    measured pitch jumps by well over an octave and stays there for several
    consecutive frames (a real new note, not noise) before jumping again.
    One inspected segment spanned 19 semitones total and contained at least
    three distinct sustained pitch levels that the rest of the pipeline was
    treating as one note.

    Deliberately NOT a model/decoder change (that path — CREPE "full" model,
    Viterbi decoding — was tried and reverted: real but costly ~17x slower,
    for a small, mixed accuracy result). This is pure post-processing over
    pitch_np, already computed for the "tiny" model's own output —
    negligible added compute (a median filter and a linear scan over a few
    thousand frames) regardless of which CREPE model is in use.

    Method: median-filter the segment's pitch trace (kills lone-frame
    glitches, like a single frame reading an octave off — confirmed on the
    same real segment above), then walk it looking for a point where the
    short window AFTER differs from the short window BEFORE by more than
    _PITCH_JUMP_SEMITONES and the new level holds for
    _PITCH_JUMP_SUSTAIN_FRAMES — long enough to rule out vibrato wobble,
    which oscillates back rather than holding a new level.

    Returns candidate attack times (NOT tagged from_probe — these are
    believed-real new attacks, same as a librosa onset or a guide time, so
    _cluster_sustained_events will never merge them away regardless of
    pitch proximity to a neighbor).
    """
    import numpy as np

    jump_times: list[float] = []
    half = _PITCH_JUMP_MEDIAN_FRAMES // 2
    for seg_start_t, seg_end_t in voiced_segments:
        mask = (frame_times >= seg_start_t) & (frame_times <= seg_end_t)
        idxs = np.nonzero(mask)[0]
        if len(idxs) < 2 * _PITCH_JUMP_SUSTAIN_FRAMES + _PITCH_JUMP_MEDIAN_FRAMES:
            continue

        hz = pitch_np[idxs]
        midi = np.where(hz > 0, 69 + 12 * np.log2(np.maximum(hz, 1e-6) / 440.0), np.nan)
        smoothed = np.array([
            np.nanmedian(midi[max(0, i - half):min(len(midi), i + half + 1)])
            for i in range(len(midi))
        ])

        last_jump_i = -_PITCH_JUMP_SUSTAIN_FRAMES
        for i in range(_PITCH_JUMP_SUSTAIN_FRAMES, len(smoothed) - _PITCH_JUMP_SUSTAIN_FRAMES):
            before = smoothed[i - _PITCH_JUMP_SUSTAIN_FRAMES:i]
            after  = smoothed[i:i + _PITCH_JUMP_SUSTAIN_FRAMES]
            if np.isnan(before).any() or np.isnan(after).any():
                continue
            if i - last_jump_i < _PITCH_JUMP_SUSTAIN_FRAMES:
                continue
            near_diff = np.median(after) - np.median(before)
            if abs(near_diff) >= _PITCH_JUMP_SEMITONES:
                jump_times.append(float(frame_times[idxs[i]]))
                last_jump_i = i
                continue
            if abs(near_diff) < _LEGATO_JUMP_SEMITONES:
                continue
            far_start, far_end = i + _PITCH_JUMP_SUSTAIN_FRAMES, i + _PITCH_JUMP_SUSTAIN_FRAMES + _LEGATO_CONFIRM_FRAMES
            if far_end > len(smoothed):
                continue  # not enough data after the step to confirm it holds — decline
            far = smoothed[far_start:far_end]
            if np.isnan(far).any():
                continue
            far_diff = np.median(far) - np.median(before)
            # Held, not reverted: the far window must still show at least
            # as much net displacement from "before" as it would if the
            # step had given back _LEGATO_REVERSION_TOLERANCE semitones of
            # its own near_diff, in the same direction as near_diff.
            #
            # KNOWN FALSE-POSITIVE MODE, kept deliberately: a floor-only
            # check like this also accepts a fast scale run (several real,
            # DIFFERENT notes climbing/falling in one direction) as if it
            # were one held note, since "kept moving the same way" also
            # satisfies "at least as far as holding would". Confirmed on
            # real audio (MusicNet 2222, a quick Bach Gigue): -8.7pts on
            # that one piece. Tried a tighter closeness-band check
            # (|far_diff - near_diff| <= tolerance, rejecting continued
            # movement, not just reversal) and two other discriminators
            # (candidate time-clustering density, voiced-segment duration)
            # to separate this from the real legato catches driving
            # MusicNet 2297's +42.8pt win — all three failed: the "good"
            # and "bad" candidates' distributions genuinely overlap on
            # every one of those signals, and the closeness-band fix's
            # real-corpus result was NET WORSE overall (63.0% vs this
            # floor-only version's 65.3%, baseline 63.4%) because it threw
            # away most of 2297's real win along with 2222's false ones.
            # Kept as-is on real-corpus evidence: the net gain across the
            # corpus is real and larger than this one piece's cost — same
            # standard already applied to the shipped pitch-jump fix's
            # 2220 regression. Do not re-attempt a per-candidate scalar
            # discriminator here without a genuinely new signal; three
            # have already been tried and failed on this exact pair of
            # pieces.
            held = (far_diff >= near_diff - _LEGATO_REVERSION_TOLERANCE) if near_diff > 0 \
                else (far_diff <= near_diff + _LEGATO_REVERSION_TOLERANCE)
            if held:
                jump_times.append(float(frame_times[idxs[i]]))
                last_jump_i = i
    return jump_times


def run_pitch_tracking(wav_bytes: bytes, guide_times: list[float] | None = None, instrument: str = "") -> list[dict]:
    """
    Detect note events using CREPE (neural pitch tracking) + librosa onset detection.

    CREPE gives sub-semitone accuracy in Hz; we compute cents_offset (-50..+50)
    from the nearest MIDI semitone so the coaching layer can say "32 cents sharp".

    Strategy:
      1. Resample to 16 kHz (CREPE's expected sample rate)
      2. torchcrepe.predict → per-frame (Hz, periodicity/confidence) at 10 ms resolution
      3. librosa onset detection + beat-guided candidate times
      4. detect voiced segments so sustained or soft notes are not skipped
      5. For each candidate window, weighted-average the confident CREPE frames
      6. Emit denser events, not just one event per onset
    """
    import tempfile, os, math
    import numpy as np
    import librosa
    import torch
    import torchcrepe

    with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as f:
        f.write(wav_bytes)
        wav_path = f.name

    try:
        SR = 22050
        HOP = 512         # librosa hop for onset detection

        y, _ = librosa.load(wav_path, sr=SR, mono=True)
        duration = librosa.get_duration(y=y, sr=SR)

        # The take's own loudest passages, in 100ms windows — see the
        # breath-noise gate below for why this is measured now, once, rather
        # than compared against a fixed absolute number per candidate.
        _win = max(1, SR // 10)
        _n_wins = max(1, len(y) // _win)
        _win_rms = sorted(
            float(np.sqrt(np.mean(y[i * _win:(i + 1) * _win] ** 2)))
            for i in range(_n_wins)
        )
        _loud_windows = _win_rms[int(len(_win_rms) * 0.8):] or _win_rms
        take_loud_rms = float(np.mean(_loud_windows)) if _loud_windows else 0.0

        # ── CREPE pitch tracking ───────────────────────────────────────────
        CREPE_SR  = 16000
        CREPE_HOP = 640   # 40 ms frames — halves CREPE processing time; still fine-grained for measure-level coaching

        y16 = librosa.resample(y, orig_sr=SR, target_sr=CREPE_SR)
        audio_tensor = torch.from_numpy(y16).unsqueeze(0).float()  # (1, N)

        # Dense event sampling already improved coverage substantially. Use the
        # supported lightweight CREPE model here so ~1 minute takes finish reliably in
        # production instead of timing out mid-analysis.
        fmin_hz, fmax_hz = _instrument_pitch_bounds(instrument)
        pitch, periodicity = torchcrepe.predict(
            audio_tensor,
            CREPE_SR,
            CREPE_HOP,
            fmin=fmin_hz,
            fmax=fmax_hz,
            model="tiny",
            batch_size=256,
            device="cpu",
            decoder=torchcrepe.decode.weighted_argmax,
            return_periodicity=True,
            pad=True,
        )
        pitch_np = pitch.squeeze().numpy()        # (T,) in Hz
        conf_np  = periodicity.squeeze().numpy()  # (T,) confidence 0–1
        n_frames = len(pitch_np)
        frame_times = np.arange(n_frames) * (CREPE_HOP / CREPE_SR)  # seconds

        # ── Onset detection (at original SR for better temporal resolution) ──
        onset_frames = librosa.onset.onset_detect(
            y=y, sr=SR, hop_length=HOP,
            backtrack=True,
            units="frames",
        )
        onset_times = librosa.frames_to_time(onset_frames, sr=SR, hop_length=HOP).tolist()
        if not onset_times:
            onset_times = np.arange(0, duration, 0.5).tolist()

        # Candidate windows should be denser than pure onset detection.
        # We also use beat guide times and voiced-segment coverage so quieter or
        # sustained passages don't disappear just because onset detection missed them.
        candidate_times: list[float] = list(onset_times)
        if guide_times:
            candidate_times.extend(guide_times)
            for i in range(len(guide_times) - 1):
                gap = guide_times[i + 1] - guide_times[i]
                if gap >= 0.45:
                    candidate_times.append((guide_times[i] + guide_times[i + 1]) / 2)

        CONF_THRESHOLD = 0.45  # periodicity threshold — higher = fewer false positives
        voiced_mask = (conf_np >= 0.30) & (pitch_np > 0)

        voiced_segments: list[tuple[float, float]] = []
        seg_start = None
        for idx, voiced in enumerate(voiced_mask):
            if voiced and seg_start is None:
                seg_start = frame_times[idx]
            elif not voiced and seg_start is not None:
                seg_end = frame_times[max(0, idx - 1)]
                if seg_end - seg_start >= 0.08:
                    voiced_segments.append((float(seg_start), float(seg_end)))
                seg_start = None
        if seg_start is not None:
            seg_end = frame_times[len(frame_times) - 1]
            if seg_end - seg_start >= 0.08:
                voiced_segments.append((float(seg_start), float(seg_end)))

        probe_times: list[float] = []  # only the deliberately-inserted dense mid-sustain samples
        for seg_start, seg_end in voiced_segments:
            if not any((seg_start - 0.03) <= t <= (seg_end + 0.03) for t in candidate_times):
                candidate_times.append(seg_start)
            probe = seg_start + 0.35
            while probe < seg_end - 0.10:
                candidate_times.append(probe)
                probe_times.append(probe)
                probe += 0.35

        # Real note changes hiding inside one continuously-voiced segment —
        # see _detect_within_segment_pitch_jumps's docstring. NOT added to
        # probe_times: these are believed-real attacks, so they must never
        # be collapsed by _cluster_sustained_events regardless of pitch.
        candidate_times.extend(
            _detect_within_segment_pitch_jumps(pitch_np, frame_times, voiced_segments)
        )

        candidate_times = _dedupe_times(
            [t for t in candidate_times if 0 <= t <= max(duration, frame_times[-1] if len(frame_times) else 0)],
            min_separation=0.05,
        )
        # Per final (post-dedup) candidate time, was its nearest source a probe
        # insertion rather than a real onset/guide/voiced-segment-start? Reuses
        # the same 0.05s tolerance _dedupe_times itself already uses to decide
        # two raw times are "the same" candidate.
        candidate_is_probe = [
            any(abs(t - p) < 0.05 for p in probe_times) for t in candidate_times
        ]

        events: list[dict] = []
        for i, event_t in enumerate(candidate_times):
            next_t = candidate_times[i + 1] if i + 1 < len(candidate_times) else event_t + 0.35
            window_start = max(0.0, event_t - 0.03)
            window_end = min(event_t + 0.18, next_t - 0.01, duration + 0.01)
            if window_end <= window_start:
                window_end = min(event_t + 0.10, duration + 0.01)

            mask = (frame_times >= window_start) & (frame_times < window_end) & (conf_np >= CONF_THRESHOLD)
            if not mask.any():
                # Widen window and lower threshold once
                mask = (
                    (frame_times >= max(0.0, event_t - 0.05))
                    & (frame_times < min(event_t + 0.28, next_t, duration + 0.01))
                    & (conf_np >= 0.25)
                )
            if not mask.any():
                continue

            window_hz   = pitch_np[mask]
            window_conf = conf_np[mask]
            valid = window_hz > 0
            if not valid.any():
                continue

            midi_float, dominant_hz, cents_spread = measure_note_pitch(
                window_hz[valid], window_conf[valid]
            )

            midi_raw     = int(round(midi_float))
            # Compute cents from the UN-clamped value so out-of-range notes
            # don't produce bogus offsets like -500¢.
            cents_offset = round((midi_float - midi_raw) * 100)  # -50..+50 ¢
            midi         = max(36, min(96, midi_raw))  # C2–C7 clamp (for display only)

            # ── Breath-noise gate ──────────────────────────────────────────
            # Deliberately still measured over the first 100 ms from the onset:
            # this threshold is tuned against that window, and it decides which
            # events EXIST. Changing what it looks at would silently change event
            # selection across every take — a different change from improving how
            # a kept note is measured.
            s_att = int(event_t * SR)
            e_att = min(len(y), s_att + SR // 10)
            rms_attack = float(np.sqrt(np.mean(y[s_att:e_att] ** 2))) if e_att > s_att else 0.0
            # Discard events with no audible signal. This used to be a single
            # fixed absolute floor (0.012, ~-45dBFS) — a number that silently
            # assumed every input recording sits at a similar overall
            # loudness. Validated wrong against TinySOL (Cella et al.,
            # CC-BY 4.0; see Fix note "Breath-noise gate was an absolute
            # amplitude threshold", 2026-10-11): 822 of 2224 real, correctly-
            # played notes were missed, and in a random sample of those
            # misses 98.7% measured BELOW this absolute floor despite being
            # genuine sounding notes, not noise — that corpus is simply
            # mastered quieter overall than whatever recording 0.012 was
            # tuned against. A real user's phone-mic recording can just as
            # easily sit at an unusually quiet absolute level (distance from
            # the mic, a naturally quiet instrument, room acoustics) — a
            # fixed floor has no way to tell "this whole take is quiet" from
            # "this one moment is silent".
            #
            # Now relative to THIS TAKE's own loud passages (take_loud_rms,
            # computed once above, before the event loop) instead: a
            # candidate must be at least _BREATH_NOISE_REL_FACTOR as loud as
            # how loud this performer's real notes get, not of some fixed
            # absolute number. Calibrated against the same corpus: real
            # missed notes measured a median 37% and a 25th-percentile 24%
            # of their take's own loud-window baseline, so 15% is a
            # deliberately conservative cut — comfortably below where real
            # signal actually sits. _BREATH_NOISE_ABS_FLOOR is an unrelated,
            # much smaller backstop purely against literal digital silence
            # (a take_loud_rms of ~0), independent of take loudness. There is
            # no noise-only corpus available to validate how low either
            # number could safely go on the other side (false positives from
            # real breath/bow noise) — both are set from what the data
            # demands, not pushed lower than that.
            _BREATH_NOISE_ABS_FLOOR = 0.0003
            _BREATH_NOISE_REL_FACTOR = 0.15
            if rms_attack < _BREATH_NOISE_ABS_FLOOR:
                continue
            if take_loud_rms > 0 and rms_attack < _BREATH_NOISE_REL_FACTOR * take_loud_rms:
                continue

            confidence = int(min(100, float(np.mean(window_conf)) * 100))

            # ── When the note is RELEASED ──────────────────────────────────
            # `end_sec` is the next onset, i.e. when the following note starts —
            # not when this one stops. Holding a note past its value, or clipping
            # it short while still entering the next note on time, are both
            # invisible in that number, so "how long did they hold it" could not
            # be answered from it at all.
            #
            # Walk CREPE forward from the onset while the frame stays voiced AND
            # stays on this note (within a semitone). The first frame that fails
            # is the release.
            #
            # This runs BEFORE loudness and timbre because both now need to know
            # where the note actually ends.
            _i0 = int(np.searchsorted(frame_times, event_t))
            # The walk tolerates a BRIEF interruption rather than stopping at the
            # first bad frame. CREPE's confidence dips mid-note for entirely
            # normal reasons — vibrato, a slur or tongued repeat, a scoop into
            # pitch, a bow change — and stopping there truncated `held_sec`,
            # which biases the duration ratio downward and manufactures "you
            # clipped this note short" on notes that were held correctly.
            #
            # Only a SUSTAINED interruption is a release. The tolerance is short
            # (2 frames = 80 ms at the 40 ms hop) so a real staccato gap still
            # ends the note, and `actual = min(held, gap)` upstream still caps
            # the result at the next onset.
            #
            # Two spans are recorded, because two different questions are being
            # asked of this note and they want opposite answers:
            #
            #   held_sec   — "how long did this note SOUND?"  Tolerant, for the
            #                duration/hold analysis.
            #   stable_sec — "how long did it hold this pitch UNINTERRUPTED?"
            #                Strict, for deciding whether the event was brief and
            #                unstable, i.e. a squeak.
            #
            # Using the tolerant span for both silently removed squeak detection:
            # a squeak is full of dropouts, so riding through them made a 0.12 s
            # stable burst measure 0.32 s, which fails every "is this brief"
            # threshold (crack dur <= 0.28, squeak held <= 0.30) and got the
            # event deleted by the clarinet suppressor as well.
            _rel = _i0
            _bad = 0
            _stable_end = _i0
            _stable_open = True
            for _k in range(_i0, n_frames):
                _ok = conf_np[_k] >= 0.35 and pitch_np[_k] > 0
                if _ok:
                    _mf = 12.0 * np.log2(pitch_np[_k] / 440.0) + 69.0
                    _ok = abs(_mf - midi_float) <= 1.0
                if _ok:
                    _bad = 0
                    _rel = _k
                    if _stable_open:
                        _stable_end = _k
                else:
                    _stable_open = False        # first interruption ends the
                                                # UNINTERRUPTED span
                    _bad += 1
                    if _bad > _RELEASE_GAP_FRAMES:
                        break
            _frame_dur = CREPE_HOP / CREPE_SR
            sound_end  = float(frame_times[_rel]) + _frame_dur
            held_sec   = max(0.0, sound_end - float(event_t))
            stable_sec = max(0.0, (float(frame_times[_stable_end]) + _frame_dur)
                             - float(event_t))

            # ── Loudness and timbre, over the note's BODY ──────────────────
            # See `note_body_window`: measuring the attack transient put
            # articulation inside the dynamics reading, so a hard-tongued piano
            # note could out-measure a slurred forte one.
            s, e = note_body_window(float(event_t), sound_end,
                                    float(next_t) if next_t is not None else None,
                                    SR, len(y))
            seg = y[s:e]
            rms = float(np.sqrt(np.mean(seg ** 2))) if e > s else rms_attack
            loudness = "loud" if rms > 0.15 else "medium" if rms > 0.04 else "soft"
            # Keep the NUMBER. Three buckets cannot measure contrast: a player
            # who plays everything at one volume and a player with a full
            # dynamic range can produce the same string. dBFS is the scale
            # dynamics actually live on — differences in dB are what "louder"
            # and "softer" mean.
            db = 20.0 * math.log10(max(rms, 1e-6))

            # Pitch alone cannot tell a squeak from a written leap: both are
            # "high". What separates them is TONE — a squeak is bright and
            # noisy, a real clarion note is neither. Nothing in this pipeline
            # measured timbre at all, which is why cracks could only ever be
            # inferred from pitch geometry.
            #
            # centroid = where the spectral energy sits (brightness)
            # flatness = how noise-like vs tonal the spectrum is (0 tonal, 1 noise)
            if len(seg) >= 512:
                # Match n_fft to the segment: the last note of a take can be
                # shorter than the default 2048 window, and librosa would pad it
                # and warn on every event.
                _nfft = 2048 if len(seg) >= 2048 else 512
                centroid_hz = float(np.mean(librosa.feature.spectral_centroid(
                    y=seg, sr=SR, n_fft=_nfft, hop_length=_nfft // 4)))
                flatness    = float(np.mean(librosa.feature.spectral_flatness(
                    y=seg, n_fft=_nfft, hop_length=_nfft // 4)))
            else:
                # Too short to transform. Emit None, NOT 0.0 — a real 0.0 would
                # read as "perfectly tonal" and actively suppress a crack.
                centroid_hz = flatness = None

            events.append({
                "from_probe":  candidate_is_probe[i],
                "time_sec":    float(event_t),
                "end_sec":     float(next_t),
                "sound_end":   round(sound_end, 3),
                "held_sec":    round(held_sec, 3),
                # Longest UNINTERRUPTED span on this pitch — see the release
                # walk. Squeak brevity is judged on this, not on held_sec.
                "stable_sec":  round(stable_sec, 3),
                "pitches":     [midi_to_scientific(midi)],
                "midi":        midi,       # C2–C7 clamped (display only)
                "midi_raw":    midi_raw,   # unclamped — used for wrong-note comparison
                "pitch_hz":    round(dominant_hz, 2),
                "cents_offset": cents_offset,
                "cents_spread": round(cents_spread),
                "confidence":  confidence,
                "loudness":    loudness,
                "db":          round(db, 2),
                # Timbre — None when the segment was too short to transform.
                "centroid_hz": round(centroid_hz, 1) if centroid_hz is not None else None,
                "flatness":    round(flatness, 5) if flatness is not None else None,
                # Brightness relative to the note's own fundamental. A squeak's
                # energy sits far above f0; a clean note's centroid is a small
                # multiple of it. Normalising here makes the number comparable
                # across registers, which raw centroid is not.
                "centroid_ratio": (round(centroid_hz / dominant_hz, 2)
                                   if centroid_hz is not None and dominant_hz > 0 else None),
                "source":      "crepe+librosa+dense",
            })

        events.sort(key=lambda e: e["time_sec"])

        # Re-express intonation relative to the take's own reference pitch, so a
        # sharp-tuned instrument is one tuning note instead of a flag per bar.
        tuning_center = apply_tuning_center(events)
        if abs(tuning_center) >= 5:
            print(f"[run_pitch_tracking] performance tuning centre "
                  f"{tuning_center:+.1f}¢ vs A=440 — intonation measured relative to it")

        # Clarinet harmonic suppression: clarinet overblows at the 12th (3× frequency),
        # so CREPE can track the 3rd harmonic instead of the fundamental. If the instrument
        # is clarinet and an event is almost exactly a 12th (19 semitones ±2) above
        # a nearby event within 400ms, discard the higher one — it's almost certainly
        # a harmonic of the lower note, not an actual clarion-register pitch.
        #
        # EXCEPT: a clarinet register-break SQUEAK has exactly the same pitch
        # signature — that is what breaking to the clarion register IS. Suppressing
        # on pitch alone therefore deleted the single most common clarinet mistake
        # before any detector could see it, and cracks were unreportable on the one
        # instrument where they matter most. Timbre is what separates the two: a
        # mis-tracked harmonic belongs to a sustained, stable, tonal note; a squeak
        # is brief, unstable and noisy.
        if "clarinet" in instrument.lower() and len(events) > 1:
            TWELFTH = 19  # semitones
            harmonic_tolerance = 2  # semitones
            flatness_ref = take_flatness_median(events)
            discard = set()
            kept_squeaks = 0
            for i, ev in enumerate(events):
                if i in discard:
                    continue
                hi = ev["midi_raw"]
                for j in range(max(0, i - 3), i):
                    if j in discard:
                        continue
                    lo = events[j]["midi_raw"]
                    diff = hi - lo
                    if abs(diff - TWELFTH) <= harmonic_tolerance:
                        gap = abs(ev["time_sec"] - events[j]["time_sec"])
                        if gap <= 0.40:
                            # Only a tracking artifact if it does NOT sound like a
                            # squeak. `None` means we could not measure timbre at
                            # all — fall back to the old suppress-by-pitch rule
                            # rather than letting missing data flood the take with
                            # phantom clarion notes.
                            squeak = looks_like_squeak(ev, flatness_ref)
                            if squeak is True:
                                ev["squeak_suspect"] = True
                                kept_squeaks += 1
                            else:
                                discard.add(i)
                            break
            if discard or kept_squeaks:
                print(f"[pitch_tracking] clarinet: suppressed {len(discard)} likely "
                      f"12th-harmonic events, kept {kept_squeaks} as squeak candidate(s)")
                events = [e for i, e in enumerate(events) if i not in discard]

        print(
            f"[pitch_tracking] {len(onset_times)} onsets, "
            f"{len(voiced_segments)} voiced segments, {len(candidate_times)} candidates "
            f"→ {len(events)} voiced events (CREPE), duration={duration:.1f}s"
        )
        return events

    finally:
        os.unlink(wav_path)


def run_beat_tracking(wav_bytes: bytes, estimated_bpm: float | None = None) -> dict:
    """
    Track beats using librosa.
    Returns beat times and tempo estimate.
    """
    import tempfile, os
    import librosa
    import numpy as np

    with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as f:
        f.write(wav_bytes)
        wav_path = f.name

    try:
        y, sr = librosa.load(wav_path, sr=22050, mono=True)
        duration = librosa.get_duration(y=y, sr=sr)

        start_bpm = estimated_bpm if estimated_bpm and 20 <= estimated_bpm <= 300 else 120.0

        tempo, beat_frames = librosa.beat.beat_track(
            y=y, sr=sr,
            start_bpm=start_bpm,
            tightness=100,
        )
        # librosa 0.10.x's beat_track returns tempo as a shape-(1,) ndarray, not
        # a scalar (confirmed on every input, regardless of duration) — plain
        # float(tempo) raises TypeError on numpy >=1.25, where casting a
        # non-0-d array to a Python scalar is a hard error, not a deprecation
        # warning. np.ravel(...)[0] accepts both a scalar and an array equally.
        tempo_bpm = float(np.ravel(tempo)[0])
        beat_times = librosa.frames_to_time(beat_frames, sr=sr).tolist()

        onset_frames = librosa.onset.onset_detect(y=y, sr=sr, backtrack=True)
        onset_times = librosa.frames_to_time(onset_frames, sr=sr).tolist()

        print(f"[beat_tracking] tempo={tempo_bpm:.1f} bpm, {len(beat_times)} beats, {len(onset_times)} onsets, duration={duration:.1f}s")

        return {
            "tempo_bpm": tempo_bpm,
            "beat_times": beat_times,
            "onset_times": onset_times,
            "duration_sec": float(duration),
        }
    finally:
        os.unlink(wav_path)


def parse_musicxml(score_bytes: bytes, start_measure: int, instrument: str = "") -> dict:
    """
    Parse MusicXML with music21 into structured score data.
    Returns ScoreResult dict.
    """
    import tempfile, os, re
    import music21 as m21

    with tempfile.NamedTemporaryFile(suffix=".musicxml", delete=False) as f:
        f.write(score_bytes)
        xml_path = f.name

    try:
        score = m21.converter.parse(xml_path)

        parts = score.parts
        if not parts:
            return {"error": "no parts found in score"}

        # Pick the part the STUDENT played, not merely the first one with notes.
        #
        # A full score, or a piano+solo PDF, has several parts; taking the first
        # meant the entire comparison could run against a different line, and
        # every note would then look wrong for a reason nothing in the output
        # could explain. The student's declared instrument is the only signal
        # available here, so match on it and fall back to the old behaviour.
        _playable = [p for p in parts if len(p.flatten().notes) > 0] or list(parts)
        source_part = _playable[0]
        _want = (instrument or "").strip().lower()
        if _want and len(_playable) > 1:
            # Strip qualifiers so "clarinet (b♭)" matches a part named "Clarinet
            # in B-flat", and compare on the significant word.
            _key = re.sub(r"[^a-z ]", " ", _want).split()
            _key = [k for k in _key if len(k) > 2] or [_want]
            _named = []
            for p in _playable:
                _labels = [str(getattr(p, "partName", "") or ""),
                           str(getattr(p, "partAbbreviation", "") or "")]
                try:
                    for _ins in p.getInstruments(recurse=True):
                        _labels.append(str(getattr(_ins, "instrumentName", "") or ""))
                except Exception:
                    pass
                _blob = " ".join(_labels).lower()
                _score = sum(1 for k in _key if k in _blob)
                if _score:
                    _named.append((_score, len(p.flatten().notes), p))
            if _named:
                _named.sort(key=lambda t: (-t[0], -t[1]))
                source_part = _named[0][2]
                print(f"[parse_musicxml] matched part "
                      f"{str(getattr(source_part, 'partName', '') or '?')!r} "
                      f"to instrument {instrument!r} ({len(_playable)} parts in score)")
            elif len(_playable) > 1:
                print(f"[parse_musicxml] WARNING: {len(_playable)} parts and none "
                      f"matched instrument {instrument!r} — using the first, which "
                      f"may be a different line than the student played")
        part = source_part.flatten()

        key_sig = None
        time_sig_str = None
        tempo_marking = None
        tempo_bpm = None

        for el in part.recurse():
            if isinstance(el, m21.key.Key) and key_sig is None:
                key_sig = str(el)
            elif isinstance(el, m21.key.KeySignature) and key_sig is None:
                key_sig = el.asKey().name
            elif isinstance(el, m21.meter.TimeSignature) and time_sig_str is None:
                time_sig_str = el.ratioString
            elif isinstance(el, m21.tempo.MetronomeMark) and tempo_marking is None:
                tempo_marking = str(el)
                tempo_bpm = getattr(el, "number", None)

        # Repeat barlines and DC/DS jumps mean the audio contains passages the
        # note list does not — see the note on `has_repeats` in the return value.
        has_repeats = False
        first_repeat_measure = None
        try:
            for _m in source_part.getElementsByClass(m21.stream.Measure):
                for _el in _m.recurse():
                    if isinstance(_el, m21.bar.Repeat) or isinstance(
                            _el, getattr(m21.repeat, "RepeatExpression", ())):
                        has_repeats = True
                        if _m.number is not None:
                            first_repeat_measure = int(_m.number)
                        break
                if has_repeats:
                    break
        except Exception:
            has_repeats = False
            first_repeat_measure = None
        if has_repeats:
            print("[parse_musicxml] WARNING: score contains repeats and they are "
                  "NOT expanded — if the student played them, every measure after "
                  "the first repeat may be misaligned")

        # Crescendo/diminuendo wedges. An unusual score (no spanners, a malformed
        # one) must not fail the whole parse over a feature this is purely
        # additive to.
        wedges_out: list[dict] = []
        try:
            for _w in part.recurse().getElementsByClass(m21.dynamics.DynamicWedge):
                try:
                    _first, _last = _w.getFirst(), _w.getLast()
                    _m0 = getattr(_first, "measureNumber", None) if _first is not None else None
                    _m1 = getattr(_last, "measureNumber", None) if _last is not None else None
                    if _m0 is None:
                        continue
                    if _m1 is None or _m1 < _m0:
                        _m1 = _m0
                    kind = "cresc" if isinstance(_w, m21.dynamics.Crescendo) else "dim"
                    wedges_out.append({"kind": kind, "start_measure": int(_m0),
                                        "end_measure": int(_m1)})
                except Exception:
                    continue
        except Exception as e:
            print(f"[parse_musicxml] wedge parse error (non-fatal): {e}")
            wedges_out = []

        measures_out = []
        measure_elements = source_part.getElementsByClass(m21.stream.Measure)

        # A dynamic marking applies from where it appears until the next one, so
        # it has to persist across measures rather than being read per note.
        cur_dynamic = None
        # Same idea for time signature: a piece can change meter partway
        # through (confirmed on a real page — see
        # score_pages_with_copista's measure-overflow check, which needs
        # the signature IN EFFECT for each individual measure, not just the
        # piece's opening one, to avoid flagging a genuine mid-piece meter
        # change as a merged/garbled measure).
        cur_time_sig = time_sig_str

        for i, m in enumerate(measure_elements):
            measure_num = m.number if m.number is not None else (start_measure + i)
            notes_out = []

            for _ts in m.getElementsByClass(m21.meter.TimeSignature):
                cur_time_sig = _ts.ratioString

            # Markings sit beside the notes in the measure stream, so collect
            # them in offset order and apply whichever is in force.
            _dyn_at: list[tuple[float, str]] = []
            try:
                for dyn in m.flatten().getElementsByClass(m21.dynamics.Dynamic):
                    v = (getattr(dyn, "value", "") or "").strip().lower()
                    if v:
                        _dyn_at.append((float(dyn.offset), v))
                _dyn_at.sort()
            except Exception:
                _dyn_at = []

            for el in m.flatten().notesAndRests:
                # Advance the prevailing marking to this note's position.
                for _off, _v in _dyn_at:
                    if _off <= float(el.offset) + 1e-6:
                        cur_dynamic = _v
                if isinstance(el, m21.note.Rest):
                    # Rests used to be dropped outright, on the reasoning that
                    # "false rest detection creates bad coaching". That was right
                    # about the risk and wrong about the remedy: a student playing
                    # through a written rest is a real, common mistake nobody was
                    # ever told about. They are kept here; the strictness lives in
                    # find_rest_violations, not in refusing to look.
                    notes_out.append({
                        "pitch": None,
                        "is_rest": True,
                        "beat": float(el.beat),
                        # Monotonic offset from the measure's start, in
                        # quarterLengths — unlike "beat" (which wraps back
                        # to 1 once content runs past the declared time
                        # signature's own beat count, music21's normal
                        # behavior for an overfull measure), "offset" keeps
                        # counting up. score_pages_with_copista's
                        # measure-overflow check needs this to correctly
                        # measure how much TIME a measure's content spans
                        # (not inflated by simultaneous chord tones or
                        # multi-voice writing, which "beat" alone can't
                        # distinguish from sequential, merged content).
                        "offset": float(el.offset),
                        "duration_beats": float(el.duration.quarterLength),
                        "articulation": None,
                        "dynamic": cur_dynamic,
                    })
                    continue
                elif isinstance(el, m21.note.Note):
                    # ALL articulations, not just the first.
                    #
                    # Only `el.articulations[0]` used to be read, and only three
                    # classes were recognised — so a note marked accent+staccato
                    # reported "accent" and lost the staccato. The duration check
                    # then judged a deliberately short note against its full
                    # written value and called it clipped.
                    #
                    # It also tested for "marcato", "wedge" and "portato", which
                    # this parser could never produce: dead strings that read as
                    # coverage. music21's class name is used directly so the
                    # vocabulary cannot drift out of sync again.
                    artic = "/".join(sorted({
                        type(a).__name__.lower() for a in (el.articulations or [])
                    })) or None

                    notes_out.append({
                        "pitch": el.pitch.nameWithOctave,
                        "beat": float(el.beat),
                        "offset": float(el.offset),
                        "duration_beats": float(el.duration.quarterLength),
                        "articulation": artic,
                        # The prevailing marking, carried forward until the next
                        # one — a `p` applies to everything after it, not just
                        # the note it sits under. Was hard-coded None, so nothing
                        # downstream could check dynamics at all.
                        "dynamic": cur_dynamic,
                    })
                elif isinstance(el, m21.chord.Chord):
                    for n in el.notes:
                        notes_out.append({
                            "pitch": n.pitch.nameWithOctave,
                            "beat": float(el.beat),
                            "offset": float(el.offset),
                            "duration_beats": float(el.duration.quarterLength),
                            "articulation": None,
                            "dynamic": cur_dynamic,
                        })

            measures_out.append({
                "number": measure_num,
                "notes": notes_out,
                # The signature in effect for THIS measure specifically —
                # additive, existing consumers that only read "number"/
                # "notes" are unaffected. Added for
                # score_pages_with_copista's measure-overflow check; see
                # cur_time_sig's comment above.
                "time_signature": cur_time_sig,
            })

        print(f"[parse_musicxml] {len(measures_out)} measures, key={key_sig}, time={time_sig_str}")
        return {
            "key_signature": key_sig,
            "time_signature": time_sig_str,
            "tempo_marking": tempo_marking,
            "tempo_bpm": float(tempo_bpm) if tempo_bpm else None,
            "wedges": wedges_out,
            "measures": measures_out,
            "source": "music21",
            # Repeats are NOT expanded. A repeated strain appears once here but
            # twice in the audio, so DTW must fold roughly 2x the events onto the
            # written notes and everything after the repeat is systematically
            # offset — which surfaces as wrong notes and bad timing with nothing
            # in the output to explain it.
            #
            # Expanding is the real fix and is viable (music21's expandRepeats()
            # preserves the printed measure numbers — verified: 1,2,3,4 with a
            # repeat over 1-2 becomes 1,2,1,2,3,4), but a measure number then
            # appears twice at different times, which the measure timeline and
            # Loop windows assume cannot happen. Detect and report it rather than
            # silently producing confident nonsense.
            "has_repeats": has_repeats,
            # Measure number where the first repeat appears. Used by a coverage
            # caveat to name what measure the student should check.
            "first_repeat_measure": first_repeat_measure,
        }

    except Exception as e:
        print(f"[parse_musicxml] error: {e}")
        return {"error": str(e), "measures": []}
    finally:
        os.unlink(xml_path)


def extract_musicxml_from_mxl(mxl_bytes: bytes) -> bytes | None:
    import zipfile, io

    with zipfile.ZipFile(io.BytesIO(mxl_bytes)) as zf:
        xml_files = [
            name for name in zf.namelist()
            if name.lower().endswith((".xml", ".musicxml")) and "meta-inf" not in name.lower()
        ]
        if not xml_files:
            return None
        xml_files.sort(key=lambda name: (0 if "score" in name.lower() else 1, len(name)))
        return zf.read(xml_files[0])


def parse_score_document(score_bytes: bytes, start_measure: int, instrument: str = "") -> dict:
    if score_bytes[:4] == b"PK\x03\x04":
        extracted = extract_musicxml_from_mxl(score_bytes)
        if not extracted:
            return {"error": "MXL archive had no MusicXML payload", "measures": [], "source": "music21"}
        score_bytes = extracted
    return parse_musicxml(score_bytes, start_measure, instrument)


# A real measure's notated content can never legitimately exceed its own
# time signature's capacity — only fall short of it (a pickup/anacrusis
# measure, or a piece's final incomplete measure). 1.5x is a deliberately
# generous margin above 1.0x: confirmed real cases of copista's
# barline-detection failure overflow by 2x or more (two whole measures'
# worth of notes merged into one <measure> — see
# score_pages_with_copista's docstring), so 1.5x already has headroom to
# spare before it would ever risk flagging a legitimate measure.
_MEASURE_OVERFLOW_TOLERANCE = 1.5


def _measure_overflows_time_signature(measure: dict) -> bool:
    """True when a measure's notated content SPANS more time than its own
    time signature can hold — copista's confirmed barline-detection
    failure (two or more real measures merged into one MusicXML <measure>,
    found independently on the cello and trumpet fixtures in "MEDIANT --
    Fix Copista's Measure-Boundary Errors").

    Measured as a SPAN (latest note-end minus earliest note-start, using
    "offset" — monotonic from the measure's start — not "beat", which
    music21 wraps back to 1 once content runs past the declared meter, so
    a wraparound can't hide a real overflow from this check), not a naive
    sum of every note's duration. This is deliberate and was audited after
    the first version (a plain sum) was found to risk false-flagging
    legitimate content it was never tested against:

    - A chord's notes all share one offset — summing each note's full
      duration separately would count a 3-note chord as 3x a single
      note's duration, even though it occupies the SAME span of time. A
      span measurement is unaffected by how many simultaneous notes share
      an offset.
    - Genuine multi-voice writing (two independent lines in one part,
      e.g. music21 Voice sub-streams) similarly occupies overlapping,
      not sequential, time — two full-measure voices together still span
      exactly one measure, not two. A naive sum would double it and
      false-flag an ordinary two-voice measure as a merge.
    - A real merge (confirmed shape) is NOT simultaneous: it's the next
      real measure's notes appended one after another, so their offsets
      keep increasing past the declared meter — the span correctly
      reflects the full merged duration either way.

    Deliberately one-sided: a measure that falls SHORT of its time
    signature (a pickup, or a piece's final incomplete measure) is never
    flagged — those are legitimate and common. Tuplets never cause a
    false positive either: music21's duration.quarterLength already
    reflects a tuplet's actual performed duration (not its written note
    value), so a correctly notated tuplet group spans exactly the
    measure's normal capacity, same as any other measure. Returns False
    (not flagged) when the measure carries no parseable time signature or
    no notes — nothing to check against."""
    ts = measure.get("time_signature") or ""
    if "/" not in ts:
        return False
    try:
        num_str, den_str = ts.split("/", 1)
        expected = float(num_str) * 4.0 / float(den_str)
    except (ValueError, ZeroDivisionError):
        return False
    if expected <= 0:
        return False
    notes = measure.get("notes") or []
    if not notes:
        return False
    starts = [float(n.get("offset") or 0.0) for n in notes]
    ends = [float(n.get("offset") or 0.0) + float(n.get("duration_beats") or 0.0) for n in notes]
    span = max(ends) - min(starts)
    return span > expected * _MEASURE_OVERFLOW_TOLERANCE


def score_pages_with_copista(pages: list[tuple[bytes, str]], start_measure: int, instrument: str = "") -> dict:
    """
    The DEFAULT score-reading engine for visual (photo/PDF) scores as of
    "MEDIANT — P0: Make First-Time Sheet-Music Analysis Affordable"
    (2026-11-29) — see copista_adapter.py's docstring for what it is and
    the comparison it's built on. Mirrors
    page_omr_adapter.score_pages_with_page_omr's contract and return shape
    exactly — same "measures"/"source"/"error"/"partial_error"/
    "failed_pages" fields — so every downstream consumer (score-review,
    score_cache, DTW eligibility, the reference-audio provenance gate)
    treats a copista-sourced score exactly like any other vision-read
    score, without any special-casing.

    Lives here (not in copista_adapter.py) specifically to reuse
    parse_musicxml's existing, already-tested MusicXML-to-canonical-shape
    conversion (instrument-part matching, key/time-signature/tempo/wedge/
    repeat extraction) directly — copista_adapter.py cannot import this
    module's parse_musicxml without a circular import (this module
    imports copista_adapter), so the reuse happens on this side instead.

    parse_musicxml always sets "source": "music21" and numbers measures
    from the MusicXML's own embedded numbers — both are wrong for this
    caller (every per-page copista document starts its own internal
    numbering at 1, with no knowledge of earlier pages), so both are
    overridden here, the same way score_pages_with_page_omr renumbers
    kern_to_measures' per-page output sequentially from start_measure.
    """
    from copista_adapter import run_copista_page

    all_measures: list[dict] = []
    next_number = start_measure
    page_errors: list[str] = []
    failed_pages: list[int] = []
    key_signature = None
    time_signature = None
    tempo_marking = None

    for page_idx, (page_bytes, mime) in enumerate(pages, start=1):
        musicxml_bytes, err = run_copista_page(page_bytes, mime)
        if err:
            page_errors.append(f"page {page_idx}: {err}")
            failed_pages.append(page_idx)
            continue

        res = parse_musicxml(musicxml_bytes, next_number, instrument)
        if res.get("error") or not res.get("measures"):
            page_errors.append(f"page {page_idx}: unparseable copista output "
                                f"({res.get('error') or 'zero measures'})")
            failed_pages.append(page_idx)
            continue

        overflowing = [m.get("number") for m in res["measures"]
                       if _measure_overflows_time_signature(m)]
        if overflowing:
            # A grossly invalid measure must never silently enter DTW
            # grading as if it were ordinary content — the whole page is
            # treated as a failed read, the same as any other page-level
            # copista error, rather than passing merged/garbled measures
            # downstream (see _measure_overflows_time_signature's
            # docstring for what this catches and what it deliberately
            # does not).
            page_errors.append(
                f"page {page_idx}: measure(s) {overflowing} exceed their "
                f"time signature's capacity (likely a merged barline)")
            failed_pages.append(page_idx)
            continue

        if key_signature is None:
            key_signature = res.get("key_signature")
        if time_signature is None:
            time_signature = res.get("time_signature")
        if tempo_marking is None:
            tempo_marking = res.get("tempo_marking")

        for m in res["measures"]:
            m["number"] = next_number
            m["page"] = page_idx
            next_number += 1
        all_measures.extend(res["measures"])

    if not all_measures:
        # No "source" key on a total failure — matches
        # score_pages_with_page_omr's own convention exactly (see
        # _PAGE_OMR_SOURCE's docstring above): a failed read is never
        # attributed to the engine that failed to produce it, since
        # nothing downstream should ever treat this dict as a cached
        # "copista" result (score_cache_matches_engine/
        # is_vision_sourced_score both key off "source").
        return {
            "measures": [], "key_signature": None,
            "time_signature": None, "tempo_marking": None,
            "error": ("copista could not read any page: " + "; ".join(page_errors))
                     if page_errors else "copista returned no measures",
            "failed_pages": failed_pages,
        }

    result = {
        "measures": all_measures, "source": "copista",
        "key_signature": key_signature, "time_signature": time_signature,
        "tempo_marking": tempo_marking,
        "failed_pages": failed_pages,
    }
    if page_errors:
        result["partial_error"] = "; ".join(page_errors)
    return result


def score_dict_to_musicxml(score: dict) -> str | None:
    """
    Renders Mediant's internal score dict ({"measures": [{"number", "notes":
    [{"pitch", "is_rest", "beat", "duration_beats"}]}]} — the same shape
    page_omr_adapter, read_score_notes_claude, and parse_musicxml all
    produce) back out as real MusicXML text, so the browser can show the
    RECOGNIZED notation next to the original upload for the score-review
    checkpoint (see "MEDIANT — Implement Score Verification Before
    Grading"). Built with music21 (already a worker dependency) — no new
    library, no notation editor, just a dict → Stream → MusicXML dump.

    This is a faithful rendering of what was actually recognized, not a
    music-theoretically ideal re-engraving: page-omr never recognizes a
    time signature (score["time_signature"] is always None for it — see
    score_pages_with_page_omr), so each measure's displayed meter is
    DERIVED from that measure's own note/rest durations rather than from
    a separately-recognized key/time glyph that doesn't exist yet. The
    actual measure boundaries themselves come from the engine's real
    barline positions (kern_to_measures assigns by POSITION, not a
    collapsing .number, see that function's own docstring) — unchanged by
    this function — so the student is reviewing the real recognized
    measures/notes, just with an inferred display meter.

    Returns None — the caller must fail safe and skip the preview rather
    than show a misleading reconstruction — when the score has no
    measures, no measure has any actual note/rest content, or building
    the music21 Stream raises for any reason (malformed duration/pitch
    data from a degenerate recognition).
    """
    import music21 as m21

    measures = score.get("measures") or []
    if not measures:
        return None
    if not any(n.get("duration_beats") for m in measures for n in (m.get("notes") or [])):
        return None

    try:
        part = m21.stream.Part()
        prev_meter_num: int | None = None
        for m in measures:
            notes = m.get("notes") or []
            measure = m21.stream.Measure(number=int(m.get("number") or 0))
            total_beats = 0.0
            for n in notes:
                dur = float(n.get("duration_beats") or 0.0)
                if dur <= 0:
                    continue
                if n.get("is_rest") or not n.get("pitch"):
                    el = m21.note.Rest()
                else:
                    el = m21.note.Note(n["pitch"])
                el.duration = m21.duration.Duration(quarterLength=dur)
                measure.append(el)
                total_beats += dur
            # Derived display meter — see docstring. Rounds to the nearest
            # whole quarter-note beat; only inserted when it actually
            # changes from the previous measure so the rendering doesn't
            # show a meter change on every single bar.
            meter_num = max(1, round(total_beats)) if total_beats > 0 else (prev_meter_num or 4)
            if meter_num != prev_meter_num:
                measure.insert(0, m21.meter.TimeSignature(f"{meter_num}/4"))
                prev_meter_num = meter_num
            part.append(measure)

        out_score = m21.stream.Score()
        out_score.append(part)
        musicxml_bytes = m21.musicxml.m21ToXml.GeneralObjectExporter(out_score).parse()
        return musicxml_bytes.decode("utf-8")
    except Exception as e:
        print(f"[score_dict_to_musicxml] failed to render score — failing safe: {e}")
        return None


def find_exported_musicxml(output_dir: str) -> str | None:
    import os

    candidates: list[str] = []
    for root, _, files in os.walk(output_dir):
        for filename in files:
            lower = filename.lower()
            if lower.endswith((".mxl", ".musicxml", ".xml")) and "container.xml" not in lower and "meta-inf" not in lower:
                candidates.append(os.path.join(root, filename))
    if not candidates:
        return None

    candidates.sort(key=lambda path: (0 if path.lower().endswith(".mxl") else 1, len(path)))
    return candidates[0]


def _run_audiveris_command(command: list[str], output_dir: str, env: dict,
                            timeout_s: int) -> tuple[bytes | None, str | None, str]:
    """
    Runs ONE Audiveris CLI invocation and returns (exported bytes,
    exported path, diagnostic text). `exported_bytes`/`exported_path` are
    both None on any failure (non-zero exit, no export found, or a
    timeout); `diagnostic` is always populated (from stderr/stdout, or a
    timeout message) for the caller to log or return as an error detail.
    Never raises.

    Extracted out of convert_visual_score_to_musicxml so the per-row
    Audiveris cross-validation runner (_run_audiveris_on_row) can reuse
    the exact same "run the CLI, find find_exported_musicxml's output,
    read its bytes" logic without duplicating it — the two callers only
    differ in how many commands they try (convert_visual_score_to_musicxml
    retries a plain -export after -transcribe -export fails; a single row
    crop has no page-level transcription step to retry, so it calls this
    once). See docs/superpowers/specs/2026-09-23-audiveris-cross-validation-design.md.
    """
    import subprocess
    try:
        result = subprocess.run(command, capture_output=True, text=True,
                                 timeout=timeout_s, env=env)
    except subprocess.TimeoutExpired:
        return None, None, f"Audiveris timed out after {timeout_s}s"
    diagnostic = (result.stderr or result.stdout or "").strip()
    exported_path = find_exported_musicxml(output_dir)
    if result.returncode != 0 or not exported_path:
        return None, exported_path, diagnostic
    with open(exported_path, "rb") as f:
        return f.read(), exported_path, diagnostic


def convert_visual_score_to_musicxml(score_bytes: bytes, score_mime: str, score_url: str, start_measure: int) -> dict:
    """
    Convert a PDF/image score to MusicXML with Audiveris, then parse it with music21.
    Returns the same ScoreResult shape as parse_musicxml.
    """
    import os
    import tempfile

    suffix = score_suffix(score_bytes, score_mime, score_url)
    if suffix in {".heic", ".heif", ".score"}:
        return {
            "error": f"Visual score format {suffix} is not supported by the OMR worker. Use PDF, PNG, JPG, TIFF, MusicXML, or MXL.",
            "measures": [],
            "source": "audiveris",
        }

    with tempfile.TemporaryDirectory() as tmpdir:
        home_dir = os.path.join(tmpdir, "home")
        input_path = os.path.join(tmpdir, f"score{suffix}")
        output_dir = os.path.join(tmpdir, "audiveris-output")
        config_dir = os.path.join(tmpdir, "xdg-config")
        data_dir = os.path.join(tmpdir, "xdg-data")
        cache_dir = os.path.join(tmpdir, "xdg-cache")
        for path in (home_dir, output_dir, config_dir, data_dir, cache_dir):
            os.makedirs(path, exist_ok=True)
        with open(input_path, "wb") as f:
            f.write(score_bytes)

        env = {
            **os.environ,
            "HOME": home_dir,
            "XDG_CONFIG_HOME": config_dir,
            "XDG_DATA_HOME": data_dir,
            "XDG_CACHE_HOME": cache_dir,
            "JAVA_TOOL_OPTIONS": "-Djava.awt.headless=true",
        }

        commands = [
            ["audiveris", "-batch", "-transcribe", "-export", "-output", output_dir, "--", input_path],
            ["audiveris", "-batch", "-export", "-output", output_dir, "--", input_path],
        ]

        last_output = ""
        exported_bytes = None
        exported_path = None
        for idx, command in enumerate(commands, start=1):
            print(f"[audiveris] running OMR conversion attempt {idx}: {' '.join(command[:-1])} <score>")
            exported_bytes, exported_path, last_output = _run_audiveris_command(
                command, output_dir, env, 300)
            if exported_bytes is not None:
                break
            print(f"[audiveris] attempt {idx} did not produce export. output={last_output[:1000]}")

        if exported_bytes is None:
            return {
                "error": f"Audiveris produced no MusicXML export: {last_output[:500] or 'no output'}",
                "measures": [],
                "source": "audiveris",
            }

        print(f"[audiveris] exported {exported_path}")
        parsed = parse_score_document(exported_bytes, start_measure)
        parsed["source"] = "audiveris+music21"
        parsed["omr_export_path"] = os.path.basename(exported_path)
        return parsed


def _run_audiveris_on_row(row_bytes: bytes) -> dict:
    """
    Runs Audiveris on ONE already-dewarped, already-background-cropped
    row crop (see _prepare_score_rows) and returns the same ScoreResult
    shape as parse_score_document: {"measures": [...], "source":
    "audiveris", ...} on success, or {"error": ..., "measures": []} on
    any failure. Never raises.

    Always anchored at measure 1: Audiveris numbers measures within the
    row it was given, not the piece's global numbering. Aligning that
    row-local numbering to Claude's global numbering is the caller's
    job (read_score_notes_claude), not this function's.

    Runs exactly once per row, unlike Claude's repeated reads — Audiveris
    is a deterministic classical algorithm, so re-running it on the same
    bytes would produce identical output for no new information. See
    docs/superpowers/specs/2026-09-23-audiveris-cross-validation-design.md
    (Non-Goals).

    Kept plain (undecorated) so this test suite can call it directly —
    see run_audiveris_on_row below for the thin Modal-deployable wrapper,
    and _generate_reference_audio's docstring (worker.py:9330-9334) for
    why this split exists in this codebase already.
    """
    import os
    import tempfile

    with tempfile.TemporaryDirectory() as tmpdir:
        home_dir = os.path.join(tmpdir, "home")
        input_path = os.path.join(tmpdir, "row.png")
        output_dir = os.path.join(tmpdir, "audiveris-output")
        for path in (home_dir, output_dir):
            os.makedirs(path, exist_ok=True)
        with open(input_path, "wb") as f:
            f.write(row_bytes)

        env = {
            **os.environ,
            "HOME": home_dir,
            "JAVA_TOOL_OPTIONS": "-Djava.awt.headless=true",
        }
        command = ["audiveris", "-batch", "-transcribe", "-export",
                   "-output", output_dir, "--", input_path]
        exported_bytes, _exported_path, diagnostic = _run_audiveris_command(
            command, output_dir, env, 140)

        if exported_bytes is None:
            return {"error": f"Audiveris produced no export for this row: "
                              f"{diagnostic[:500] or 'no output'}",
                    "measures": []}

        parsed = parse_score_document(exported_bytes, 1)
        parsed["source"] = "audiveris"
        return parsed


@app.function(image=image, timeout=150)
def run_audiveris_on_row(row_bytes: bytes) -> dict:
    """
    Modal-deployable wrapper, invoked via .spawn(). See
    _run_audiveris_on_row for the real logic.

    Decorated with the SAME `image` this whole app already builds —
    Audiveris is already installed there (see the apt_install/run_commands
    block near the top of this file) — so this needs no new Modal image
    or deployment infrastructure. The 150s Modal-level timeout leaves
    margin over the 140s internal subprocess timeout _run_audiveris_on_row
    passes to _run_audiveris_command, which itself leaves margin over the
    60-120s Audiveris typically takes on one row crop (confirmed via a
    live spike against a real photo's row, tonight).
    """
    return _run_audiveris_on_row(row_bytes)


def assign_events_to_measures(
    events: list[dict],
    beat_times: list[float],
    beats_per_measure: int,
    start_measure: int,
) -> list[dict]:
    """
    Assign each audio event to a measure number using beat times.
    Beat 0 in beat_times[] corresponds to measure start_measure, beat 1.
    """
    if not beat_times or not events:
        return events

    result = []
    for ev in events:
        t = ev["time_sec"]
        lo, hi = 0, len(beat_times) - 1
        beat_idx = 0
        while lo <= hi:
            mid = (lo + hi) // 2
            if beat_times[mid] <= t:
                beat_idx = mid
                lo = mid + 1
            else:
                hi = mid - 1

        measure_offset = beat_idx // beats_per_measure
        measure_num = start_measure + measure_offset
        result.append({**ev, "measure": measure_num})

    return result


# ── DTW alignment ─────────────────────────────────────────────────────────

def median(values):
    """
    True median. `sorted(v)[len(v)//2]` takes the UPPER element on an even-length
    list, which biases every even sample upward — and several thresholds here run
    on samples as small as 2 or 4, where that bias is the difference between
    flagging and not flagging. Returns None for an empty input.
    """
    sv = sorted(values)
    n = len(sv)
    if n == 0:
        return None
    return sv[n // 2] if n % 2 else 0.5 * (sv[n // 2 - 1] + sv[n // 2])


_ACCIDENTAL_VALUE = {"#": 1, "♯": 1, "b": -1, "♭": -1, "-": -1}


def midi_from_name(pitch_name: str) -> int | None:
    """
    Convert scientific pitch notation ("F#4", "Bb3", "B-4", "F##4") to MIDI.

    **music21 writes a flat as "-", not "b".** `Pitch('B-4').nameWithOctave` is
    the string "B-4", and `parse_musicxml` feeds exactly that string in here.

    The old pattern was `([#b♯♭]?)(-?\\d+)` — "-" is not in that accidental set,
    so the accidental matched EMPTY and `(-?\\d+)` swallowed "-4" as the octave.
    `midi_from_name("B-4")` returned **-25** for a note whose real MIDI is 70: a
    95-semitone error on every flat note in every MusicXML score, which in flat-key
    repertoire (most clarinet writing) is most of the piece.

    It was invisible because `midi_to_scientific(-25)` renders as "A-4", which
    reads to a musician as A-flat. Downstream it corrupted the DTW cost matrix
    (a real note scores ~86 against a -25 entry, so alignment warps *around*
    every flat note), which in turn produced wrong measure labels, phantom rests
    from the resulting beat-axis holes, and meaningless timing residuals.

    Accidentals are now parsed as a run, so double accidentals ("F##4", "C--4")
    work too. They previously returned None and were silently dropped from the
    expectation set, which let a correctly-played double-accidental note be
    reported as wrong.

    One ambiguity is inherent to music21's format: "C-1" is both "C-flat, octave
    1" and "C, octave -1". Both land in MIDI 0-11, far below any instrument this
    product supports, so the flat reading is taken and the collision is moot.
    """
    import re
    m = re.match(r'^([A-Ga-g])([#♯b♭\-]*)(\d+)$', pitch_name.strip())
    if not m:
        return None
    step, accidentals, octave = m.group(1).upper(), m.group(2), int(m.group(3))
    base = {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}[step]
    acc  = sum(_ACCIDENTAL_VALUE.get(ch, 0) for ch in accidentals)
    return (octave + 1) * 12 + base + acc


def flatten_score_notes(
    score: dict,
    start_measure: int | None = None,
    end_measure: int | None = None,
    beats_per_measure: int | None = None,
) -> list[dict]:
    """
    Flatten a score into the ordered list of pitched notes DTW aligns against,
    restricted to the measures the student actually played.

    The window matters enormously. A photo of two pages can contain 60+ measures
    while the take covers 18 of them; DTW warps the WHOLE audio onto the WHOLE
    note sequence it is given, so handing it the full score stretches those 18
    measures across all 60 and every resulting measure number is wrong. The
    caller knows the range (the student enters start/end measure), so honour it.

    Also stamps abs_beat — the note's position in beats from the start of the
    window — which is what the timing analysis diffs performed onsets against.

    Notes without a parseable pitch are skipped (same rule DTW always used).
    Rests now survive parsing (see collect_rest_windows) but carry pitch=None,
    so this filter is what keeps them out of DTW, which matches pitch
    sequences and would be corrupted by a pitchless entry.

    Returns: [{"midi", "measure", "beat", "dur_beats", "pitch"}]
      beat       — 1-based position within its measure, in the time signature's
                   beat unit (music21's `el.beat`).
      dur_beats  — quarterLength from music21. Equal to the beat unit only in
                   simple metres; treated as approximate for duration checks.
    """
    out: list[dict] = []
    for m in score.get("measures", []):
        num = m.get("number")
        if start_measure is not None and isinstance(num, int) and num < start_measure:
            continue
        if end_measure is not None and isinstance(num, int) and num > end_measure:
            continue
        for note in m.get("notes", []):
            pitch = note.get("pitch")
            if not pitch:
                continue
            midi = midi_from_name(pitch)
            if midi is None:
                continue
            try:
                beat = float(note.get("beat") or 1.0)
            except (TypeError, ValueError):
                beat = 1.0
            try:
                dur = float(note.get("duration_beats") or 0.0)
            except (TypeError, ValueError):
                dur = 0.0
            out.append({
                "midi":      midi,
                "measure":   m["number"],
                "beat":      beat,
                "dur_beats": dur,
                "pitch":     pitch,
                # Needed downstream so a staccato note is not judged "clipped".
                "artic":     (note.get("articulation") or ""),
            })
    # Absolute beat position across the window, derived from the measure NUMBER
    # rather than order of appearance. Rest-only measures are absent from this
    # list (multirests especially — this repertoire opens with an 11-bar rest),
    # so counting appearances would collapse every rest to zero beats and make
    # the timing fit think the player jumped ahead. Using the number lets the
    # rests consume the beats they really occupy.
    bpm_m = max(1, int(beats_per_measure or 4))
    if out:
        first_m = min(sn["measure"] for sn in out)
        for sn in out:
            sn["abs_beat"] = (sn["measure"] - first_m) * bpm_m + (sn["beat"] - 1.0)
    return out


_REST_MIN_BEATS = 1.0   # shorter rests sit inside articulation noise


def collect_rest_windows(score: dict, beats_per_measure: int) -> list[dict]:
    """
    Written rests long enough to be worth checking, as beat spans.

    Deliberately NOT part of flatten_score_notes: that list feeds DTW, which
    matches pitch sequences, and a rest has no pitch. Rests travel separately.

    Rests under one beat are excluded. A staccato passage is full of sub-beat
    silence that the player is correct to leave, and flagging it would recreate
    the "false rest detection creates bad coaching" problem that caused rests to
    be dropped in the first place.

    UNITS — the asymmetry here is the trap. The two fields on a rest are NOT in
    the same unit, and they look like they are:

      `beat`            — music21's `el.beat`, already in NOTATED BEATS.
                          Needs no conversion. Do not "fix" it.
      `duration_beats`  — a music21 quarterLength, despite the name.

    They agree only when the beat IS a quarter. In 6/8 the beat is a dotted
    quarter, so a dotted-quarter rest is 1.5 quarterLengths but exactly ONE
    beat — and reading it raw both stretched the window half a beat past where
    the silence really ends and measured it against `_REST_MIN_BEATS` on the
    wrong scale. `quarter_lengths_per_beat` is the single definition of that
    conversion (the timing duration check uses it for the same reason); convert
    the duration through it, and leave `beat` alone.
    """
    ql_per_beat = quarter_lengths_per_beat(score.get("time_signature")) or 1.0
    out: list[dict] = []
    for m in score.get("measures", []):
        num = m.get("number")
        if not isinstance(num, int):
            continue
        for n in m.get("notes", []):
            if not n.get("is_rest"):
                continue
            try:
                beat = float(n.get("beat") or 1.0)     # notated beats already
                dur = float(n.get("duration_beats") or 0.0)   # quarterLengths
            except (TypeError, ValueError):
                continue
            beats = dur / ql_per_beat                  # -> notated beats
            # Threshold the CONVERTED value: an eighth rest in 6/8 is a third of
            # a beat, not half of one, and the raw number would judge it wrong.
            if beats < _REST_MIN_BEATS:
                continue
            out.append({"measure": num, "start_beat": beat,
                        "end_beat": beat + beats, "beats": beats})
    return out


def _cluster_sustained_events(events: list[dict]) -> list[list[dict]]:
    """
    Groups PROBE-ORIGIN events (run_pitch_tracking's deliberately dense,
    0.35s-spaced mid-sustain samples — see that function's `from_probe`
    tag) into the preceding cluster when they're almost certainly a
    repeated sample of the SAME physical sound, so DTW aligns against one
    representative per real sound instead of being misled by how many
    times a sustained note happened to get re-sampled.

    An event joins the current cluster when ALL of:
      - it is probe-origin (`from_probe` is True) — an event
        run_pitch_tracking itself believes was a real detected attack
        (`from_probe` False or absent) NEVER joins anything, regardless
        of pitch or timing. This is the one change from an earlier,
        reverted design, which allowed ANY same-pitch, no-release pair to
        merge and consequently merged real, distinct, close-interval
        notes (a 5-note ornament on a real recording, A5,G#5,G#5,A5,A5,
        got treated as one sustained note).
      - its pitch is within 1 semitone of the PREVIOUS event already in
        the cluster (chained, not a fixed anchor — a continuous
        portamento/wide-vibrato sustain can drift gradually by more than
        1 semitone in total while never exceeding 1 semitone step-to-step
        and never triggering a detected release; comparing against a
        fixed first-event anchor would wrongly split that one continuous
        sound partway through the drift).
      - its onset falls at or before the cluster's running `sound_end` —
        run_pitch_tracking's own release-walk never detected the sound
        actually stopping before this next sample started. Kept as a
        secondary, necessary-but-not-sufficient condition alongside
        provenance: provenance alone would also collapse a probe sample
        that lands on a genuinely different note the onset detector
        happened to miss entirely (a known, separately-tracked residual
        gap — see the design spec's Non-Goals).

    `from_probe`/`midi_raw`/`sound_end` are read defensively, not
    required: a missing `from_probe` defaults to False (never collapse —
    unknown provenance must never cause MORE collapsing than the safe
    default), a missing `midi_raw` derives a pitch from `pitches[0]` via
    `midi_from_name`, and a missing `sound_end` defaults to the event's
    own `time_sec` (so it can never pull a later event into its cluster).
    This keeps every pre-existing event shape in this codebase behaving
    exactly as it did before this function existed.

    Input must be pre-sorted by time_sec (dtw_align_to_score already
    receives/produces events in that order). Returns a list of clusters
    in the same order, each a non-empty list of events in time order.
    """
    def _midi(ev):
        if "midi_raw" in ev:
            return ev["midi_raw"]
        pitches = ev.get("pitches") or []
        return midi_from_name(pitches[0]) if pitches else None

    def _sound_end(ev):
        return ev.get("sound_end", ev["time_sec"])

    if not events:
        return []
    clusters: list[list[dict]] = [[events[0]]]
    cluster_sound_end = _sound_end(events[0])
    for ev in events[1:]:
        prev_midi = _midi(clusters[-1][-1])
        this_midi = _midi(ev)
        is_probe = ev.get("from_probe", False)
        same_pitch = (prev_midi is not None and this_midi is not None
                      and abs(this_midi - prev_midi) <= 1)
        no_release_yet = ev["time_sec"] <= cluster_sound_end
        if is_probe and same_pitch and no_release_yet:
            clusters[-1].append(ev)
            cluster_sound_end = max(cluster_sound_end, _sound_end(ev))
        else:
            clusters.append([ev])
            cluster_sound_end = _sound_end(ev)
    return clusters


def _dtw_path(audio_midis: list, score_midis: list) -> list[int]:
    """
    Pure-pitch DTW between one sub-sequence of audio events and one
    sub-sequence of score notes: builds the semitone-distance cost matrix,
    accumulates it under a Sakoe-Chiba band, and tracebacks from the
    best-scoring column of the last row (open-end — see dtw_align_to_score's
    own docstring for why). Factored out so dtw_align_to_score can run it
    once on the whole piece OR multiple times, once per rest-anchored
    segment — the algorithm itself is identical either way.
    """
    import numpy as np

    n, m_len = len(audio_midis), len(score_midis)
    if n == 0 or m_len == 0:
        return []

    SILENCE_COST = 6.0
    cost = np.full((n, m_len), SILENCE_COST, dtype=np.float32)
    for i, a_midi in enumerate(audio_midis):
        if a_midi is not None:
            cost[i] = np.abs(np.array(score_midis, dtype=np.float32) - a_midi)
            # Octave confusion (12 semitones) is common — halve its penalty
            cost[i] = np.minimum(cost[i], np.abs(cost[i] - 12) + 3.0)

    # Sakoe-Chiba band width. MUST be >= abs(n - m_len): a band narrower than
    # the length gap leaves no valid (i, j) at the rows nearest the corner
    # (n-1, m_len-1) -- the forward pass then writes np.inf across that whole
    # row, argmin's fallback silently lands on an arbitrary column, and the
    # traceback's three-way tie on inf==inf==inf always resolves to the
    # diagonal move, free-falling straight back to score index 0 and dumping
    # every audio event along the way onto score note 0's measure. Confirmed
    # on real MusicNet 2288 (n=1104 audio clusters, m_len=761 score notes,
    # gap=343 > old band 276): 342 of 1104 clusters, spanning 0.79-56.24s,
    # all collapsed onto measure 1 before this fix.
    band = max(4, int(max(n, m_len) * 0.25), abs(n - m_len))
    acc = np.full((n, m_len), np.inf, dtype=np.float32)
    acc[0, 0] = cost[0, 0]
    for i in range(1, n):
        j_lo = max(0, i - band)
        j_hi = min(m_len - 1, i + band)
        for j in range(j_lo, j_hi + 1):
            candidates = [acc[i - 1, j]]
            if j > 0:
                candidates.append(acc[i - 1, j - 1])
                candidates.append(acc[i,     j - 1])
            acc[i, j] = cost[i, j] + min(candidates)

    last_row = acc[n - 1]
    j_end = int(np.argmin(last_row)) if np.isfinite(last_row).any() else m_len - 1
    path: list[int] = [0] * n
    i, j = n - 1, j_end
    while i > 0 or j > 0:
        path[i] = j
        if i == 0:
            j -= 1
        elif j == 0:
            i -= 1
        else:
            prev = min(
                (acc[i - 1, j - 1], 0),
                (acc[i - 1, j],     1),
                (acc[i,     j - 1], 2),
            )
            if prev[1] == 0:
                i -= 1; j -= 1
            elif prev[1] == 1:
                i -= 1
            else:
                j -= 1
    path[0] = j
    return path


# Tuning for _find_rest_anchor_checkpoints — see that function's docstring
# for why each threshold is shaped the way it is. Confirmed against real
# MusicNet audio (not guessed): these values gave checkpoints on every
# previously-good piece that still matched (no regressions, mostly
# fallback-to-no-checkpoints) and real, substantial gains on 6 of 9
# catastrophic pieces, after an earlier, wider time window (15% of total
# piece duration) was found to admit unrelated gaps 30-48 seconds away as
# false-positive candidates.
_REST_ANCHOR_MIN_GAP_SEC         = 0.35
_REST_ANCHOR_TIME_TOLERANCE_BEATS = 12.0
_REST_ANCHOR_DUR_RATIO_LO         = 0.4
_REST_ANCHOR_DUR_RATIO_HI         = 2.5


def _find_rest_anchor_checkpoints(
    score: dict, score_notes: list[dict], beats_per_measure: int,
    clusters: list[list[dict]],
) -> list[tuple[int, int, int]]:
    """
    Finds hard resync checkpoints by matching written score rests
    (collect_rest_windows — already used by the rest-violation detector,
    reused here rather than re-deriving rest positions) to real silence in
    the detected audio, so dtw_align_to_score can run as several bounded
    sub-problems instead of one long path.

    Why: a single long pure-pitch DTW path has no way to recover once a
    missed onset (run_pitch_tracking's known onset-detection gap) shifts it
    off the true diagonal — confirmed on real MusicNet audio, the offset
    just grows for the rest of the piece. Three earlier attempts at fixing
    this by biasing the DTW cost with a modeled tempo line each failed
    differently (see docs/superpowers or the Obsidian session notes for
    2026-10-13's "time-anchor" attempts) — every variant either got fooled
    by a single bad anchor point or got outvoted once more than half the
    piece had already drifted. A checkpoint derived from a REST, not a
    tempo guess, sidesteps both failure modes: it doesn't model tempo at
    all, and it only ever activates where the evidence (an audible silence
    where the score says there should be one) is independently confirmed on
    both the score side and the audio side.

    Returns a list of (score_idx_before, score_idx_after, cluster_idx)
    tuples, sorted and filtered to be strictly monotonic in BOTH the score
    and audio dimensions — a real performance plays rests in order, so a
    checkpoint that would go backward in either dimension relative to the
    previous one is a false match, not a real resync point. Returns []
    whenever there's nothing confident to anchor on (too few notes, no
    rests, no audio gaps, or no plausible match) — dtw_align_to_score then
    falls back to exactly today's single whole-piece DTW, unchanged.
    """
    if len(score_notes) < 8 or len(clusters) < 8:
        return []

    rests = collect_rest_windows(score, beats_per_measure)
    if not rests:
        return []

    first_m = min(sn["measure"] for sn in score_notes)
    rest_bounds = []
    for r in rests:
        s = (r["measure"] - first_m) * beats_per_measure + (r["start_beat"] - 1.0)
        e = (r["measure"] - first_m) * beats_per_measure + (r["end_beat"] - 1.0)
        before = [i for i, sn in enumerate(score_notes) if sn["abs_beat"] < s]
        after  = [i for i, sn in enumerate(score_notes) if sn["abs_beat"] >= e]
        if not before or not after:
            continue
        idx_before, idx_after = before[-1], after[0]
        if idx_after <= idx_before:
            continue
        rest_bounds.append({"score_idx_before": idx_before, "score_idx_after": idx_after,
                             "abs_beat_start": s, "rest_beats": r["beats"]})
    if not rest_bounds:
        return []

    gaps = []
    for i in range(len(clusters) - 1):
        end_i = clusters[i][-1].get("sound_end", clusters[i][-1]["time_sec"])
        start_next = clusters[i + 1][0]["time_sec"]
        g = start_next - end_i
        if g >= _REST_ANCHOR_MIN_GAP_SEC:
            gaps.append({"after_cluster_idx": i, "gap_sec": g, "gap_start": end_i})
    if not gaps:
        return []

    rep_times = [c[0]["time_sec"] for c in clusters]
    total_time = rep_times[-1] - rep_times[0]
    total_beats = score_notes[-1]["abs_beat"] - score_notes[0]["abs_beat"]
    if total_time <= 0 or total_beats <= 0:
        return []
    rough_spb = total_time / total_beats

    matches = []
    for rb in rest_bounds:
        target_time = rep_times[0] + rb["abs_beat_start"] * rough_spb
        expected_dur = rb["rest_beats"] * rough_spb
        time_tolerance = _REST_ANCHOR_TIME_TOLERANCE_BEATS * rough_spb
        best, best_score = None, None
        for g in gaps:
            time_diff = abs(g["gap_start"] - target_time)
            if time_diff > time_tolerance:
                continue
            dur_ratio = g["gap_sec"] / expected_dur if expected_dur > 0 else 0
            if not (_REST_ANCHOR_DUR_RATIO_LO <= dur_ratio <= _REST_ANCHOR_DUR_RATIO_HI):
                continue
            # Within this tight a window, closest-in-time is the right
            # tie-break (an earlier version picked the best duration match
            # instead, which backfired: on a wide time window it preferred a
            # coincidentally well-matched gap in a completely different part
            # of the piece over the real, nearby one).
            if best is None or time_diff < best_score:
                best, best_score = g, time_diff
        if best is not None:
            matches.append((rb, best))

    matches.sort(key=lambda m: m[0]["abs_beat_start"])
    checkpoints: list[tuple[int, int, int]] = []
    last_score_idx, last_cluster_idx = -1, -1
    for rb, g in matches:
        if rb["score_idx_before"] > last_score_idx and g["after_cluster_idx"] > last_cluster_idx:
            checkpoints.append((rb["score_idx_before"], rb["score_idx_after"], g["after_cluster_idx"]))
            last_score_idx, last_cluster_idx = rb["score_idx_after"], g["after_cluster_idx"]
    return checkpoints


def dtw_align_to_score(
    events: list[dict],
    score: dict,
    start_measure: int,
    beats_per_measure: int,
    end_measure: int | None = None,
) -> list[dict]:
    """
    Align CREPE pitch events to score measures using Dynamic Time Warping.

    Works by building two sequences:
      - audio_seq: MIDI pitch of each detected event (from CREPE)
      - score_seq: MIDI pitch of each score note, flattened in order

    DTW finds the minimum-cost warping path between them. Each audio event
    is mapped to the score note it best aligns with, and inherits that
    note's measure number and — critically — the note's OWN detected time_sec
    stays on the event, so alignment_ranges built from this reflect where the
    matching PITCH CONTENT was actually heard, not a beat-count estimate. This
    is far more robust to tempo fluctuation, rubato, and hesitations than any
    beat-grid model, and doesn't accumulate drift from a missed/extra beat.

    Works for any score with enough readable note pitches — MusicXML/MXL
    (precise) or Claude-vision-read from a photo (less precise per-note, but
    DTW's global warping path is robust to a few wrong/missing notes since it
    optimizes the WHOLE sequence match, not note-by-note). Declines (returns
    []) if the score has fewer than 4 usable pitched notes; the caller should
    fall back to beat-grid alignment in that case.
    """
    measures = score.get("measures", [])
    if not measures or not events:
        return events

    # Only the measures the student actually played — see flatten_score_notes.
    score_notes = flatten_score_notes(score, start_measure, end_measure, beats_per_measure)
    score_seq: list[tuple[int, int]] = [(sn["midi"], sn["measure"]) for sn in score_notes]

    if len(score_seq) < 4:
        # Return [] (not `events`) so the caller can tell DTW declined and explicitly
        # fall back to beat-grid — the raw `events` have no "measure" key, so silently
        # returning them here used to risk a KeyError downstream wherever code assumes
        # every aligned event carries one.
        print(f"[dtw_align] score has <4 pitched notes — declining, caller should fall back")
        return []

    # Collapse spurious same-pitch re-sampling of one sustained note (vibrato,
    # bow noise, dynamic swells) into one representative per real sound BEFORE
    # building the audio pitch sequence, so DTW aligns against how many notes
    # were actually PLAYED, not how many times run_pitch_tracking happened to
    # sample one of them. See _cluster_sustained_events and the design spec.
    clusters = _cluster_sustained_events(events)
    representatives = [c[0] for c in clusters]

    # Build audio sequence: MIDI pitch per event (use the primary pitch)
    audio_midis: list[int | None] = []
    for ev in representatives:
        pitches = ev.get("pitches", [])
        midi = midi_from_name(pitches[0]) if pitches else None
        audio_midis.append(midi)

    n, m_len = len(audio_midis), len(score_seq)
    score_midis = [s[0] for s in score_seq]

    # Rest-anchored segmentation: run DTW as several independent, bounded
    # sub-problems between checkpoints instead of one long path, when real
    # score rests and real audio silence confidently agree on where those
    # checkpoints are. See _find_rest_anchor_checkpoints's docstring for why
    # this replaces the pure-pitch path's inability to recover from drift.
    # With no checkpoints (the common case — most rest-free or rest-sparse
    # pieces), this reduces to exactly one segment spanning the whole piece,
    # i.e. identical behavior to a single whole-piece DTW call.
    checkpoints = _find_rest_anchor_checkpoints(score, score_notes, beats_per_measure, clusters)
    segments: list[tuple[int, int, int, int]] = []
    prev_c, prev_s = 0, 0
    for score_idx_before, score_idx_after, cluster_idx in checkpoints:
        segments.append((prev_c, cluster_idx + 1, prev_s, score_idx_before + 1))
        prev_c, prev_s = cluster_idx + 1, score_idx_after
    segments.append((prev_c, n, prev_s, m_len))

    path_audio_to_score: list[int] = [0] * n
    for c_start, c_end, s_start, s_end in segments:
        if c_end <= c_start:
            continue
        local_path = _dtw_path(audio_midis[c_start:c_end], score_midis[s_start:s_end])
        for k, p in enumerate(local_path):
            path_audio_to_score[c_start + k] = s_start + p

    if checkpoints:
        print(f"[dtw_align] {len(checkpoints)} rest-anchored checkpoint(s) found — "
              f"ran DTW as {len(segments)} segment(s) instead of one whole-piece path")

    # Map each audio event to a measure number via the score alignment.
    # score_idx is kept too: it indexes flatten_score_notes(score), which carries
    # each note's expected beat position and duration. That's what makes objective
    # timing analysis possible (analyze_timing_vs_score) — previously the matched
    # score note was resolved and then thrown away, keeping only its measure.
    # Stamp the matched score note's own data straight onto the event. The timing
    # analysis then needs no index back into a re-derived list — previously it
    # re-flattened the score itself, so any difference in filtering between the
    # two (exactly what adding the played-range window introduces) would have
    # attributed every residual to the wrong note.
    result = []
    for idx, cluster in enumerate(clusters):
        score_idx = path_audio_to_score[idx]
        sn = score_notes[score_idx]
        match_fields = {
            "measure":         sn["measure"],
            "score_idx":       score_idx,
            "score_beat":      sn["beat"],
            "score_dur_beats": sn["dur_beats"],
            "score_abs_beat":  sn["abs_beat"],
            "score_pitch":     sn["pitch"],
            "score_artic":     sn.get("artic") or "",
        }
        for ev in cluster:
            result.append({**ev, **match_fields})

    # Sanity check: count how many distinct measures were assigned
    measures_hit = len({ev["measure"] for ev in result})
    total_score_measures = len(measures)
    print(f"[dtw_align] {len(events)} raw events collapsed to {len(representatives)} "
          f"alignment nodes ({len(events) - len(representatives)} collapsed)")
    print(f"[dtw_align] {n} audio events → {measures_hit}/{total_score_measures} score measures covered")
    return result


# ── Objective timing analysis ──────────────────────────────────────────────

# Thresholds. Deliberately conservative: a false "you rushed" is worse than a
# missed one, and these are the first objective timing numbers the product has
# emitted, so they should be revisited once real analyses accumulate.
_TIMING_MIN_NOTES        = 8     # below this a tempo fit isn't trustworthy
_TIMING_MIN_SPB          = 0.12  # sanity band for seconds-per-beat (=500 BPM)
_TIMING_MAX_SPB          = 3.0   # (=20 BPM)
_TIMING_PLACEMENT_MS     = 110.0 # |median residual| in a measure to flag placement
_TIMING_DRIFT_PCT        = 7.0   # local-vs-global tempo delta to call rush/drag
_TIMING_DRIFT_MIN_NOTES  = 3     # notes needed in a measure for a local tempo fit
_TIMING_DUR_SHORT        = 0.60  # actual/expected duration ratio → clipped
_TIMING_DUR_LONG         = 1.65  # → held too long
_TIMING_DUR_MIN_MS       = 140.0  # ignore duration errors smaller than this
# How rough the note-to-note timing may be before the fitted line stops being a
# description of this performance at all. Tempo-scaled: 18% of a beat of jitter
# between CONSECUTIVE notes is a lot at any speed, while a fixed millisecond
# figure would be far too strict at slow tempi and far too loose at fast ones.
_TIMING_FIT_MAX_MAD_MS   = 90.0
_TIMING_FIT_MAX_MAD_FRAC = 0.18
# Floor for corroborating a Gemini rhythm claim from CREPE residuals. Must sit
# ABOVE this pipeline's own onset noise — a 23 ms librosa onset grid, 50 ms
# candidate dedupe, and synthetic probes injected every 350 ms inside sustained
# notes — or the gate confirms anything. The previous value, 55 ms, sat inside
# that noise. Tempo-scaled so it means the same thing at any speed.
_TIMING_RHYTHM_CONF_MS   = 70.0
_TIMING_RHYTHM_CONF_FRAC = 0.12


def _robust_linear_fit(xs: list[float], ys: list[float]) -> tuple[float, float, list[float]] | None:
    """
    Least-squares fit y = intercept + slope*x, refit twice after trimming outliers
    beyond 2.5x the median absolute residual.

    Plain least squares is badly skewed by a couple of gross outliers — one long
    hesitation would tilt the whole tempo estimate and smear error across every
    other note. Trimming keeps the fit on the notes that were actually in tempo.

    Returns (intercept, slope, residuals_for_all_inputs) or None if degenerate.
    """
    if len(xs) < 3:
        return None
    idx = list(range(len(xs)))
    intercept = slope = 0.0
    for _ in range(3):
        n = len(idx)
        if n < 3:
            return None
        mx = sum(xs[i] for i in idx) / n
        my = sum(ys[i] for i in idx) / n
        sxx = sum((xs[i] - mx) ** 2 for i in idx)
        if sxx <= 1e-9:
            return None
        sxy = sum((xs[i] - mx) * (ys[i] - my) for i in idx)
        slope = sxy / sxx
        intercept = my - slope * mx
        resid_all = [ys[i] - (intercept + slope * xs[i]) for i in range(len(xs))]
        cur = sorted(abs(resid_all[i]) for i in idx)
        mad = cur[len(cur) // 2]
        if mad <= 1e-6:
            break
        keep = [i for i in idx if abs(resid_all[i]) <= 2.5 * mad]
        if len(keep) < 3 or len(keep) == len(idx):
            idx = keep if len(keep) >= 3 else idx
            break
        idx = keep
    residuals = [ys[i] - (intercept + slope * xs[i]) for i in range(len(xs))]
    return intercept, slope, residuals


def analyze_timing_vs_score(
    aligned: list[dict],
    score: dict,
    beats_per_measure: int,
) -> dict:
    """
    Derive objective timing feedback by diffing performed onsets against the
    score's expected beat positions, using the DTW note correspondence.

    This is the "write down what was played and compare it to the sheet music"
    idea, minus the unreliable step: we never transcribe to notation. DTW already
    tells us which score note each performed note is, and MusicXML already gives
    exact beat positions — so the comparison is an alignment problem (solved)
    rather than a transcription problem (not reliably solved).

    Three independent findings, all with real numbers so they need no external
    corroboration to be stated as fact:
      placement — a measure sitting consistently early/late against the tempo
      drift     — a stretch played faster/slower than the piece's own tempo
      duration  — a note held much longer/shorter than written

    Requires score_idx on the aligned events, i.e. score-DTW alignment. Returns
    {"ok": False, "reason": ...} when the input can't support a trustworthy fit;
    the caller should then emit nothing rather than guess.
    """
    bpm_measure = max(1, int(beats_per_measure or 4))

    # Read the matched score note straight off the event (stamped by
    # dtw_align_to_score). Deliberately NOT re-deriving the score note list here:
    # DTW aligns against the played-measure window only, so a list rebuilt with
    # different filtering would misattribute every residual.
    # One onset per score note: the earliest event mapped to it. DTW is
    # many-to-one (a sustained note yields several CREPE events), and only the
    # first marks the attack.
    onset_by_idx: dict[int, dict] = {}
    for ev in aligned:
        si = ev.get("score_idx")
        t  = ev.get("time_sec")
        if si is None or t is None or ev.get("score_abs_beat") is None:
            continue
        if ev.get("confidence", 100) < 25:
            continue
        cur = onset_by_idx.get(si)
        if cur is None or t < cur["time_sec"]:
            onset_by_idx[si] = ev

    # ── Discard the run-up ──────────────────────────────────────────────────
    # Settling the instrument, a breath, a key click — these produce onsets
    # before any music. If one of them survives into the tempo fit it drags the
    # intercept earlier, and the real first note then measures as "late", which
    # is exactly the pause-before-playing being reported as a late downbeat.
    #
    # Music starts at the first onset with at least two more inside the next two
    # seconds: a phrase arrives in a cluster, a stray noise does not.
    _times = sorted(ev["time_sec"] for ev in onset_by_idx.values())
    _music_t0 = _times[0] if _times else 0.0
    for _i, _t in enumerate(_times):
        if sum(1 for _u in _times[_i:] if _u - _t <= 2.0) >= 3:
            _music_t0 = _t
            break
    _dropped = [si for si, ev in onset_by_idx.items() if ev["time_sec"] < _music_t0 - 0.05]
    for si in _dropped:
        del onset_by_idx[si]
    if _dropped:
        print(f"[timing] dropped {len(_dropped)} run-up onset(s) before "
              f"first note at {_music_t0:.2f}s")

    if len(onset_by_idx) < _TIMING_MIN_NOTES:
        return {"ok": False, "reason": f"only {len(onset_by_idx)} matched onsets"}

    score_notes = {
        si: {"measure": ev["measure"], "beat": ev.get("score_beat") or 1.0,
             "dur_beats": ev.get("score_dur_beats") or 0.0,
             "pitch": ev.get("score_pitch") or "", "abs_beat": ev["score_abs_beat"],
             "artic": (ev.get("score_artic") or "")}
        for si, ev in onset_by_idx.items()
    }

    # How long each matched note actually SOUNDED. DTW is many-to-one, so a
    # sustained note yields several events; the note stops when the last of them
    # stops. `held_sec` comes from CREPE's own frames (see run_pitch_tracking),
    # not from the next onset.
    held_by_idx: dict[int, float] = {}
    for ev in aligned:
        si = ev.get("score_idx")
        if si is None or si not in onset_by_idx:
            continue
        se = ev.get("sound_end")
        if se is None:
            continue
        t0 = onset_by_idx[si]["time_sec"]
        held_by_idx[si] = max(held_by_idx.get(si, 0.0), float(se) - t0)

    pairs = sorted(
        ((score_notes[si]["abs_beat"], ev["time_sec"], si) for si, ev in onset_by_idx.items()),
        key=lambda p: p[0],
    )
    xs = [p[0] for p in pairs]
    ys = [p[1] for p in pairs]

    fit = _robust_linear_fit(xs, ys)
    if fit is None:
        return {"ok": False, "reason": "degenerate tempo fit"}
    intercept, spb, residuals = fit
    if not (_TIMING_MIN_SPB <= spb <= _TIMING_MAX_SPB):
        return {"ok": False, "reason": f"implausible tempo ({spb:.3f} s/beat)"}

    # ── Does the fitted line actually describe this performance? ────────────
    # The only validation used to be the slope sanity band above — "is the tempo
    # between 20 and 500 BPM". Nothing looked at how well the notes sit on the
    # line, even though `_robust_linear_fit` returns the residuals. A fit with
    # 400 ms of scatter emitted `confirmed=True` placement and drift flags
    # exactly as readily as a fit with 15 ms of scatter, and every one of those
    # flags is shown to the student as fact.
    #
    # The statistic is ROUGHNESS — the median jump between CONSECUTIVE
    # residuals — not the spread of the residuals themselves.
    #
    # That distinction is the whole fix. A player who holds one note too long
    # displaces every note after it, so half the piece sits off the line and the
    # spread of residuals is large. The grid is still perfectly good, and that
    # displacement is precisely the finding we want to report. Gating on spread
    # threw away exactly the takes that had something to say (caught by the
    # "note held past its value" test, which this gate broke on its first draft).
    #
    # A coherent displacement is a step: one big jump, small differences
    # everywhere else, so the MEDIAN jump stays small. A grid that genuinely
    # does not describe the performance has notes landing all over the place,
    # and the median jump is large. Roughness separates the two; spread cannot.
    _diffs = sorted(abs(residuals[i] - residuals[i - 1])
                    for i in range(1, len(residuals)))
    _rough = (median(_diffs) or 0.0) * 1000.0
    _fit_limit = max(_TIMING_FIT_MAX_MAD_MS, _TIMING_FIT_MAX_MAD_FRAC * spb * 1000.0)
    if _diffs and _rough > _fit_limit:
        print(f"[timing] tempo fit does not describe this performance: "
              f"note-to-note roughness {_rough:.0f} ms > {_fit_limit:.0f} ms "
              f"at {60.0 / spb:.0f} BPM — no timing flags from this take")
        return {"ok": False,
                "reason": f"tempo fit too rough ({_rough:.0f} ms note-to-note)"}

    # ── The first note played IS the downbeat ───────────────────────────────
    # In unaccompanied playing there is no external clock: the beat grid starts
    # when the player starts. Keep the fitted SLOPE (the tempo the playing
    # establishes) but slide the line so it passes exactly through the first
    # matched onset, so that note's residual is zero by construction and the
    # silence before it cannot be scored at all.
    #
    # Cross-referenced against the note comparison rather than assumed: `pairs`
    # is ordered by the score's own beat axis and each entry carries the score
    # note DTW matched, so pairs[0] is the earliest note of the piece the player
    # actually played — including the case where they began on a pickup or after
    # a rest, since abs_beat already encodes where in the bar it sits.
    first_beat, first_t, first_si = pairs[0]
    anchor_intercept = first_t - spb * first_beat
    residuals = [t - (anchor_intercept + spb * b) for (b, t, _si) in pairs]
    first_measure = score_notes[first_si]["measure"]
    print(f"[timing] grid anchored on the first note played: "
          f"{score_notes[first_si]['pitch'] or '?'} in m.{first_measure} "
          f"at {first_t:.2f}s (beat {score_notes[first_si]['beat']})")

    # Per-measure local tempo, used by both findings below.
    per_measure_pairs: dict[int, list[tuple[float, float]]] = {}
    for (abs_beat, t_actual, si) in pairs:
        per_measure_pairs.setdefault(score_notes[si]["measure"], []).append((abs_beat, t_actual))
    local_spb_by_measure: dict[int, float] = {}
    for m, pts in per_measure_pairs.items():
        if len(pts) < _TIMING_DRIFT_MIN_NOTES:
            continue
        lf = _robust_linear_fit([p[0] for p in pts], [p[1] for p in pts])
        if lf is None:
            continue
        if _TIMING_MIN_SPB <= lf[1] <= _TIMING_MAX_SPB:
            local_spb_by_measure[m] = lf[1]

    # ── Drift: local tempo vs the tempo the player ESTABLISHED at the start ──
    # Not vs the global average: if someone plays half the piece steady and then
    # rushes, the global fit lands between the two, and the steady half gets
    # reported as "dragging" — telling a student they slowed down where they in
    # fact played it correctly. Rushing/dragging musically means departing from
    # the tempo you set, so the opening is the honest reference.
    ordered_measures = sorted(per_measure_pairs.keys())
    ref_pts: list[tuple[float, float]] = []
    for m in ordered_measures:
        ref_pts.extend(per_measure_pairs[m])
        if len(ref_pts) >= max(2 * _TIMING_DRIFT_MIN_NOTES, bpm_measure * 2):
            break
    # …but the opening is only an honest reference if the opening was STEADY.
    # A rubato or fermata'd first phrase makes `ref_spb` meaningless, and since
    # every later measure is then compared against it at a 7% threshold, one
    # expressive opening turns the whole piece into "rushing" or "dragging".
    # Check the opening's own coherence and fall back to the piece fit when it
    # is not a tempo at all — same roughness statistic as the main fit gate.
    ref_spb = spb
    ref_fit = _robust_linear_fit([p[0] for p in ref_pts], [p[1] for p in ref_pts]) if len(ref_pts) >= 3 else None
    if ref_fit and _TIMING_MIN_SPB <= ref_fit[1] <= _TIMING_MAX_SPB:
        _ref_resid = ref_fit[2]
        _ref_rough = (median([abs(_ref_resid[i] - _ref_resid[i - 1])
                              for i in range(1, len(_ref_resid))]) or 0.0) * 1000.0
        _ref_limit = max(_TIMING_FIT_MAX_MAD_MS,
                         _TIMING_FIT_MAX_MAD_FRAC * ref_fit[1] * 1000.0)
        if _ref_rough <= _ref_limit:
            ref_spb = ref_fit[1]
        else:
            print(f"[timing] opening is not steady enough to be the tempo "
                  f"reference (roughness {_ref_rough:.0f} ms) — using the "
                  f"piece-wide fit instead")

    drift: dict[int, dict] = {}
    for m, local_spb in local_spb_by_measure.items():
        # Positive pct = local seconds-per-beat smaller = playing faster = rushing.
        pct = (ref_spb - local_spb) / ref_spb * 100.0
        if abs(pct) >= _TIMING_DRIFT_PCT:
            drift[m] = {
                "pct":       round(abs(pct), 1),
                "direction": "rushing" if pct > 0 else "dragging",
                "local_bpm": round(60.0 / local_spb, 1),
                "piece_bpm": round(60.0 / ref_spb, 1),
            }

    # ── Placement: per-measure median residual against the global fit ──
    # Only meaningful where the measure is IN the piece's tempo: if the measure
    # is itself a tempo change, its notes are "late" because the passage moved,
    # which the drift finding already says better. Reporting both would blame a
    # tempo change on note placement.
    by_measure: dict[int, list[float]] = {}
    note_rows: list[dict] = []
    for (abs_beat, t_actual, si), resid in zip(pairs, residuals):
        sn = score_notes[si]
        ms = resid * 1000.0
        by_measure.setdefault(sn["measure"], []).append(ms)
        note_rows.append({
            "measure": sn["measure"], "beat": sn["beat"], "pitch": sn["pitch"],
            "time_sec": t_actual, "residual_ms": ms,
        })

    # De-trend before judging placement. The grid is pinned to the first note,
    # so a player who gradually falls behind accumulates positive residuals
    # everywhere — which is DRIFT, and the drift finding already says it. Judging
    # each measure against the median residual keeps placement meaning "this bar
    # sits off relative to the rest", not "the piece slowed down".
    _all_resid = sorted(ms for vals in by_measure.values() for ms in vals)
    _resid_centre = _all_resid[len(_all_resid) // 2] if _all_resid else 0.0

    placement: dict[int, dict] = {}
    for m, vals in by_measure.items():
        if m in drift:
            continue
        # You cannot be late to your own opening: the first note played defines
        # the beat, so the measure it lands in is the reference, not a candidate
        # for a late-entry flag. This is the pause-before-playing case.
        if m == first_measure:
            continue
        local_spb = local_spb_by_measure.get(m)
        if local_spb is not None and abs(local_spb - spb) / spb >= 0.05:
            continue  # measure runs at its own tempo — not a placement error
        # A fixed 110ms means very different things at different tempos: at 60bpm
        # it is a ninth of a beat and inaudible; at 200bpm it is more than a third
        # of a beat and glaring. Judge against the beat, with the fixed floor kept
        # as a lower bound so slow music does not become hair-trigger.
        _thresh_ms = max(_TIMING_PLACEMENT_MS, 0.16 * spb * 1000.0)

        # One stray note does not make a late measure — an entry is late when the
        # notes in that bar AGREE that it is. Requiring two and a tight spread
        # stops a single mis-matched onset from producing a downbeat flag.
        if len(vals) < 2:
            continue
        _dev = sorted(vals)
        _spread = _dev[-1] - _dev[0]
        if _spread > max(240.0, 0.5 * spb * 1000.0):
            continue

        sv = sorted(v - _resid_centre for v in vals)
        # A true median. `sv[len(sv)//2]` takes the UPPER element on an
        # even-length list, and the rule above admits as few as two notes — so
        # for a 2-note bar it returned max(v1, v2), i.e. precisely the single
        # worst onset the "two notes must agree" guard exists to exclude.
        #
        # The bias is asymmetric and therefore visible to the user: for late
        # (positive) residuals it picks the larger and OVER-reports "late"; for
        # early (negative) ones it picks the smaller magnitude and UNDER-reports
        # "early". [40, 120] flagged as late (true median 80, under threshold)
        # while [-100, -120] did not flag as early (true median -110, over it).
        _n  = len(sv)
        med = sv[_n // 2] if _n % 2 else 0.5 * (sv[_n // 2 - 1] + sv[_n // 2])
        if abs(med) >= _thresh_ms:
            worst = max((v - _resid_centre for v in vals), key=abs)
            placement[m] = {
                "median_ms": round(med, 1),
                "worst_ms":  round(worst, 1),
                "direction": "late" if med > 0 else "early",
                "n":         len(vals),
            }

    # ── Duration: does each note get the time its written value asks for? ──
    # Compared against the SCORE'S OWN BEAT GAP, not the note's written length.
    # Two things that made correct playing look wrong:
    #
    # 1. Rests. parse_musicxml drops rests, so a quarter followed by a quarter
    #    rest leaves a 2-beat gap against a 1-beat written value — read as "held
    #    twice as long" on a perfectly played bar. The beat axis already places
    #    notes after the rest, so the gap is what the music actually asks for.
    # 2. Units. `beat` and `abs_beat` are in NOTATED BEATS; `dur_beats` is a
    #    quarterLength. They agree only when the beat is a quarter. In 6/8 the
    #    dotted-quarter beat is 1.5 quarterLengths, so every note measured ~33%
    #    short; in 2/2 every note measured twice too long.
    ql_per_beat = quarter_lengths_per_beat(score.get("time_signature")) or 1.0

    durations: dict[int, dict] = {}
    have = sorted(onset_by_idx.keys())
    for si in have:
        nxt = si + 1
        if nxt not in onset_by_idx:
            continue
        sn = score_notes[si]
        gap_beats = score_notes[nxt]["abs_beat"] - sn["abs_beat"]
        if gap_beats <= 0:
            continue                      # chord tone or out-of-order match
        written_ql    = sn.get("dur_beats") or 0.0
        written_beats = written_ql / ql_per_beat
        if written_beats <= 0:
            continue
        # Written longer than the space before the next note means a tie, a
        # second voice, or a parse slip. Not something to judge the player on.
        if written_beats > gap_beats + 0.05:
            continue

        # Measure the HOLD, not the gap to the next note. Those differ exactly
        # where it matters: a note held past its value while the next still
        # arrives on time, or a note clipped short with the next on time, are
        # both invisible in the gap. Fall back to the gap only when CREPE gave
        # us no release for this note.
        expected = written_beats * spb
        held = held_by_idx.get(si)
        if held is not None and held > 0.02:
            actual = held
            measured = "held"
            # A note cannot sound past the next attack on a monophonic
            # instrument; if CREPE ran on, trust the next onset.
            _gap = onset_by_idx[nxt]["time_sec"] - onset_by_idx[si]["time_sec"]
            if _gap > 0:
                actual = min(actual, _gap)
        else:
            actual = onset_by_idx[nxt]["time_sec"] - onset_by_idx[si]["time_sec"]
            expected = gap_beats * spb
            measured = "gap"
        if expected <= 0 or actual <= 0:
            continue

        # Staccato and rests are written short on purpose. A staccato quarter
        # sounds a fraction of its value and that is correct playing, so a
        # "too short" reading there would be a fabricated error.
        # Substrings, matched against music21's own class names (see
        # parse_musicxml): "stacc" covers Staccato and Staccatissimo, "spicc"
        # Spiccato, "marc" Marcato, "stopped"/"wedge" the wedge family. The list
        # previously contained "wedge" and "portato" while the parser emitted
        # only "staccato"/"tenuto"/"accent" — three dead strings that looked
        # like coverage and matched nothing.
        _artic = (sn.get("artic") or "").lower()
        _short_by_design = any(k in _artic for k in
                               ("stacc", "spicc", "marc", "wedge", "portato",
                                "detach", "martele", "martelé"))

        ratio = actual / expected
        delta_ms = (actual - expected) * 1000.0
        if abs(delta_ms) < _TIMING_DUR_MIN_MS:
            continue
        if ratio < 1.0 and (_short_by_design or measured == "gap"):
            # `gap` cannot distinguish a clipped note from a rest that follows,
            # so it is only trusted for the "too long" direction.
            continue
        if ratio <= _TIMING_DUR_SHORT or ratio >= _TIMING_DUR_LONG:
            m = sn["measure"]
            prev = durations.get(m)
            if prev is None or abs(delta_ms) > abs(prev["delta_ms"]):
                # Distance to the next note we could READ, minus this note's
                # written value. This is NOT known to be a rest.
                #
                # parse_musicxml discards rests deliberately (see its comment:
                # "False rest detection creates bad coaching"), so nothing here
                # has rest data at all. The same hole opens whenever a note is
                # missing from the score representation for an unrelated reason:
                # the vision reader returning "p": null for an unreadable
                # notehead (its prompt permits exactly that), a pitch that fails
                # to parse, a measure the reader skipped (its prompt says
                # numbering gaps "are correct and expected"), or a
                # beats_per_measure that disagrees with the real metre.
                #
                # It was previously rendered to the student as "plus the N-beat
                # rest after it", which asserted a rest in passages containing
                # none. Kept as a diagnostic; never stated as fact.
                gap_beats_unexplained = round(gap_beats - written_beats, 3)
                durations[m] = {
                    "beat":      sn["beat"],
                    "pitch":     sn["pitch"],
                    "ratio":     round(ratio, 2),
                    "delta_ms":  round(delta_ms, 1),
                    "direction": "short" if ratio <= _TIMING_DUR_SHORT else "long",
                    "time_sec":  onset_by_idx[si]["time_sec"],
                    # What the note IS, so the coaching can name it rather than
                    # only quoting milliseconds.
                    "value":        note_value_name(written_ql),
                    "beats_written": round(written_beats, 3),
                    "beats_played":  round(actual / spb, 3) if spb > 0 else None,
                    "measured":     measured,
                    # Diagnostic only — see the comment above. Deliberately
                    # NOT named "rest": we cannot tell a rest from a note
                    # the score reader dropped.
                    "gap_after_beats": (gap_beats_unexplained
                                        if gap_beats_unexplained > 0.05 else 0.0),
                }

    # One explanation per measure, most-fundamental first. These findings are not
    # independent: a measure entered late also compresses the note before the next
    # on-time entry (a spurious "too short"), and a note held past its length skews
    # that measure's local tempo fit (a spurious "rushing"). Reporting the
    # side-effect instead of the cause would send the student after the wrong fix.
    #   placement (entered early/late)  >  duration (note length)  >  drift (tempo)
    for m in placement:
        durations.pop(m, None)
        drift.pop(m, None)
    for m in durations:
        drift.pop(m, None)

    # Piece-level tempo trend. A gradual accelerando never trips the per-measure
    # threshold (each measure is only ~1% off its neighbour) but still adds up to
    # a large change end-to-end, so compare the opening window with the closing one.
    overall = None
    if len(ordered_measures) >= 4:
        tail_pts: list[tuple[float, float]] = []
        for m in reversed(ordered_measures):
            tail_pts[:0] = per_measure_pairs[m]
            if len(tail_pts) >= max(2 * _TIMING_DRIFT_MIN_NOTES, bpm_measure * 2):
                break
        tail_fit = _robust_linear_fit([p[0] for p in tail_pts], [p[1] for p in tail_pts]) if len(tail_pts) >= 3 else None
        if tail_fit and _TIMING_MIN_SPB <= tail_fit[1] <= _TIMING_MAX_SPB:
            end_spb = tail_fit[1]
            pct = (ref_spb - end_spb) / ref_spb * 100.0
            if abs(pct) >= _TIMING_DRIFT_PCT:
                overall = {
                    "pct":        round(abs(pct), 1),
                    "direction":  "accelerating" if pct > 0 else "slowing",
                    "start_bpm":  round(60.0 / ref_spb, 1),
                    "end_bpm":    round(60.0 / end_spb, 1),
                    "measure_lo": ordered_measures[0],
                    "measure_hi": ordered_measures[-1],
                }

    print(f"[timing] fit {60.0 / spb:.1f} BPM from {len(pairs)} notes | "
          f"placement={len(placement)} drift={len(drift)} duration={len(durations)} "
          f"overall={(overall or {}).get('direction')}")

    return {
        "ok": True,
        "spb": spb,
        "bpm": 60.0 / spb,
        "n_notes": len(pairs),
        "placement": placement,
        "drift": drift,
        "durations": durations,
        "overall": overall,
        "notes": note_rows,
    }


# ── Reference MIDI alignment ───────────────────────────────────────────────

def parse_reference_midi(midi_bytes: bytes, start_measure: int) -> list[dict]:
    """
    Parse a reference MIDI into a flat list of note events with real timing.

    Unlike score DTW (which only uses pitch sequences), reference alignment
    also carries time_sec from the reference performance, letting us invert
    the time-warp function and get accurate measure timestamps in student time.

    Returns: [{"midi": int, "time_sec": float, "measure": int, "beat": float,
    "dur_beats": float}]. dur_beats is music21's quarterLength, the same
    convention flatten_score_notes uses for the score-DTW path — needed so
    dtw_align_to_reference can stamp full score_* fields onto aligned
    events and objective timing analysis (analyze_timing_vs_score) isn't
    silently disabled on this alignment path (see dtw_align_to_reference's
    own docstring).
    """
    import tempfile, os
    import music21 as m21

    with tempfile.NamedTemporaryFile(suffix=".mid", delete=False) as f:
        f.write(midi_bytes)
        midi_path = f.name

    try:
        score = m21.converter.parse(midi_path, format="midi")

        # Build a tempo map: list of (offset_quarter_beats, bpm)
        tempo_entries: list[tuple[float, float]] = []
        for el in score.flatten().getElementsByClass(m21.tempo.MetronomeMark):
            if el.number and el.number > 0:
                tempo_entries.append((float(el.offset), float(el.number)))
        if not tempo_entries:
            tempo_entries = [(0.0, 120.0)]
        tempo_entries.sort(key=lambda x: x[0])

        def qb_to_sec(offset_qb: float) -> float:
            """Convert quarter-beat offset to elapsed seconds using the tempo map."""
            elapsed = 0.0
            prev_qb, prev_bpm = 0.0, tempo_entries[0][1]
            for mark_qb, bpm in tempo_entries:
                if mark_qb >= offset_qb:
                    break
                elapsed  += (mark_qb - prev_qb) * (60.0 / prev_bpm)
                prev_qb   = mark_qb
                prev_bpm  = bpm
            elapsed += (offset_qb - prev_qb) * (60.0 / prev_bpm)
            return elapsed

        parts = score.parts
        if not parts:
            return []

        # Use the most note-rich part (likely the solo instrument line)
        source_part = max(parts, key=lambda p: len(p.flatten().notes))

        notes_out: list[dict] = []
        for el in source_part.flatten().notesAndRests:
            if isinstance(el, m21.note.Rest):
                continue
            offset_qb   = float(el.offset)
            time_sec    = qb_to_sec(offset_qb)
            measure_num = getattr(el, "measureNumber", None) or 1

            dur_beats = float(getattr(el, "quarterLength", 0.0) or 0.0)
            if isinstance(el, m21.note.Note):
                notes_out.append({
                    "midi":      el.pitch.midi,
                    "time_sec":  round(time_sec, 3),
                    "measure":   start_measure + measure_num - 1,
                    "beat":      float(getattr(el, "beat", 1.0)),
                    "dur_beats": dur_beats,
                })
            elif isinstance(el, m21.chord.Chord):
                for n in el.notes:
                    notes_out.append({
                        "midi":      n.pitch.midi,
                        "time_sec":  round(time_sec, 3),
                        "measure":   start_measure + measure_num - 1,
                        "beat":      float(getattr(el, "beat", 1.0)),
                        "dur_beats": dur_beats,
                    })

        notes_out.sort(key=lambda n: n["time_sec"])
        print(f"[parse_reference_midi] {len(notes_out)} notes, "
              f"tempo_entries={tempo_entries[:3]}, "
              f"duration={notes_out[-1]['time_sec']:.1f}s" if notes_out else "empty")
        return notes_out

    except Exception as e:
        print(f"[parse_reference_midi] error: {e}")
        return []
    finally:
        os.unlink(midi_path)


def dtw_align_to_reference(
    events: list[dict],
    ref_notes: list[dict],
    start_measure: int,
    beats_per_measure: int | None = None,
) -> tuple[list[dict], list[dict]]:
    """
    Align student CREPE events to a reference MIDI using Dynamic Time Warping.

    This is more accurate than score DTW because:
      - The reference MIDI carries real timing (time_sec per note).
      - DTW finds the optimal pitch alignment.
      - The time-warp path lets us invert reference timestamps into student
        timestamps, giving calibrated measure boundaries in student time.

    Two bugs fixed here that this function's sibling, dtw_align_to_score,
    already had fixed — this one never received either port, and both are
    confirmed live in production (reference-MIDI alignment is priority #1
    in run_full_analysis's alignment order, so any take of a song with a
    reference MIDI uploaded hit both):

    1. CLOSED-end traceback (forced onto ref_notes' last note) stretched a
       take that stopped partway through the reference across every
       remaining unplayed reference measure, smearing every later measure
       number — the exact failure this file's own dtw_align_to_score
       history describes fixing for score DTW. Now an open-end traceback,
       starting from whichever reference index the DTW cost matrix's last
       row actually favors, same as dtw_align_to_score.
    2. Aligned events were stamped with ONLY "measure" — no score_idx,
       score_beat, score_dur_beats, score_abs_beat, or score_pitch. Every
       downstream consumer that needs those fields
       (analyze_timing_vs_score, analyze_dynamics_vs_score's many-to-one
       dedup, _timeline()'s DTW cross-reference, the audio-measured-
       transposition check in find_wrong_note_candidates) gates on
       `score_idx is not None`, so objective timing analysis was SILENTLY
       disabled outright on this alignment path — not degraded, entirely
       absent, with no error or log explaining why. Now stamped the same
       way dtw_align_to_score stamps them, from the matched reference
       note's own data. score_artic is always "" — standard MIDI carries
       no articulation marks, so there is genuinely nothing to stamp there
       (not a gap in this fix).

    Returns:
        (aligned_events, alignment_ranges)
        aligned_events: events with 'measure' and the full score_* fields
        (score_idx, score_beat, score_dur_beats, score_abs_beat,
        score_pitch, score_artic) assigned from the matched reference note
        alignment_ranges: [{"measure": int, "start": float, "end": float}]
    """
    import numpy as np

    if not ref_notes or not events:
        return events, []

    if len(ref_notes) < 4:
        print("[dtw_align_to_reference] reference has <4 notes — skipping")
        return events, []

    # ── Build sequences ────────────────────────────────────────────────────
    audio_midis: list[int | None] = []
    for ev in events:
        pitches = ev.get("pitches", [])
        midi    = midi_from_name(pitches[0]) if pitches else None
        audio_midis.append(midi)

    n      = len(audio_midis)
    m_len  = len(ref_notes)
    ref_midis = [r["midi"] for r in ref_notes]

    # ── Cost matrix ────────────────────────────────────────────────────────
    SILENCE_COST = 6.0
    cost = np.full((n, m_len), SILENCE_COST, dtype=np.float32)
    for i, a_midi in enumerate(audio_midis):
        if a_midi is not None:
            cost[i] = np.abs(np.array(ref_midis, dtype=np.float32) - a_midi)
            cost[i] = np.minimum(cost[i], np.abs(cost[i] - 12) + 3.0)

    # ── DTW with Sakoe-Chiba band ──────────────────────────────────────────
    band = max(4, int(max(n, m_len) * 0.25))
    acc  = np.full((n, m_len), np.inf, dtype=np.float32)
    acc[0, 0] = cost[0, 0]
    for i in range(1, n):
        j_lo = max(0, i - band)
        j_hi = min(m_len - 1, i + band)
        for j in range(j_lo, j_hi + 1):
            candidates = [acc[i - 1, j]]
            if j > 0:
                candidates.extend([acc[i - 1, j - 1], acc[i, j - 1]])
            acc[i, j] = cost[i, j] + min(candidates)

    # ── Open-END traceback ───────────────────────────────────────────────
    # Begin from the best-scoring column of the last row rather than forcing
    # the path onto the reference's final note — see this function's own
    # docstring (bug 1) and dtw_align_to_score's identical comment for why
    # a closed end smears every later measure number on a take that stops
    # before the reference does.
    last_row = acc[n - 1]
    j_end = int(np.argmin(last_row)) if np.isfinite(last_row).any() else m_len - 1
    path: list[int] = [0] * n
    i, j = n - 1, j_end
    while i > 0 or j > 0:
        path[i] = j
        if i == 0:
            j -= 1
        elif j == 0:
            i -= 1
        else:
            prev = min(
                (acc[i - 1, j - 1], 0),
                (acc[i - 1, j],     1),
                (acc[i,     j - 1], 2),
            )
            if prev[1] == 0:   i -= 1; j -= 1
            elif prev[1] == 1: i -= 1
            else:              j -= 1
    path[0] = j

    # ── Assign measures AND full score_* fields from reference ────────────
    # abs_beat anchored to this reference's OWN minimum measure, exactly the
    # convention flatten_score_notes uses for the score-DTW path — so a
    # downstream consumer fed either alignment source sees the same shape.
    bpm_m = max(1, int(beats_per_measure or 4))
    first_ref_measure = min(r["measure"] for r in ref_notes)
    aligned: list[dict] = []
    for idx, ev in enumerate(events):
        ref_idx  = path[idx]
        ref_note = ref_notes[ref_idx]
        abs_beat = ((ref_note["measure"] - first_ref_measure) * bpm_m
                    + (ref_note.get("beat", 1.0) - 1.0))
        aligned.append({
            **ev,
            "measure":         ref_note["measure"],
            "score_idx":       ref_idx,
            "score_beat":      ref_note.get("beat", 1.0),
            "score_dur_beats": ref_note.get("dur_beats", 0.0),
            "score_abs_beat":  abs_beat,
            "score_pitch":     midi_to_scientific(ref_note["midi"]),
            "score_artic":     "",
        })

    # ── Build alignment_ranges using the time-warp path ───────────────────
    # For each measure, find the student-time window by inverting the warp:
    # student event[i] aligns with ref_notes[path[i]].
    # Group student event times by their assigned measure.
    ranges_acc: dict[int, dict] = {}
    for idx, ev in enumerate(aligned):
        m = ev["measure"]
        t = ev["time_sec"]
        if m not in ranges_acc:
            ranges_acc[m] = {"start": t, "end": t}
        else:
            ranges_acc[m]["start"] = min(ranges_acc[m]["start"], t)
            ranges_acc[m]["end"]   = max(ranges_acc[m]["end"],   t)

    # Use reference timing to pad measure ends to at least one reference measure length
    ref_measure_dur: dict[int, float] = {}
    for ref_note in ref_notes:
        m = ref_note["measure"]
        if m not in ref_measure_dur:
            ref_measure_dur[m] = 0.0
    # Compute reference measure durations from consecutive measure start times
    sorted_measures = sorted(ref_measure_dur.keys())
    ref_measure_starts: dict[int, float] = {}
    for m in sorted_measures:
        notes_in_m = [r["time_sec"] for r in ref_notes if r["measure"] == m]
        if notes_in_m:
            ref_measure_starts[m] = min(notes_in_m)

    alignment_ranges: list[dict] = []
    for m, r in sorted(ranges_acc.items()):
        # Estimate how long this measure lasted based on the reference duration
        ref_start     = ref_measure_starts.get(m, 0.0)
        next_m        = next((x for x in sorted_measures if x > m), None)
        ref_next_start= ref_measure_starts.get(next_m, ref_start + 2.0) if next_m else ref_start + 2.0
        ref_dur       = max(0.5, ref_next_start - ref_start)

        alignment_ranges.append({
            "measure": m,
            "start":   r["start"],
            "end":     max(r["end"], r["start"] + ref_dur * 0.9),
        })

    measures_hit = len({ev["measure"] for ev in aligned})
    print(f"[dtw_align_to_reference] {n} events → {measures_hit} measures, "
          f"ranges={len(alignment_ranges)}")
    return aligned, alignment_ranges


# ── Modal endpoint ─────────────────────────────────────────────────────────

@app.function(
    image=image,
    timeout=300,
    memory=4096,
    min_containers=1,
)
@modal.fastapi_endpoint(method="POST", docs=True, requires_proxy_auth=True)
def analyze(body: dict) -> dict:
    """
    Main analysis endpoint.
    Accepts video_url (required) and optional score_url.
    Returns combined audio transcription + beat tracking + optional score parsing.
    """
    import httpx

    video_url = body.get("video_url")
    score_url = body.get("score_url")
    score_mime = body.get("score_mime", "")
    instrument = body.get("instrument", "instrument")
    start_measure = int(body.get("start_measure", 1))
    time_sig_hint = body.get("time_sig", "4/4")

    if not video_url:
        return {"error": "video_url is required"}

    try:
        try:
            num, denom = map(int, time_sig_hint.split("/"))
            is_compound = num % 3 == 0 and num // 3 >= 2 and denom >= 8
            beats_per_measure = num // 3 if is_compound else num
        except Exception:
            beats_per_measure = 4

        print(f"[analyze] downloading video from signed URL ({len(video_url)} chars)")
        with httpx.Client(timeout=120) as client:
            video_resp = client.get(video_url, follow_redirects=True)
            video_resp.raise_for_status()
            video_bytes = video_resp.content
        print(f"[analyze] video downloaded: {len(video_bytes):,} bytes")

        wav_bytes, video_duration = extract_audio_from_video(video_bytes)
        print(f"[analyze] audio extracted: {len(wav_bytes):,} bytes, duration={video_duration:.1f}s")

        # Beat tracking first (fast, gives tempo hint)
        beats = run_beat_tracking(wav_bytes)

        # CREPE pitch tracking, guided by beat locations so we don't skip
        # quieter internal moments between strong onsets.
        raw_events = run_pitch_tracking(wav_bytes, guide_times=beats["beat_times"], instrument=instrument)

        beat_times = beats["beat_times"]
        events_with_measures = assign_events_to_measures(
            raw_events, beat_times, beats_per_measure, start_measure
        )

        audio_result = {
            "audio_duration_sec": beats["duration_sec"] or video_duration,
            "events": events_with_measures,
            "tempo_estimate_bpm": beats["tempo_bpm"],
            "tempo_steadiness": "steady",
            "beat_times": beat_times,
            "onset_times": beats["onset_times"],
            "source": "crepe+librosa",
        }

        score_result = None
        if score_url:
            print("[analyze] downloading score from signed URL")
            with httpx.Client(timeout=90) as client:
                score_resp = client.get(score_url, follow_redirects=True)
                score_resp.raise_for_status()
                score_bytes = score_resp.content
            print(f"[analyze] score downloaded: {len(score_bytes):,} bytes, mime={score_mime or '(unknown)'}")

            score_kind = sniff_score_kind(score_bytes, score_mime, score_url)
            print(f"[analyze] score kind: {score_kind}")
            if score_kind in ("xml", "mxl"):
                print("[analyze] parsing structured MusicXML/MXL score")
                score_result = parse_score_document(score_bytes, start_measure, instrument)
            elif score_kind == "visual":
                # Audiveris OMR disabled — takes 60-120s and produces noisy output.
                # Visual scores are read by Claude vision in run_full_analysis instead.
                print(f"[analyze] visual score — skipping Audiveris (handled by Claude vision in async path)")
            else:
                print(f"[analyze] score MIME '{score_mime}' is not supported for score parsing")

        return {
            "audio": audio_result,
            "score": score_result,
            "beats": beats,
        }

    except Exception as e:
        import traceback
        tb = traceback.format_exc()
        print(f"[analyze] ERROR: {e}\n{tb}")
        return {"error": str(e), "traceback": tb}


# ── Helpers for the async full-pipeline ───────────────────────────────────

def parse_mmss_to_seconds(t) -> float | None:
    """
    Parse a Gemini timestamp into seconds. Accepts "M:SS", "MM:SS", "H:MM:SS",
    plain seconds ("12", "12.5"), or numbers. Returns None if unparseable.
    """
    if t is None:
        return None
    if isinstance(t, (int, float)):
        return float(t) if t >= 0 else None
    s = str(t).strip()
    if not s:
        return None
    # Strip a leading "0:" hour field is handled by splitting on ":"
    if ":" in s:
        parts = s.split(":")
        try:
            parts_f = [float(p) for p in parts]
        except ValueError:
            return None
        total = 0.0
        for p in parts_f:
            total = total * 60 + p
        return total if total >= 0 else None
    try:
        v = float(s)
        return v if v >= 0 else None
    except ValueError:
        return None


def repair_truncated_json(text: str) -> str | None:
    """
    Rebuild parseable JSON from a reply that was cut off mid-structure.

    A model that hits max_tokens stops mid-object, so the text ends with
    something like `...,{"number":31,"notes":[{"p":"D` — every enclosing bracket
    is still open. Naively taking up to the last `}` just yields a different
    unbalanced fragment, which is why the score read was failing outright and
    losing every measure rather than the last one or two.

    Strategy: walk the text tracking string/escape state so brackets inside
    string literals are ignored, remember the position after the last element
    that closed cleanly, truncate there, then close whatever is still open.
    Returns None if nothing salvageable.
    """
    depth = 0
    in_str = False
    esc = False
    stack: list[str] = []
    last_good: int | None = None      # index just past a completed element
    last_good_stack: list[str] = []

    for i, ch in enumerate(text):
        if in_str:
            if esc:
                esc = False
            elif ch == '\\':
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch in '{[':
            stack.append(ch)
        elif ch in '}]':
            if not stack:
                break
            stack.pop()
            # A complete element inside a container is a safe cut point.
            if stack:
                last_good = i + 1
                last_good_stack = list(stack)

    if last_good is None:
        return None
    head = text[:last_good]
    closers = ''.join(']' if b == '[' else '}' for b in reversed(last_good_stack))
    return head + closers


def extract_json_object(raw: str) -> dict | None:
    import json, re
    # Strip all markdown code fences regardless of position or leading whitespace
    text = re.sub(r'```(?:json)?\s*', '', raw, flags=re.IGNORECASE).strip()
    start = text.find('{')
    end   = text.rfind('}')
    if start == -1:
        return None
    if end != -1:
        try:
            return json.loads(text[start:end + 1])
        except Exception:
            pass
    # Truncated / malformed — salvage the complete portion rather than losing all.
    repaired = repair_truncated_json(text[start:])
    if repaired:
        try:
            obj = json.loads(repaired)
            print(f"[extract_json_object] salvaged truncated JSON ({len(repaired):,} of {len(text):,} chars)")
            return obj
        except Exception:
            return None
    return None


def upload_video_to_gemini(video_bytes: bytes, mime_type: str, api_key: str) -> str:
    """Upload video to Gemini Files API. Raises on failure — never returns None."""
    import httpx, json, time
    boundary = f"gem_{int(time.time() * 1000)}"
    metadata = json.dumps({"file": {"displayName": "practice-recording"}})
    CRLF = "\r\n"
    pre  = f"--{boundary}{CRLF}Content-Type: application/json; charset=UTF-8{CRLF}{CRLF}{metadata}{CRLF}--{boundary}{CRLF}Content-Type: {mime_type}{CRLF}{CRLF}"
    post = f"{CRLF}--{boundary}--"
    body = pre.encode() + video_bytes + post.encode()
    with httpx.Client(timeout=120) as client:
        resp = client.post(
            f"https://generativelanguage.googleapis.com/upload/v1beta/files?key={api_key}&uploadType=multipart",
            content=body,
            headers={"Content-Type": f"multipart/related; boundary={boundary}"},
        )
        if not resp.is_success:
            raise RuntimeError(f"Gemini upload failed {resp.status_code}: {resp.text[:300]}")
        file_data = resp.json()["file"]
        file_id   = file_data["name"].split("/")[-1]
        state     = file_data.get("state", "PROCESSING")
        print(f"[upload_video_to_gemini] uploaded, file_id={file_id} initial_state={state}")
        for attempt in range(20):
            if state == "ACTIVE":
                break
            time.sleep(3)
            poll = client.get(f"https://generativelanguage.googleapis.com/v1beta/files/{file_id}?key={api_key}")
            # Logging added 2026-09-10 after a take failed with
            # state=UNKNOWN: the old code never logged the poll response's
            # HTTP status or its "error" field, so a genuine Gemini-side
            # processing failure (state=FAILED, with a real reason in
            # "error") was indistinguishable from "still processing" or
            # from the poll request itself failing. A retry with identical
            # inputs succeeded cleanly right after, so this looks like a
            # transient Gemini-side hiccup rather than a bug on this side
            # — but if it recurs, this is what will say why instead of
            # forcing another blind retry-and-hope.
            if not poll.is_success:
                print(f"[upload_video_to_gemini] poll {attempt+1} HTTP {poll.status_code}: {poll.text[:300]}")
            poll_json = poll.json()
            state = poll_json.get("state", "UNKNOWN")
            print(f"[upload_video_to_gemini] poll {attempt+1}: state={state} "
                  f"error={poll_json.get('error')}")
        if state != "ACTIVE":
            raise RuntimeError(
                f"Gemini file never became ACTIVE after 60s "
                f"(final state: {state}, error: {poll_json.get('error')})")
        print(f"[upload_video_to_gemini] file ACTIVE: {file_data['uri']}")
        return file_data["uri"]


# Models to try in order — flash first (faster + cheaper), pro as last resort
GEMINI_MODELS = [
    "gemini-2.5-flash",
    "gemini-2.5-pro",
]


def _instrument_guidance(instrument: str) -> str:
    i = instrument.lower()
    if "clarinet" in i:
        return (f"For {instrument} (clarinet): listen for squeaks and cracks at the register break (throat tones: written G#4–Bb4). "
                "Flag every register break squeak. Also flag: chalumeau register (below written B4) sounding unfocused or hollow; "
                "clarion register (written B4–C6) going sharp from over-blowing; weak or breathy tone from insufficient support. "
                "IMPORTANT: clarinet overblows at the 12th (not the octave). When the player is in the chalumeau register, "
                "the strong 12th harmonic can sound in the upper register — do NOT flag this as a wrong note or upper-register issue "
                "unless you are certain the score and the player's embouchure/register key confirm they are in the clarion register. "
                "Only report upper-register intonation or tone issues when the score clearly shows notes above written Bb4.")
    if any(x in i for x in ("flute", "oboe", "bassoon", "saxophone")):
        return (f"For {instrument} (woodwind): listen specifically for squeaks, cracks, and register breaks — flag every one. "
                "Also flag: over-blowing causing pitch to go sharp in the upper register, weak or breathy tone from insufficient air support, "
                "smeared articulation from poor tongue placement, and octave/register key issues.")
    if any(x in i for x in ("trumpet", "trombone", "french horn", "tuba", "horn")):
        return (f"For {instrument} (brass): flag missed lip slurs, clipped valve attacks, notes that don't speak cleanly, "
                "intonation in the upper register (brass plays sharp when overblown), and breath support failures causing notes to cut out.")
    if "violin" in i or "viola" in i:
        return (
            f"For {instrument} (bowed string — unfretted): hold intonation to a high standard; even 15–20 cents off is flaggable. "
            "INTONATION — flag every note or passage that is sharp or flat, including: shifts that land out of tune, "
            "open-string notes that don't resonate with the stopped pitch, and consistent directional drift (e.g. playing sharp in first position). "
            "Name the specific note and estimate the deviation (e.g. 'B4 roughly 25¢ sharp at m.5 beat 2'). "
            "Note: CREPE pitch analysis may miss the extreme high register (above C7); rely on your audio perception there. "
            "BOW TONE — flag bow scratches (excessive weight or bow moving too slowly), sul tasto sound (bow drifting toward the fingerboard), "
            "glassy thin tone (too near the bridge with too little weight), choked or uncontrolled spiccato in slow passages, "
            "and bow changes that click or interrupt the musical line. "
            "STRING CROSSINGS — flag when an adjacent string sounds accidentally, or when the arc of the crossing is abrupt rather than smooth. "
            "SHIFTS — flag late arrivals, out-of-tune landings, and position changes that disrupt the musical line. "
            "VIBRATO — flag absent vibrato in expressive passages, vibrato that starts too late, or vibrato that is too fast/wide/mechanical."
        )
    if "cello" in i:
        return (
            "For cello (bowed string — unfretted): hold intonation to a high standard; even 15–20 cents off is flaggable. "
            "INTONATION — flag every flat or sharp note. Pay extra attention to thumb position passages (above the harmonic node) "
            "where intonation is hardest. Name the note and direction. "
            "BOW TONE — flag bow scratches (too much arm weight at slow speed), glassy unfocused tone (too little weight or contact point too near bridge), "
            "bow changes that bump or click, and inconsistent sounding point. "
            "SHIFTS — flag late arrivals, out-of-tune landings, and shifts that disrupt the phrase. "
            "STRING CROSSINGS — flag any accidental brushing of adjacent strings. "
            "THUMB POSITION — flag intonation instability in thumb position and any excess thumb pressure that damps the string. "
            "VIBRATO — flag absent or mechanical vibrato in lyrical passages."
        )
    if "double bass" in i or ("bass" in i and "bassoon" not in i and "voice" not in i):
        return (
            "For double bass (bowed string — unfretted): "
            "INTONATION — flag every flat or sharp note; intonation is hardest in upper positions and thumb position. "
            "BOW TONE — flag scratchy or grinding tone from heavy arm or slow bow speed, thin tone from too little weight. "
            "RHYTHM — double bass is the harmonic and rhythmic anchor; flag any dragging, rushing, or unsteady pulse. "
            "SHIFTS — flag late arrivals and out-of-tune landings in position changes."
        )
    if any(x in i for x in ("piano", "keyboard")):
        return (f"For {instrument}: flag wrong notes (name the pitch heard vs. expected), notes that don't speak, "
                "pedaling that creates muddiness over incompatible harmonies, and uneven voicing where the melody disappears.")
    if any(x in i for x in ("voice", "soprano", "alto", "tenor")):
        return (f"For {instrument} (voice): flag pitchy passages (name sharp or flat), unstable or overly wide vibrato, "
                "vowel modifications that change pitch, and breath support failures at phrase ends.")
    return "Flag all audible errors: wrong notes, intonation drift, tone issues, and rhythmic problems."


def _technique_visual_guidance(instrument: str) -> str:
    """Per-instrument visual technique prompts for Gemini's video observation."""
    i = instrument.lower()
    if "violin" in i or "viola" in i:
        return (
            f"For {instrument}: "
            "BOW ARM — observe contact point (is the bow between the bridge and fingerboard, or drifting sul tasto toward the fingerboard?); "
            "bow tilt (hair flat vs. tilted — tilting increases clarity); bow distribution (hogging upper or lower half?); "
            "bow speed (too slow and heavy → scratches; too fast and light → thin tone); "
            "bow changes at the frog and tip — do they flow or bump? "
            "RIGHT WRIST — is the wrist flexible through the bow change, or locked? "
            "LEFT HAND — thumb position (gripping the neck rather than resting?); finger curvature (collapsed or arched?); "
            "left wrist alignment (caving under the neck?). "
            "SHOULDER / CHIN REST — is there visible tension in the left shoulder, neck, or jaw? "
            "Is the instrument held level or drooping?"
        )
    if "cello" in i:
        return (
            "For cello: "
            "BOW ARM — contact point (between bridge and fingerboard?); bow arm path (should travel roughly parallel to the bridge); "
            "bow weight (arm hanging freely vs. pressing or lifting?); bow changes — do they flow? "
            "LEFT HAND — thumb position behind the neck (not squeezing); wrist angle in thumb position (should be neutral, not bent); "
            "finger curvature on the fingerboard. "
            "POSTURE — instrument angle on the endpin (too upright or too horizontal?); "
            "is the left elbow swinging freely to support string crossings? "
            "SEAT HEIGHT — is the player leaning forward from the hips or rounding the back?"
        )
    if "double bass" in i or ("bass" in i and "bassoon" not in i):
        return (
            "For double bass: "
            "BOW ARM — contact point (near the bridge for focused tone); bow arm path; "
            "bow weight (arm weight vs. active pressing?). "
            "LEFT HAND — thumb release in upper positions (thumb should come off the back of the neck); "
            "finger spacing and curvature on the fingerboard. "
            "STANDING POSTURE — instrument angle and player stance; is the back rounded or upright?"
        )
    if any(x in i for x in ("piano", "keyboard")):
        return ("For piano: observe finger curvature (curved vs. flat fingers), wrist height (collapsing below keys?), "
                "arm weight into keys vs. arm tension, pedal foot position, and overall bench height and distance.")
    if any(x in i for x in ("clarinet", "saxophone", "oboe", "bassoon")):
        return (f"For {instrument}: observe instrument angle relative to body, embouchure shape if visible, "
                "finger position over keys (hovering close vs. far), and general posture (shoulders hunched?).")
    if any(x in i for x in ("flute",)):
        return ("For flute: observe head position (tilting down to see keys?), embouchure plate angle, "
                "finger spacing over keys, and any visible tension in the right wrist or arm.")
    if any(x in i for x in ("trumpet", "trombone", "french horn", "tuba", "horn")):
        return (f"For {instrument} (brass): observe embouchure angle and pressure, posture (slumped vs. upright), "
                "breath support posture (diaphragm engagement visible?), and slide/valve hand position.")
    if any(x in i for x in ("voice", "soprano", "alto", "tenor", "bass")):
        return ("For voice: observe posture (chin jutting forward, shoulders raised?), jaw tension, "
                "visible breath support (stomach vs. chest breathing), and general tension in neck/throat.")
    return ("Observe general posture: slouching, raised shoulders, excessive tension in arms or hands, "
            "and any visible mechanical issues with how the instrument is being held or operated.")


def get_measure_positions_gemini(
    score_bytes: bytes, score_mime: str, api_key: str,
    budget: "PaidCallBudget | None" = None,
) -> dict[int, tuple[float, float]]:
    """
    Send the score image to Gemini and ask for the center (x_pct, y_pct) of each
    visible measure, where 0,0 = top-left and 100,100 = bottom-right of the image.
    Returns {measure_number: (x_pct, y_pct)} — empty dict on any failure.

    `budget` was missing entirely until the P0 cost-reduction pass
    (2026-11-29): this is a REAL paid Gemini call (one per page for a
    multi-page score), but it went out through its own raw httpx POST,
    bypassing reserve_gemini_call_budget/PaidCallBudget completely — not
    counted against the per-take $0.25 ceiling, and never logged with a
    `[cost]` line, so it was invisible to both the admission gate AND to
    any later accounting of what a take actually cost. Wired through the
    exact same reserve/settle pattern evaluate_with_gemini already uses;
    a budget-exhausted call fails closed to {} — the same empty-dict
    contract this function already has for every other failure mode, so
    no new shape for callers to handle.
    """
    import httpx, base64, json as _json
    prompt = (
        "You are looking at a sheet music score image. "
        "For every measure visible on the page, identify the approximate center point "
        "as a percentage of the image dimensions (x=0 is the left edge, x=100 is the right; "
        "y=0 is the top edge, y=100 is the bottom). "
        "Use the printed measure numbers if visible; otherwise number sequentially from 1. "
        "Return ONLY valid JSON, no markdown:\n"
        "{\"measures\": [{\"number\": <int>, \"x_pct\": <float>, \"y_pct\": <float>}]}"
    )
    b64 = base64.b64encode(score_bytes).decode()
    parts = [
        {"inlineData": {"mimeType": score_mime, "data": b64}},
        {"text": prompt},
    ]
    _reserved_usd, _budget_ok = reserve_gemini_call_budget(
        parts, "gemini-2.5-flash", api_key, max_output_tokens=2048, budget=budget)
    if not _budget_ok:
        print("[measure_positions] paid-call budget exhausted or uncountable — declining to call")
        return {}
    try:
        with httpx.Client(timeout=30) as client:
            resp = client.post(
                f"https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent?key={api_key}",
                json={
                    "contents": [{"parts": parts}],
                    "generationConfig": {"temperature": 0, "maxOutputTokens": 2048, "responseMimeType": "application/json"},
                },
            )
        if not resp.is_success:
            print(f"[measure_positions] HTTP {resp.status_code}")
            if budget is not None:
                budget.settle(_reserved_usd, 0.0)  # transient failure -- nothing billed
            return {}
        data = resp.json()
        if budget is not None:
            _usage = data.get("usageMetadata") or {}
            budget.settle(_reserved_usd, actual_gemini_call_cost_usd(
                _usage.get("promptTokenCount", 0), _usage.get("candidatesTokenCount", 0)))
            print(f"[cost] get_measure_positions_gemini model=gemini-2.5-flash "
                  f"input_tokens={_usage.get('promptTokenCount', 0)} "
                  f"output_tokens={_usage.get('candidatesTokenCount', 0)}")
        resp_parts = data.get("candidates", [{}])[0].get("content", {}).get("parts", [])
        text = next((p["text"] for p in resp_parts if "text" in p), "")
        text = text.strip().lstrip("```json").lstrip("```").rstrip("```").strip()
        parsed = _json.loads(text)
        result = {}
        for m in parsed.get("measures", []):
            n = m.get("number")
            x = m.get("x_pct")
            y = m.get("y_pct")
            if n is not None and x is not None and y is not None:
                result[int(n)] = (float(x), float(y))
        print(f"[measure_positions] got positions for {len(result)} measures")
        return result
    except Exception as e:
        print(f"[measure_positions] failed: {e}")
        return {}


def evaluate_with_gemini(
    file_uri: str, mime_type: str,
    instrument: str, piece_title: str, composer: str,
    start_measure: int, end_measure: int | None,
    api_key: str,
    user_note: str = "",
    score_bytes: bytes | None = None,
    score_mime: str | None = None,
    score_pages: list[tuple[bytes, str]] | None = None,
    budget: "PaidCallBudget | None" = None,
) -> dict:
    """
    Audio/video analysis via Gemini. When score pages are provided, Gemini receives
    both the score images and the recording, enabling direct score-to-audio comparison
    and accurate printed measure number reporting.

    `score_pages` is every uploaded page in order — Gemini is the component that
    AUTHORS the flags, so whatever it cannot see is not covered by the analysis no
    matter how many pages the reader parsed. `score_bytes`/`score_mime` remain for
    single-page callers and are treated as a one-element page list.
    Raises if ALL models fail — never returns None.
    """
    import httpx, base64
    end_info = f" through measure {end_measure}" if end_measure else ""
    instrument_guidance = _instrument_guidance(instrument)
    technique_guidance  = _technique_visual_guidance(instrument)
    note_block = (
        f'\nSTUDENT NOTE about this recording (subjective context — always prioritize what you actually HEAR/SEE over this; '
        f'use it only to interpret ambiguous moments, never to invent or excuse audible problems): "{user_note}"\n'
        if user_note else ""
    )

    pages_in: list[tuple[bytes, str]] = [
        (b, m) for b, m in (score_pages or []) if b and m
    ]
    if not pages_in and score_bytes and score_mime:
        pages_in = [(score_bytes, score_mime)]
    has_score = bool(pages_in)
    multipage_block = (
        "\nMULTIPLE PAGES: the score images above are consecutive pages of ONE part, in order — "
        "the first image is page 1. Measure numbering runs continuously ACROSS them: the first "
        "measure of page 2 is NOT measure 1, it continues from where page 1 ended. Read every page.\n"
        if len(pages_in) > 1 else ""
    )
    score_block = f"""
SHEET MUSIC: You have the score image above. Read the printed measure numbers directly off the page (look for numbers printed above/below the staff, or boxed rehearsal marks which indicate measure numbers).
{multipage_block}
WHERE THE RECORDING STARTS — CRITICAL: The student's recording BEGINS at printed measure {start_measure}. The very FIRST note you hear (at 0:00) is measure {start_measure} in the score — NOT the first measure printed at the top of the page. The student did NOT play any measures before {start_measure}; ignore everything printed before measure {start_measure}. Align every note you hear to the score starting from measure {start_measure} and count forward from there.

When reporting issues, give the EXACT PRINTED measure number from the score. Every measure number you report MUST be {start_measure} or higher — never report a measure below {start_measure}, because the student did not play those.
IMPORTANT: During a written rest, do NOT flag ambient noise, breathing, page turns, key clicks or room sound — those are not playing and must never become an issue. The ONE thing worth reporting during a rest is the student SUSTAINING A NOTE where the score is silent (they held the previous note through the rest, or came in early). Report that as a rhythm issue naming the measure and timestamp. Otherwise judge only passages where notes are written.
""" if has_score else f"""
No score image provided. The recording starts at measure {start_measure}. Use timestamps only. Every measure number you report MUST be {start_measure} or higher.
IMPORTANT: Judge passages where the student is actively playing. Do NOT flag ambient noise, breathing, page turns or room sound heard during rests or between phrases — those are not playing. The ONE exception is a sustained note held on where the music should be silent; report that as a rhythm issue with its timestamp.
"""

    prompt = f"""PERFORMANCE ANALYSIS TASK. You are analyzing a student's recording of "{piece_title}" by {composer} on {instrument}.
{score_block}
You have access to BOTH the audio AND the video. Listen carefully to the sound for categories 1–5. Observe the player visually for categories 6–7.

CRITICAL — EXAMINE EVERY MEASURE THAT WAS PLAYED, ONE BY ONE:
- Go through the recording measure by measure, from the FIRST measure the student plays to the LAST. Do not sample or summarize — actually inspect each measure in order.
- For EACH played measure, check all seven categories below. If that measure has any issue (even a small one), report it with the measure's timestamp. If a measure is genuinely clean, move on — but you must have considered it.
- The recording may be several minutes long. A typical performance has issues in MANY measures, not just 3-5. It is normal and expected to return 10, 20, or more issues spread across the whole piece. Do NOT stop early or condense the whole piece into a few findings.
- Each issue must carry the correct timestamp for WHERE it occurs in the recording (measured from the start). Issues late in the piece get late timestamps.
- You may report multiple issues in the same measure (e.g. a wrong note AND a dynamics problem). Report each separately.
- Report single-note problems (a crack, one wrong pitch) individually; report sustained problems across a phrase once for that passage.

PASSAGES / MEASURE RANGES — when an issue spans several measures, mark the whole range:
- If a problem continues across multiple measures (a phrase that rushes throughout, a long crescendo that never arrives, the whole piece playing flat), set "measure" to the FIRST measure and "measure_end" to the LAST measure of that passage, and set "time" / "time_end" to the start/end timestamps of the passage.
- Use a range when the issue is genuinely sustained. For a problem confined to one measure, omit "measure_end" (or set it equal to "measure").
- It is fine to mark the entire piece (e.g. "measure": 1, "measure_end": 40) if a single issue truly persists throughout.

{instrument_guidance}
{note_block}
MANDATORY — address all seven categories. Do not skip any:

1. INTONATION (listen): Every passage where pitch is audibly flat or sharp. Give measure number (from the score if available, else timestamp), direction (flat/sharp), and magnitude. If clean, say so.

2. TIMING / RHYTHM (listen): Rushing, dragging, uneven spacing, hesitations, beat instability. Give measure number or timestamp. If solid, say so.

3. WRONG NOTES / CRACKS (listen): Any pitch that doesn't belong, squeaks, tone breaks. Name the note heard if possible.

4. DYNAMICS (listen): Where the student ignores or fails dynamic markings. Is forte actually forte? Does piano recede?

5. TONE QUALITY (listen): Breathy, unfocused, over-pressured, or inconsistent tone. When and where?

6. POSTURE (visual): Observe head/neck alignment, shoulder tension, overall body posture, and how the instrument is supported. If the player is not visible in the frame, write "not visible".

7. TECHNIQUE (visual): {technique_guidance} If not clearly observable from this camera angle, write "not visible".

NAMING A HAND — read this before writing "left" or "right":
- Say left/right from the PLAYER'S OWN perspective, never the viewer's. A camera facing the player mirrors them: the hand appearing on the RIGHT of your view is usually the player's LEFT hand. Front-facing phone cameras often mirror the image as well, so screen position alone cannot settle it.
- Do not infer the hand from screen position. Use where the hand sits ON THE INSTRUMENT, which does not change with camera angle: for clarinet, oboe, saxophone, recorder and flute the UPPER hand (closer to the mouthpiece/headjoint) is the LEFT hand and the LOWER hand is the RIGHT. For guitar the fretting hand is usually the left. For piano, lower pitches are the left hand.
- If only ONE hand is visible, work out which one it is from that rule and say so explicitly (e.g. "left hand (upper, nearest the mouthpiece)"). Never describe a hand that is not in the frame.
- If you cannot tell which hand it is, say "the visible hand" rather than guessing a side. Naming the wrong hand makes the whole observation useless to the student.

DESCRIBING BODY DIRECTION (head tilt, body lean, which way the instrument points) — the same mirroring problem applies here and there is no instrument anchor to check it against:
- This recording is NOT mirrored — it shows the player exactly as a person standing in front of them would see them. A camera facing the player shows the player's own right side on the LEFT side of your view, and the player's own left side on the RIGHT side of your view.
- Always state the direction from the PLAYER'S own body (their left, their right), never from what side of your view it appears on. Invert screen position before naming a side, the same way you already do for hands.
- If you are not confident which way is which after inverting, describe the motion without naming a side (e.g. "the head tilts to one side" or "leans away from center") rather than guessing — a specific side that is wrong is worse than no side at all.

Be specific. For each issue include:
- The PRINTED measure number from the score (e.g. "m.14") — read it directly off the page if the score is provided
- The timestamp in the recording (e.g. "0:08")
- Direction (sharp/flat), magnitude, specific note or passage

TIMESTAMP ACCURACY IS THE MOST IMPORTANT FIELD — the exact location of each issue is computed from its timestamp, so get the time right:
- Give the REAL elapsed time in the recording when each issue occurs ("M:SS"), measured from the start of the audio (0:00 = the first note).
- Different issues happen at DIFFERENT times — never reuse the same timestamp for multiple issues. An issue near the end of a 2-minute recording must have a timestamp near 2:00, not 0:20.
- For the "measure" field, give your best reading of the printed measure number, but do NOT agonize over it or re-count repeatedly — the timestamp is what we rely on. Just make sure a later timestamp never gets an earlier measure.

Return JSON only (no markdown fences). Each issue MUST be an object with "measure" (int — the printed number from the score, or {start_measure} if no score), "time" (string "M:SS"), and "description" (string):
Each issue object may ALSO include "measure_end" (int) and "time_end" ("M:SS") when the issue spans a passage of several measures — omit both for a single-measure issue.
{{
  "intonation_issues": [{{"measure": <int>, "measure_end": <int|omit>, "time": "<M:SS>", "time_end": "<M:SS|omit>", "description": "<note/passage> sounds <sharp|flat> by <magnitude>"}}],
  "rhythm_issues": [{{"measure": <int>, "measure_end": <int|omit>, "time": "<M:SS>", "time_end": "<M:SS|omit>", "description": "<specific observation>"}}],
  "wrong_notes_cracks": [{{"measure": <int>, "measure_end": <int|omit>, "time": "<M:SS>", "time_end": "<M:SS|omit>", "description": "<what was heard vs. expected>"}}],
  "dynamics_issues": [{{"measure": <int>, "measure_end": <int|omit>, "time": "<M:SS>", "time_end": "<M:SS|omit>", "description": "<marking expected vs. what was played>"}}],
  "tone_issues": [{{"measure": <int>, "measure_end": <int|omit>, "time": "<M:SS>", "time_end": "<M:SS|omit>", "description": "<specific description>"}}],
  "posture_issues": ["<specific observation with timestamp if relevant>"],
  "technique_issues": ["<specific observation with timestamp if relevant>"],
  "overall": "<one sentence: the single most important thing to fix>"
}}"""

    # Build Gemini request parts
    parts: list = []
    # One inlineData part per page, IN ORDER — the prompt above tells Gemini the
    # first image is page 1, so order is load-bearing, not cosmetic.
    for pg_bytes, pg_mime in pages_in:
        parts.append({"inlineData": {
            "mimeType": pg_mime, "data": base64.b64encode(pg_bytes).decode()}})
    parts.append({"fileData": {"mimeType": mime_type, "fileUri": file_uri}})
    parts.append({"text": prompt})

    # gemini-2.5 models "think" before answering, and thinking tokens count against
    # maxOutputTokens. With a heavy prompt they can burn the whole budget thinking and
    # return an EMPTY response (finishReason MAX_TOKENS, no text). We bound thinking so
    # tokens are reserved for the actual JSON. Each model is tried with a couple of
    # configs so that if the API rejects `thinkingConfig` we still fall back cleanly.
    def _configs_for(model: str) -> list[dict]:
        think_budget = 0 if "flash" in model else 512
        return [
            {"temperature": 0, "maxOutputTokens": 16384, "responseMimeType": "application/json",
             "thinkingConfig": {"thinkingBudget": think_budget}},
            # Fallback if thinkingConfig is rejected: no thinking cap, but a much larger
            # ceiling so thinking + JSON both fit.
            {"temperature": 0, "maxOutputTokens": 40000, "responseMimeType": "application/json"},
        ]

    def _extract_text(data: dict) -> tuple[str, str]:
        cand = (data.get("candidates") or [{}])[0]
        resp_parts = cand.get("content", {}).get("parts", [])
        text = next((p.get("text", "") for p in resp_parts if not p.get("thought") and p.get("text", "").strip()), "")
        if not text:
            text = next((p.get("text", "") for p in resp_parts if p.get("text", "").strip()), "")
        return text, str(cand.get("finishReason", "?"))

    # Transient upstream failures — capacity spikes and gateway blips, not our
    # request being wrong. Previously each model/config was attempted exactly
    # once with no backoff, so a momentary "high demand" 503 on Gemini failed the
    # entire analysis and threw away the user's upload. These clear on a retry
    # seconds later, which is cheaper than making the student re-record.
    _TRANSIENT_STATUS = {408, 429, 500, 502, 503, 504}
    _RETRY_BUDGET_S   = 100.0   # total time we may spend sleeping between retries
    _MAX_ATTEMPTS     = 3
    import time as _time, random as _random
    _retry_deadline = _time.monotonic() + _RETRY_BUDGET_S

    def _post_gemini(model: str, gen_config: dict):
        url = (f"https://generativelanguage.googleapis.com/v1beta/models/"
               f"{model}:generateContent?key={api_key}")
        body = {"contents": [{"parts": parts}], "generationConfig": gen_config}
        attempt = 0
        while True:
            attempt += 1
            with httpx.Client(timeout=150) as client:
                resp = client.post(url, json=body)
            if resp.is_success or resp.status_code not in _TRANSIENT_STATUS:
                return resp
            if attempt >= _MAX_ATTEMPTS or _time.monotonic() >= _retry_deadline:
                return resp
            # Honour Retry-After when the server sends one; otherwise exponential
            # backoff with jitter so parallel takes don't retry in lockstep.
            ra = (resp.headers.get("Retry-After") or "").strip()
            delay = float(ra) if ra.isdigit() else min(8.0, 1.5 * (2 ** (attempt - 1)))
            delay = min(delay, max(0.0, _retry_deadline - _time.monotonic())) + _random.uniform(0, 0.4)
            print(f"[evaluate_with_gemini] {model} → HTTP {resp.status_code} "
                  f"(transient, attempt {attempt}/{_MAX_ATTEMPTS}) — retrying in {delay:.1f}s")
            _time.sleep(delay)

    last_error = "no models attempted"
    last_status = None
    for model in GEMINI_MODELS:
        try:
            text = ""
            for gen_config in _configs_for(model):
                _reserved_usd, _budget_ok = reserve_gemini_call_budget(
                    parts, model, api_key,
                    max_output_tokens=gen_config.get("maxOutputTokens", 40000), budget=budget)
                if not _budget_ok:
                    last_error = "paid-call budget exhausted or uncountable before the Gemini analysis call"
                    continue  # try next config/model -- same gate applies there too
                resp = _post_gemini(model, gen_config)
                if not resp.is_success:
                    last_status = resp.status_code
                    last_error = f"{model} → HTTP {resp.status_code}: {resp.text[:200]}"
                    print(f"[evaluate_with_gemini] {last_error}")
                    if budget is not None:
                        budget.settle(_reserved_usd, 0.0)  # transient failure -- nothing billed
                    if resp.status_code in (401, 403):
                        raise RuntimeError(f"Gemini auth error ({resp.status_code}) — check GOOGLE_AI_API_KEY")
                    continue  # try next config for this model
                data = resp.json()
                if budget is not None:
                    _usage = data.get("usageMetadata") or {}
                    budget.settle(_reserved_usd, actual_gemini_call_cost_usd(
                        _usage.get("promptTokenCount", 0), _usage.get("candidatesTokenCount", 0)))
                text, finish = _extract_text(data)
                if text:
                    break  # got a usable response
                last_error = f"{model} → empty response (finishReason={finish})"
                print(f"[evaluate_with_gemini] {last_error} | usage={data.get('usageMetadata')}")
            if not text:
                continue  # all configs for this model failed → next model
            parsed = extract_json_object(text)
            if not parsed:
                last_error = f"{model} → JSON parse failed"
                print(f"[evaluate_with_gemini] {last_error}: {text[:200]}")
                continue
            print(f"[evaluate_with_gemini] success via {model} | overall: {str(parsed.get('overall', ''))[:120]}")
            def _vis(items) -> list:
                if not items: return []
                return [x for x in items if "not visible" not in str(x).lower()]
            def _norm(items) -> list:
                """Normalise to list-of-dicts; accept both old string format and new {measure,time,description}."""
                if not items: return []
                out = []
                for x in items:
                    if isinstance(x, dict):
                        out.append(x)
                    elif isinstance(x, str) and x and "not visible" not in x.lower():
                        out.append({"measure": start_measure, "time": "", "description": x})
                return out
            return {
                "intonation_issues":   _norm(parsed.get("intonation_issues", [])),
                "rhythm_issues":       _norm(parsed.get("rhythm_issues", [])),
                "wrong_notes_cracks":  _norm(parsed.get("wrong_notes_cracks", [])),
                "dynamics_issues":     _norm(parsed.get("dynamics_issues", [])),
                "tone_issues":         _norm(parsed.get("tone_issues", [])),
                "posture_issues":      _vis(parsed.get("posture_issues", [])),
                "technique_issues":    _vis(parsed.get("technique_issues", [])),
                "overall":             parsed.get("overall", ""),
            }
        except RuntimeError:
            raise
        except Exception as e:
            last_error = f"{model} → {e}"
            print(f"[evaluate_with_gemini] {last_error}")
            continue

    # A capacity spike is temporary and not the student's fault — say so plainly
    # instead of surfacing a raw provider JSON blob, which reads like the upload
    # was broken and invites them to re-record for no reason.
    if last_status in (429, 503):
        raise RuntimeError(
            "The analysis service is temporarily overloaded (the AI provider is at "
            "capacity right now). Your recording was uploaded fine — press Try again "
            "in a minute and it should go through."
        )
    raise RuntimeError(f"All Gemini models failed. Last error: {last_error}")


def _otsu_threshold(values) -> float:
    """
    Minimal 1D Otsu threshold: picks the cut point that best separates a
    bimodal distribution into two classes by maximizing between-class
    variance. Used to separate "content rows" from "gap rows" by local
    contrast without a hand-tuned constant that would need re-tuning per
    photo's lighting and exposure (a fixed constant is exactly what failed
    here first — see split_page_into_rows).
    """
    import numpy as np
    vmax = float(values.max())
    if vmax <= 0:
        return 0.0
    hist, bin_edges = np.histogram(values, bins=256, range=(0, vmax))
    hist = hist.astype(np.float64)
    total = hist.sum()
    sum_all = float(np.sum(hist * np.arange(256)))
    sum_bg = 0.0
    weight_bg = 0.0
    best_var = 0.0
    best_bin = 0
    for i in range(256):
        weight_bg += hist[i]
        if weight_bg == 0:
            continue
        weight_fg = total - weight_bg
        if weight_fg == 0:
            break
        sum_bg += i * hist[i]
        mean_bg = sum_bg / weight_bg
        mean_fg = (sum_all - sum_bg) / weight_fg
        between_var = weight_bg * weight_fg * (mean_bg - mean_fg) ** 2
        if between_var > best_var:
            best_var = between_var
            best_bin = i
    return float(bin_edges[best_bin])


def _binarize_ink(arr):
    """
    Shared ink/background split for row-image analysis, built on
    _otsu_threshold. Exists because that threshold, used directly as
    `arr < threshold`, is broken on exactly the kind of image
    compute_row_readability's own synthetic tests use: _otsu_threshold
    returns the LEFT EDGE of its winning histogram bin, and on a clean
    two-valued image (background ~250, ink ~0) the winning bin is bin 0,
    whose left edge is 0.0 — so `arr < 0.0` matches nothing. Measured: a
    synthetic two-valued row image (ink=0, background=250) returns a raw
    threshold of 0.0 and an ink count of 0 without this guard. Real
    photographed rows are unaffected — their histograms are continuous,
    not two-valued (measured threshold ~118-129 across the real problem
    photo's 12 rows) — so the guard only fires on the degenerate
    near-binary case.

    Do NOT change _otsu_threshold itself: split_page_into_rows depends on
    its current return value (it thresholds row-wise STD, where a
    threshold of 0 is harmless there).

    Returns (is_ink: bool ndarray, threshold_used: float).
    """
    threshold = _otsu_threshold(arr.flatten())
    if threshold <= arr.min():
        # Degenerate: the winning bin's left edge fell at or below the
        # darkest pixel in the image. Fall back to the midpoint between
        # the dark and light clusters.
        threshold = (float(arr.min()) + float(arr.max())) / 2.0
    return arr < threshold, threshold


# Interline thresholds, calibrated against real evidence, not guesses:
# Audiveris's own algorithm rejected the real problem photo at a measured
# 8px interline as unreliable, and states it wants roughly 300 DPI /
# ~20px interline. 8px is therefore a real, confirmed "poor" data point;
# 18px is a hair under Audiveris's own stated "good" target, kept as the
# floor since nothing in the real photo's own readable rows came close
# enough to justify moving it.
_INTERLINE_POOR_MAX = 11.0
_INTERLINE_GOOD_MIN = 18.0

# Autocorrelation search bounds and confidence bars for _estimate_interline_px
# (see that function for the algorithm). Below this lag, adjacent-row
# anti-aliasing/JPEG smoothing produces autocorrelation "rebounds" that look
# periodic but aren't — measured on every one of the real problem photo's
# 12 rows, an unguarded argmax-in-window search converges on lag 4
# regardless of whether the row has real staff lines.
_INTERLINE_MIN_LAG = 4
# Floor for the search window; bounding it avoids autocorrelation's
# edge-of-window noise (few overlapping samples remain at high lag) being
# mistaken for periodicity — measured: unbounded, the real photo's rows
# with NO detectable staff lines returned lag 40-59 with NEGATIVE
# correlation, i.e. noise, not signal.
#
# 40 was validated ONLY against rows 80-260px tall (this project's own
# problem photo) and was wrongly presented as a universal ceiling — it is
# actually a hard rejection of any interline above 40px, full stop. A
# clean 600-DPI scan, or a tightly-framed phone shot of a single system,
# routinely exceeds 40px interline; those rows measured a genuine,
# accurately-detectable periodicity (e.g. peak_lag=42/48/60, correlation
# well above _INTERLINE_MIN_CONFIDENCE) that this constant discarded
# before the confidence gate ever saw it, producing "poor: no periodic
# staff-line spacing detected" for the best photos this function will
# ever see. The ceiling now SCALES with row height (see
# _estimate_interline_px) instead of being a fixed cap — the
# min-confidence/min-prominence gates above are what actually reject
# noise (they still do, at any lag), not this ceiling; the ceiling's job
# is only to bound the search, not to declare an interline "too large to
# be real".
_INTERLINE_MAX_LAG = 40
# The autocorrelation must rebound by at least this much off its running
# trough to count as a genuine period rather than numeric noise riding on
# an otherwise-monotonic decay — measured: a real row with no periodicity
# wobbles by ~0.01 around a near-flat plateau; every genuine periodic hit
# measured below rebounds by 0.3+.
_INTERLINE_MIN_PROMINENCE = 0.05
# The rebound peak itself must reach this normalized-autocorrelation value.
# Rows with no real staff-line periodicity still occasionally rebound near
# the edge of the search window, but only up to ~0.23 (measured on the real
# photo's row 0); genuine hits measured 0.62-0.87 across both the real
# photo's rows 4-8 and every synthetic fixture.
_INTERLINE_MIN_CONFIDENCE = 0.3

# Sharpness here means literal line-edge THINNESS — 1 / (mean width, in
# pixel-rows, of the contiguous ink-density runs that make up each detected
# staff line) — deliberately NOT a raw gradient magnitude. A raw mean
# |horizontal gradient| over the staff band was tried first and rejected:
# measured, it scored WORSE at higher resolution (1.67 at a 24px interline
# vs 4.26 at 8px) because edge density per pixel rises as an image shrinks
# — backwards from what "sharpness" should mean, and it would have made a
# lower-resolution photo look sharper than a higher-resolution one of the
# same page. Line-edge width in raw pixel-rows does not have that problem:
# measured on the synthetic fixture, an unblurred staff line measures the
# same 2.0px width (a 0.500 thinness score) whether interline is 8px or
# 32px; only actual blur widens it (measured at interline=24: blur radius 0
# -> 2.0px width -> 0.500; radius 2 -> 4.0px -> 0.250; radius 3 -> 6.0px ->
# 0.167).
_SHARPNESS_GOOD_MIN = 0.4
_SHARPNESS_POOR_MAX = 0.2


def _estimate_interline_px(row_ink_fraction):
    """
    Estimate staff-line spacing from a per-pixel-row ink-fraction profile
    via autocorrelation: a genuine periodic signal (repeating staff lines)
    makes the profile's autocorrelation dip then REBOUND at a lag equal to
    the true spacing; blur, sensor noise, and non-periodic content
    (scattered noteheads with no resolvable lines at all) make it decay
    smoothly with no rebound.

    Picking the FIRST rebound — not the global max within the search
    window — matters: on real photographed rows, the global max in-window
    is trivially the smallest lag tried, because anti-aliasing/JPEG
    smoothing makes immediately-adjacent pixel-rows correlate strongly
    whether or not real periodicity exists underneath. Requiring both a
    minimum trough-to-peak rebound (_INTERLINE_MIN_PROMINENCE) and a
    minimum absolute correlation at the peak (_INTERLINE_MIN_CONFIDENCE)
    is what separates the real photo's 5 readable rows (correlation
    0.62-0.87) from its 7 unreadable ones (correlation <=0.23, when they
    rebound at all).

    Returns (interline_px: float|None, confidence: float|None, reason:
    str|None) — confidence is the normalized autocorrelation value at the
    accepted lag, carried only for diagnostics. reason is only populated
    on a None result, and distinguishes two genuinely different failures
    (see _INTERLINE_MAX_LAG's comment): "search window exhausted" means
    the scan never found even a CANDIDATE rebound before running out of
    window — the true period may simply be longer than what was searched,
    which is not the same claim as "this row has no periodic structure at
    all" (the "no periodicity found" case, where a candidate rebound WAS
    found and rejected as too weak/aliased). Reporting both as identically
    "no periodic staff-line spacing detected" told a best-possible,
    high-interline scan the same false thing it told genuine noise.
    """
    import numpy as np
    n = len(row_ink_fraction)
    # The ceiling scales with the row's own height instead of being a
    # fixed cap (see _INTERLINE_MAX_LAG's comment) — a tall row can have a
    # genuinely large interline, and the min-confidence/min-prominence
    # gates below, not this ceiling, are what reject noise at any lag.
    max_lag = min(max(_INTERLINE_MAX_LAG, n // 5), n // 2)
    if max_lag <= _INTERLINE_MIN_LAG:
        return None, None, "row too short to search for periodicity"
    profile = row_ink_fraction - row_ink_fraction.mean()
    if not np.any(profile):
        return None, None, "row has no ink-fraction variation at all"
    ac = np.correlate(profile, profile, mode="full")[n - 1:]
    if ac[0] <= 0:
        return None, None, "row has no ink-fraction variation at all"
    ac = ac / ac[0]
    trough = ac[0]
    lag = 1
    saw_candidate = False
    while lag <= max_lag:
        if ac[lag] < trough:
            trough = ac[lag]
        elif ac[lag] - trough >= _INTERLINE_MIN_PROMINENCE:
            # Found a rebound off the running trough — walk forward to
            # the top of it.
            saw_candidate = True
            peak_lag = lag
            while peak_lag + 1 <= max_lag and ac[peak_lag + 1] >= ac[peak_lag]:
                peak_lag += 1
            if peak_lag >= _INTERLINE_MIN_LAG and ac[peak_lag] >= _INTERLINE_MIN_CONFIDENCE:
                return float(peak_lag), float(ac[peak_lag]), None
            # Rebound too close to the origin (aliasing) or too weak to
            # trust as real periodicity — keep scanning past it.
            trough = ac[peak_lag]
            lag = peak_lag
        lag += 1
    if saw_candidate:
        return None, None, "no periodic staff-line spacing detected"
    return None, None, (f"no autocorrelation rebound found within the "
                         f"{max_lag}px search window — a longer period "
                         f"cannot be ruled out")


def _measure_line_thinness(row_ink_fraction):
    """
    Measures how THIN the detected staff lines are, in pixel-rows, as the
    resolution-independent focus proxy explained in the _SHARPNESS_GOOD_MIN
    comment above. The bar that separates "line" rows from "background/
    notehead" rows is adaptive — the midpoint between the profile's
    median (background plus scattered-notehead baseline) and its max (the
    line peaks) — rather than a fixed constant, because that baseline
    shifts with how notation-dense the row is; a fixed bar tuned against
    the real photo's rows was, in an earlier pass, too strict to find any
    lines on the same photo's own curved, unevenly-lit rows.

    Returns the mean run width in pixel-rows, or None if the profile is
    too flat to find any run at all.
    """
    import numpy as np
    baseline = float(np.median(row_ink_fraction))
    peak = float(row_ink_fraction.max())
    if peak <= baseline:
        return None
    bar = baseline + 0.5 * (peak - baseline)
    widths = []
    run = 0
    for v in row_ink_fraction:
        if v > bar:
            run += 1
        else:
            if run > 0:
                widths.append(run)
            run = 0
    if run > 0:
        widths.append(run)
    if not widths:
        return None
    return float(np.mean(widths))


def _claude_target_size(width: int, height: int, max_edge: int = 2576,
                          max_tokens: int = 4784) -> tuple[int, int]:
    """
    The exact size Claude resizes an image to before padding, computed
    ourselves rather than left to Claude's internal (undocumented-algorithm)
    resize — so we control the resampling quality on notation, which is
    fragile to blurring, and never send more bytes than the model will
    actually use.

    Reference implementation from Anthropic's Vision/Coordinates docs
    ("Resize your image before uploading"), ported as-is. Defaults are the
    high-resolution tier's limits (2576px edge / 4784 visual tokens); pass
    max_edge=1568, max_tokens=1568 for the standard tier. An image already
    within both limits is returned unchanged — this function only ever
    downscales, never upscales.
    """
    import math

    def count_tokens(w: int, h: int) -> int:
        return math.ceil(w / 28) * math.ceil(h / 28)

    def fits(w: int, h: int) -> bool:
        return (math.ceil(w / 28) * 28 <= max_edge
                and math.ceil(h / 28) * 28 <= max_edge
                and count_tokens(w, h) <= max_tokens)

    if fits(width, height):
        return (width, height)
    if height > width:
        resized_h, resized_w = _claude_target_size(height, width, max_edge, max_tokens)
        return (resized_w, resized_h)

    aspect_ratio = width / height
    lo, hi = 1, width  # lo always fits; hi never fits
    while lo + 1 < hi:
        mid = (lo + hi) // 2
        if fits(mid, max(round(mid / aspect_ratio), 1)):
            lo = mid
        else:
            hi = mid
    return (lo, max(round(lo / aspect_ratio), 1))


def _resize_for_claude(image_bytes: bytes, mime: str) -> bytes:
    """
    Resizes an image to the exact size Claude's high-resolution tier will
    use, with a high-quality resample filter (Lanczos) — rather than
    sending an oversized image and trusting Claude's own internal resize,
    whose exact algorithm Anthropic does not publish. A no-op (returns the
    ORIGINAL bytes, not a re-encode) when the image already fits, so an
    already-small crop (e.g. a single measure) never pays a pointless
    re-encode cost or quality loss.

    Never raises — undecodable bytes come back unchanged, same
    no-op-on-failure convention as split_page_into_rows and
    compute_row_readability.
    """
    try:
        from PIL import Image
        import io

        img = Image.open(io.BytesIO(image_bytes))
        w, h = img.size
        target_w, target_h = _claude_target_size(w, h)
        if (target_w, target_h) == (w, h):
            return image_bytes

        resized = img.resize((target_w, target_h), Image.LANCZOS)
        buf = io.BytesIO()
        save_format = "PNG" if mime == "image/png" else "JPEG"
        resized.convert("RGB" if save_format == "JPEG" else img.mode).save(buf, format=save_format)
        return buf.getvalue()
    except Exception as e:
        print(f"[_resize_for_claude] failed, sending original bytes: {e}")
        return image_bytes


def compute_row_readability(row_bytes: bytes) -> dict:
    """
    Measures TWO independent quality signals for one row crop and returns
    the worse of their verdicts:

      * interline_px — the ACTUAL staff-line spacing, measured via
        autocorrelation of the row's per-pixel-row ink-fraction profile
        (see _estimate_interline_px), not a proxy like raw pixel
        dimensions.
      * sharpness — how THIN the detected staff lines are, in pixel-rows
        (see _measure_line_thinness / _SHARPNESS_GOOD_MIN), i.e. how hard
        the ink/paper edges are, measured in a way that does not get
        confused by image resolution.

    Both are needed because they fail INDEPENDENTLY: a photo can be
    high-resolution (generous interline) yet so out of focus that every
    notehead, stem and accidental has smeared together, or perfectly sharp
    yet shot from so far away that nothing is resolvable. Measuring only
    one lets the other through.

    Exists because Audiveris's real, confirmed failure on the actual
    problem photo was driven by interline spacing specifically (measured
    8px against Audiveris's own stated ~20px target), not a generic
    "low resolution" guess. Reuses the row-wise contrast/Otsu technique
    split_page_into_rows already established (via the shared
    _binarize_ink helper), applied at finer grain to find the periodic
    structure of the 5 individual staff lines within ONE system crop
    rather than the gaps BETWEEN systems.

    Returns {"interline_px": float|None, "sharpness": float|None,
    "quality": "good"|"marginal"|"poor", "reasons": [...]}. Never raises —
    undecodable bytes, an empty image, or a crop where no periodic
    staff-line spacing can be confidently found come back as "poor" with
    interline_px=None, same no-op-on-failure convention as
    split_page_into_rows.
    """
    try:
        from PIL import Image
        import numpy as np
        import io

        img = Image.open(io.BytesIO(row_bytes)).convert("L")
        arr = np.array(img).astype(np.float64)
        h, w = arr.shape
        if h == 0 or w == 0:
            return {"interline_px": None, "sharpness": None, "quality": "poor",
                    "reasons": ["empty image"]}

        is_ink, _threshold = _binarize_ink(arr)
        row_ink_fraction = is_ink.sum(axis=1) / w

        interline_px, _confidence, why = _estimate_interline_px(row_ink_fraction)
        if interline_px is None:
            return {"interline_px": None, "sharpness": None, "quality": "poor",
                    "reasons": [why or "no periodic staff-line spacing detected"]}

        line_width = _measure_line_thinness(row_ink_fraction)
        sharpness = (1.0 / line_width) if line_width else None

        reasons = []
        verdicts = []

        if interline_px <= _INTERLINE_POOR_MAX:
            verdicts.append("poor")
            reasons.append(f"interline {interline_px:.1f}px at or below the "
                            f"{_INTERLINE_POOR_MAX}px poor threshold")
        elif interline_px >= _INTERLINE_GOOD_MIN:
            verdicts.append("good")
        else:
            verdicts.append("marginal")
            reasons.append(f"interline {interline_px:.1f}px is between "
                            f"{_INTERLINE_POOR_MAX} and {_INTERLINE_GOOD_MIN}")

        if sharpness is None:
            verdicts.append("poor")
            reasons.append("could not measure staff-line sharpness")
        elif sharpness <= _SHARPNESS_POOR_MAX:
            verdicts.append("poor")
            reasons.append(f"sharpness {sharpness:.3f} at or below the "
                            f"{_SHARPNESS_POOR_MAX} poor threshold (photo looks out of focus)")
        elif sharpness >= _SHARPNESS_GOOD_MIN:
            verdicts.append("good")
        else:
            verdicts.append("marginal")
            reasons.append(f"sharpness {sharpness:.3f} is between "
                            f"{_SHARPNESS_POOR_MAX} and {_SHARPNESS_GOOD_MIN}")

        # The WORSE of the two verdicts wins — a row is only as readable
        # as its weakest independent signal.
        quality = ("poor" if "poor" in verdicts
                   else "marginal" if "marginal" in verdicts
                   else "good")

        return {"interline_px": interline_px, "sharpness": sharpness,
                "quality": quality, "reasons": reasons}
    except Exception as e:
        print(f"[compute_row_readability] could not analyze image, reporting poor: {e}")
        return {"interline_px": None, "sharpness": None, "quality": "poor",
                "reasons": [f"could not analyze image: {e}"]}


_DEWARP_MIN_CURVATURE_PX = 3.0   # below this, treat the row as already flat


def dewarp_row(row_bytes: bytes) -> bytes:
    """
    Detects this row crop's OWN staff-line curve and applies a local
    vertical unwarp so it's flat before recognition — a much smaller
    problem than full-page perspective correction, since split_page_into_rows
    already isolated one system per crop.

    Exists because the real problem photo investigated tonight has visible
    page curvature, and Audiveris (a real OMR engine) misread its clef
    entirely on that photo — plausibly because Audiveris assumes straight,
    parallel staff lines and this page's aren't. Correcting curvature
    locally, per row, is this project's chosen scope cut versus full-page
    perspective correction (see the spec's Non-goals).

    Algorithm: binarize via the shared _binarize_ink helper (see that
    function's docstring for why a raw `arr < _otsu_threshold(...)` call is
    broken on clean two-valued fixtures), then in each of 24 vertical
    strips find candidate STAFF-LINE rows — pixel-rows where ink spans
    most of that strip's width. Track the SAME staff line across strips
    by nearest-neighbor proximity (not by blindly taking the topmost
    candidate in each strip — see below for why that fails), with a
    robust two-round refit that drops any strip whose tracked point still
    ends up an outlier. Fit a quadratic to the surviving points, then
    shift each column vertically by the fitted curve's deviation from the
    center column.

    Tracking staff lines rather than ALL ink is load-bearing: noteheads,
    stems, beams, slurs, dynamics, and rehearsal marks are distributed
    asymmetrically above and below the staff, so an all-ink centroid
    wanders with the music's tessitura rather than with the page's
    geometry — a passage sitting high on the staff would read as
    "curvature" that isn't there, and dewarping would then actively
    introduce distortion into a perfectly flat row. Staff lines are the
    only feature in a system that is supposed to be straight and
    horizontal, which is exactly what makes them the right reference.

    Proximity tracking rather than "topmost candidate per strip" is
    ALSO load-bearing — an earlier version of this function did the
    latter and shipped with real, confirmed curvature still visible in
    its output. Root-caused live against the real problem photo: under
    severe curvature (or a strip with few ink candidates), "topmost"
    does not reliably mean the same physical staff line in every strip —
    one row's per-strip topmost picks measured [144, 34, 93, 102, 67, 71,
    125, 84, 122], not a shape a physical page can bend into, because
    different strips were latching onto different features entirely (a
    rehearsal-number box, a beam, page text). Fitting a quadratic to that
    fits noise, not the page. Confirmed the fix on that same photo's
    worst rows via compute_row_readability as an independent oracle
    (sharpness went from 0.18 "poor" to 0.29 "marginal" on one row) and
    by direct visual inspection of the corrected crops.

    No-ops (returns input unchanged) if the fit's curvature is negligible
    (row is already flat), if the image can't be decoded, or if too few
    strips produce a usable staff reading. Never raises — same
    no-op-on-failure convention as split_page_into_rows and
    compute_row_readability.
    """
    try:
        from PIL import Image
        import numpy as np
        import io

        img = Image.open(io.BytesIO(row_bytes)).convert("L")
        arr = np.array(img).astype(np.float64)
        h, w = arr.shape

        is_ink, _threshold = _binarize_ink(arr)

        # Per-strip candidate staff-line rows: ink spanning most of this
        # strip's width. A notehead or stem covers a few columns; a staff
        # line covers essentially all of them. 24 strips (not 12) — less
        # content per strip means fewer competing non-staff features
        # inside any one strip's window.
        n_strips = 24
        strip_w = max(1, w // n_strips)
        candidates: list[tuple[float, list[float]]] = []
        for i in range(n_strips):
            x0, x1 = i * strip_w, min(w, (i + 1) * strip_w)
            strip = is_ink[:, x0:x1]
            strip_width = max(1, x1 - x0)
            line_rows = np.where(strip.sum(axis=1) / strip_width > 0.7)[0]
            candidates.append(((x0 + x1) / 2, [float(y) for y in line_rows]))

        usable = [c for c in candidates if c[1]]
        if len(usable) < n_strips // 2:
            return row_bytes  # too few reliable strips, don't guess

        # Track the SAME staff line across strips by proximity, instead of
        # independently taking the topmost candidate in each strip
        # (the previous approach). That independent choice is unstable
        # under real curvature: measured on the actual problem photo, one
        # severely curved row's per-strip topmost-row picks were
        # [144, 34, 93, 102, 67, 71, 125, 84, 122] — not a shape a
        # physical page can bend into, because different strips were
        # picking up different ink features entirely (a rehearsal-number
        # box, a beam, text) rather than the same staff line. Fitting a
        # quadratic to that is fitting noise, which is exactly why rows
        # with real, visible curvature were coming out of dewarp_row
        # still visibly curved.
        #
        # Seed from the strip with the fewest candidates (least
        # ambiguous), preferring one near the middle on ties, seeded to
        # the candidate closest to the overall median of every strip's
        # own topmost candidate (a robust starting guess for "where the
        # staff roughly is"). Then propagate outward in both directions,
        # at each step picking the neighbor's candidate closest to the
        # last CHOSEN y — tracking the line's identity by continuity
        # rather than by position-in-list.
        center_x = w / 2
        seed_idx = min(range(len(candidates)),
                       key=lambda i: (len(candidates[i][1]) == 0,
                                      len(candidates[i][1]),
                                      abs(candidates[i][0] - center_x)))
        if not candidates[seed_idx][1]:
            return row_bytes

        chosen: list[float | None] = [None] * len(candidates)
        seed_guess = float(np.median([c[1][0] for c in usable]))
        chosen[seed_idx] = min(candidates[seed_idx][1], key=lambda y: abs(y - seed_guess))

        for i in range(seed_idx + 1, len(candidates)):
            prev_y, cands = chosen[i - 1], candidates[i][1]
            chosen[i] = min(cands, key=lambda y: abs(y - prev_y)) if cands and prev_y is not None else None
        for i in range(seed_idx - 1, -1, -1):
            prev_y, cands = chosen[i + 1], candidates[i][1]
            chosen[i] = min(cands, key=lambda y: abs(y - prev_y)) if cands and prev_y is not None else None

        xs = [candidates[i][0] for i in range(len(candidates)) if chosen[i] is not None]
        ys = [chosen[i] for i in range(len(candidates)) if chosen[i] is not None]
        if len(xs) < n_strips // 2:
            return row_bytes

        # Robust refit: the greedy nearest-neighbor tracking above can
        # still get hijacked onto a wrong candidate at one strip and then
        # propagate that error to every strip after it. Fit once, drop
        # points whose residual is both large in absolute pixel terms (a
        # real staff line is only a few px thick) and an outlier relative
        # to the rest, refit on what's left. Two rounds is enough to clear
        # a single bad hijack without needing a full RANSAC.
        for _ in range(2):
            if len(xs) < n_strips // 2:
                break
            coeffs = np.polyfit(xs, ys, deg=2)
            curve = np.poly1d(coeffs)
            residuals = np.abs(np.array(ys) - curve(np.array(xs)))
            mad = float(np.median(residuals)) or 1.0
            keep = residuals <= max(8.0, mad * 4)
            if bool(keep.all()):
                break
            xs = [x for x, k in zip(xs, keep) if k]
            ys = [y for y, k in zip(ys, keep) if k]

        coeffs = np.polyfit(xs, ys, deg=2)
        curve = np.poly1d(coeffs)
        curve_values = curve(np.arange(w))
        peak_deviation = float(np.max(np.abs(curve_values - curve(center_x))))

        if peak_deviation < _DEWARP_MIN_CURVATURE_PX:
            return row_bytes  # already flat enough, don't introduce noise

        shifts = np.round(curve_values - curve(center_x)).astype(int)
        out = np.full_like(arr, 255.0)  # pad with background, not black
        for x in range(w):
            shift = shifts[x]
            col = arr[:, x]
            if shift == 0:
                out[:, x] = col
            elif shift > 0:
                out[:-shift, x] = col[shift:]
            else:
                out[-shift:, x] = col[:shift]

        result_img = Image.fromarray(out.astype(np.uint8), mode="L").convert("RGB")
        buf = io.BytesIO()
        result_img.save(buf, format="PNG")
        return buf.getvalue()
    except Exception as e:
        print(f"[dewarp_row] failed, using row unchanged: {e}")
        return row_bytes


# A candidate barline column's ink must span at least this fraction of the
# staff's own detected height (see split_row_into_measures) to count as a
# barline candidate at all — a note stem covers only part of the staff.
_BARLINE_WEAK_MIN = 0.70
# Spanning at least this much of the staff height counts as a STRONG
# barline candidate — i.e. close enough to the full staff that it's almost
# certainly a genuine barline, not a stem, beam, or accidental that happens
# to reach unusually high or low.
_BARLINE_STRONG_MIN = 0.90


def split_row_into_measures(row_bytes: bytes) -> dict:
    """
    Detects vertical barlines within an already-dewarped row crop and
    returns per-measure crops in left-to-right order, plus a confidence
    score for the segmentation itself.

    Real notation has plenty of vertical-looking things that are NOT
    ordinary barlines — stems, repeat marks, ending brackets, text. A stem
    spans only part of the staff height; a real barline spans the full
    STAFF height (all 5 lines). That height distinction is the primary
    signal here — measured against the staff's OWN detected span, not the
    crop's total height, since a real row crop carries padding above/below
    the staff (see split_page_into_rows' own padding) that a barline does
    not need to cross. Comparing against total crop height instead would
    make a real barline register as spanning a smaller fraction than it
    should, on every padded real-world crop.

    Finding that staff span can't use a fixed row-ink-fraction bar (e.g.
    "> 0.6 of the row is ink"): measured directly against this project's
    real problem photo, a fixed 0.6 bar finds staff-line rows on only 5 of
    its 12 rows — page curvature and uneven lighting mean a physical staff
    line does not paint one clean, dense pixel-row across the full width.
    Instead this reuses the ADAPTIVE bar _measure_line_thinness already
    established (halfway between the row-ink-fraction profile's median and
    its max, so the bar rides the row's own content density rather than an
    assumed absolute level): measured on the real photo row, that adaptive
    bar finds staff rows at y=[37,38,45,46,53,54,55,56,62,70] — a ~8px
    interline, matching this same photo's independently-measured interline
    elsewhere in this file — where the fixed 0.6 bar finds nothing at all.

    Confidence is NOT assumed. Zero barline candidates (or every candidate
    landing in the outer margins) is treated as AMBIGUOUS, not confident:
    it means either the row genuinely holds one measure, or detection
    failed completely on a multi-measure row, and those two cases are
    indistinguishable from inside this function. Reporting confidence 1.0
    in that case would let a total detection failure masquerade as
    certainty, so both cases report confidence 0.0 instead and leave the
    call site (see align_claude_to_measure_crops) to fall back to
    row-level handling, which is correct either way.

    Once there ARE candidates, confidence is the PRODUCT of two independent
    signals (see inline comments at the computation): the strong/weak
    candidate ratio (how many candidates are close to certainly a full
    barline), and spacing regularity (real barlines in a row of fixed time
    signature are roughly evenly spaced; a coefficient-of-variation measure
    over the segment widths). Multiplying rather than averaging means a
    segmentation with plenty of "strong" columns but wildly irregular
    spacing — e.g. dense chords/beams in a real photo coincidentally
    spanning most of an unusually short staff height, which triggered a
    21-way over-split at strong_ratio=0.65 on a 33px-tall real staff before
    this signal was added — still reports low confidence instead of
    clearing the fallback gate on a wrong segmentation.

    Returns {"measures": [bytes, ...], "boundaries": [x_position, ...],
    "confidence": float in [0,1]}. Never raises — undecodable bytes, or a
    crop where the staff itself can't be found, come back as a single
    unsplit crop (the row itself) with confidence 0.0, matching
    split_page_into_rows' no-op-on-failure convention.
    """
    try:
        from PIL import Image
        import numpy as np
        import io

        img = Image.open(io.BytesIO(row_bytes)).convert("L")
        arr = np.array(img).astype(np.float64)
        h, w = arr.shape

        is_ink, _threshold = _binarize_ink(arr)

        # Find the staff's own vertical span using the same adaptive-bar
        # technique as _measure_line_thinness (see docstring above for why
        # a fixed row-ink-fraction bar doesn't survive a real curved photo).
        row_ink_fraction = is_ink.sum(axis=1) / w
        baseline = float(np.median(row_ink_fraction))
        peak = float(row_ink_fraction.max())
        if peak <= baseline:
            return {"measures": [row_bytes], "boundaries": [], "confidence": 0.0}
        bar = baseline + 0.5 * (peak - baseline)
        staff_rows = np.where(row_ink_fraction > bar)[0]
        if len(staff_rows) < 2:
            return {"measures": [row_bytes], "boundaries": [], "confidence": 0.0}
        staff_top, staff_bottom = int(staff_rows[0]), int(staff_rows[-1])
        staff_height = max(1, staff_bottom - staff_top)

        col_density = is_ink[staff_top:staff_bottom + 1, :].sum(axis=0) / staff_height
        strong = col_density > _BARLINE_STRONG_MIN
        weak = (col_density > _BARLINE_WEAK_MIN) & ~strong

        candidate_cols = np.where(strong | weak)[0]
        if len(candidate_cols) == 0:
            # Zero candidates: ambiguous, not confident — see docstring.
            return {"measures": [row_bytes], "boundaries": [], "confidence": 0.0}

        # Merge adjacent candidate columns into single barline positions —
        # a real barline has some pixel width from photo blur/line weight.
        groups: list[list[int]] = []
        current = [int(candidate_cols[0])]
        for x in candidate_cols[1:]:
            x = int(x)
            if x - current[-1] <= 3:
                current.append(x)
            else:
                groups.append(current)
                current = [x]
        groups.append(current)

        # Drop groups sitting in the outer ~5% margins (the crop's own
        # left/right border, or a clef/key-signature vertical stroke) — a
        # real interior barline should not sit in the outer 5% of the width.
        margin = max(5, int(w * 0.05))
        groups = [g for g in groups if margin < (g[0] + g[-1]) / 2 < w - margin]

        if not groups:
            # Every candidate was an edge artifact — same ambiguity as the
            # zero-candidates case above: we learned nothing about where
            # measures actually divide.
            return {"measures": [row_bytes], "boundaries": [], "confidence": 0.0}

        boundaries = [int((g[0] + g[-1]) / 2) for g in groups]

        # Signal 1: how many candidates are STRONG (near-certainly a full
        # barline) rather than merely weak/ambiguous.
        strong_count = sum(1 for g in groups if any(col_density[x] > _BARLINE_STRONG_MIN for x in g))
        strong_ratio = strong_count / len(groups)

        # Signal 2 (spec-required, was missing): spacing REGULARITY. Real
        # barlines in a row of fixed time signature are roughly evenly
        # spaced; a run of candidate columns triggered by dense notation
        # rather than real barlines is not. Measured as the coefficient of
        # variation (std/mean) of the segment widths BETWEEN candidates —
        # including the row's leading and trailing segments, per the spec's
        # own wording, not just the interior gaps, since a candidate sitting
        # implausibly close to another one (a 5px sliver next to a 241px
        # span) is exactly the irregularity this signal must catch.
        # Squashed via 1/(1+cv) rather than a linear "1 - cv" so one wild
        # outlier segment can't drive the score negative or clip it to 0
        # regardless of how irregular the rest of the row is.
        segment_widths = np.array(
            [boundaries[0]] + [b - a for a, b in zip(boundaries, boundaries[1:])] + [w - boundaries[-1]],
            dtype=np.float64)
        mean_width = float(segment_widths.mean())
        cv = float(segment_widths.std()) / mean_width if mean_width > 0 else float("inf")
        regularity = 1.0 / (1.0 + cv)

        # Combined by MULTIPLICATION, not averaging: the spec lists these as
        # two independent things confidence is "computed from," and a
        # segmentation is only trustworthy if BOTH hold — a high strong-
        # candidate ratio with wildly irregular spacing (or vice versa)
        # must not average out to a middling score that still clears a
        # fixed gate. Measured: the clean synthetic 4-measure row scores
        # strong_ratio=1.0, regularity=0.98 -> confidence 0.98 (clears the
        # 0.6 gate, as it should for genuinely regular measures). The real
        # problem photo's 21-boundary, 5px-241px-wide over-segmentation
        # scores strong_ratio=0.65, regularity=0.51 -> confidence 0.33
        # (correctly below the gate) — averaging these two would have
        # landed at 0.58, just barely under 0.6 by luck rather than by
        # design, which is why multiplication and not an average was
        # chosen here.
        confidence = strong_ratio * regularity

        crops = []
        prev_x = 0
        rgb_img = Image.open(io.BytesIO(row_bytes)).convert("RGB")
        for bx in boundaries:
            crop = rgb_img.crop((prev_x, 0, bx, h))
            buf = io.BytesIO()
            crop.save(buf, format="PNG")
            crops.append(buf.getvalue())
            prev_x = bx
        crop = rgb_img.crop((prev_x, 0, w, h))
        buf = io.BytesIO()
        crop.save(buf, format="PNG")
        crops.append(buf.getvalue())

        return {"measures": crops, "boundaries": boundaries, "confidence": confidence}
    except Exception as e:
        print(f"[split_row_into_measures] failed, returning row unsplit: {e}")
        return {"measures": [row_bytes], "boundaries": [], "confidence": 0.0}


def _detect_page_bounds(arr) -> tuple[int, int, int, int] | None:
    """
    Finds the page's own bounding box within a photographed frame that
    likely includes background beyond the page's edges (desk, wall, the
    hand holding the page) — confirmed on two real uploads the night this
    was written, where the page filled well under 90% of the frame. Every
    pixel spent on that background is resolution split_page_into_rows and
    compute_row_readability never get to spend on actual notation:
    measured on a 2160x2880 iPhone 16 Pro photo of a page that LOOKED
    high-resolution, the effective on-page DPI worked out to only ~230 —
    plausible interline of 13-14px, not a measurement bug (the math
    checks out against standard engraved staff spacing). Cropping to the
    page FIRST recovers that wasted resolution for free: no threshold
    gets loosened, no measurement gets trusted less, and it costs nothing
    when a photo is already tightly framed (returns None, a no-op).

    Same technique as split_page_into_rows' own row-band detection
    (local-contrast Otsu, not raw brightness — a photographed background
    is rarely uniformly white under real lighting), applied on BOTH axes
    instead of one: a column or row crossing the page mixes ink and paper
    background within itself (high std); one entirely outside the page
    is close to uniform desk/wall (low std).

    Returns (x0, y0, x1, y1) with a small margin, or None when nothing is
    confidently croppable — the content already covers nearly the whole
    frame, or so little of the frame reads as content that trusting the
    box would risk cropping into the page itself. Both are "don't guess,"
    the same convention as every other no-op path in this file.
    """
    import numpy as np

    h, w = arr.shape
    if h < 20 or w < 20:
        return None

    col_std = arr.std(axis=0)
    row_std = arr.std(axis=1)
    col_is_content = col_std > _otsu_threshold(col_std)
    row_is_content = row_std > _otsu_threshold(row_std)

    content_cols = np.where(col_is_content)[0]
    content_rows = np.where(row_is_content)[0]
    if len(content_cols) == 0 or len(content_rows) == 0:
        return None

    x0, x1 = int(content_cols[0]), int(content_cols[-1]) + 1
    y0, y1 = int(content_rows[0]), int(content_rows[-1]) + 1

    # Small margin so content flush against the detected edge isn't
    # clipped — mirrors split_page_into_rows' own per-band padding.
    pad_x = max(4, int((x1 - x0) * 0.01))
    pad_y = max(4, int((y1 - y0) * 0.01))
    x0, x1 = max(0, x0 - pad_x), min(w, x1 + pad_x)
    y0, y1 = max(0, y0 - pad_y), min(h, y1 + pad_y)

    area_frac = ((x1 - x0) * (y1 - y0)) / (h * w)
    if area_frac > 0.92:
        return None  # already fills the frame — cropping would do nothing useful
    if area_frac < 0.15:
        return None  # implausibly small — don't trust a crop this aggressive

    return (x0, y0, x1, y1)


def split_page_into_rows(page_bytes: bytes) -> list[bytes]:
    """
    Split a photographed/scanned sheet-music PAGE into per-system (per-row)
    image crops, encoded as PNG bytes, in top-to-bottom order.

    Exists because sending a whole dense, multi-system page as one image to
    Claude produced an unreliable transcription — measures repeating in
    exact mirror-image patterns across independent reads (m.12 and m.15 of
    one real page came back as exact reverses of each other; m.13 and m.16
    came back byte-for-byte identical), and the SAME measure numbered
    differently between separate calls on the identical photo. Confirmed
    live 2026-09-10 across three independent vision reads of one page.
    Splitting into row crops gives each system — and therefore each
    measure — much more of the model's effective visual attention than one
    call covering ~9 systems of dense sixteenth-note passages at once.

    Detection sums dark-pixel count across the FULL WIDTH of each pixel
    row, not a narrow x-slice — a narrow slice is exactly what produced a
    real measurement error earlier the same night (photographed pages are
    rarely perfectly axis-aligned; a full-width profile is naturally
    robust to a few degrees of rotation, since it doesn't depend on one
    x-position agreeing with another). Rows above a density threshold are
    "ink" (staff lines, noteheads, text); contiguous ink bands separated by
    a tall-enough gap are treated as separate systems. Implausibly short
    bands (a title line, a lone dynamic marking) merge into their nearest
    neighbour rather than becoming a near-empty crop of their own.

    Returns [page_bytes] — i.e. a no-op — whenever fewer than two systems
    are confidently found, or the image can't be decoded at all. This
    keeps the whole feature strictly additive: every caller's existing
    behaviour when this returns a single-element list is unchanged from
    before this function existed.
    """
    try:
        from PIL import Image
        import numpy as np
        import io

        img = Image.open(io.BytesIO(page_bytes)).convert("L")
        arr = np.array(img).astype(np.float64)
        h, w = arr.shape

        # Crop to the page's own bounding box FIRST, before any row-band
        # detection below — background outside the page (desk, wall) is
        # resolution wasted on nothing, and every measurement downstream
        # (this function's own bands, dewarp_row, compute_row_readability)
        # is more accurate against a tightly-framed page. See
        # _detect_page_bounds for why this is a real resolution recovery,
        # not a loosened quality bar. Re-decodes from page_bytes rather
        # than cropping the already-grayscale `img` in place, so the rows
        # built below still come from the original (RGB-capable) bytes.
        bounds = _detect_page_bounds(arr)
        if bounds is not None:
            x0, y0, x1, y1 = bounds
            cropped = Image.open(io.BytesIO(page_bytes)).convert("RGB").crop((x0, y0, x1, y1))
            buf = io.BytesIO()
            cropped.save(buf, format="PNG")
            page_bytes = buf.getvalue()
            img = cropped.convert("L")
            arr = np.array(img).astype(np.float64)
            h, w = arr.shape

        # Row-wise LOCAL CONTRAST (standard deviation), not absolute darkness.
        # A photographed page's "blank" background is rarely uniform white —
        # uneven lighting, shadow, and paper tone put real background pixels
        # well below a naive fixed brightness cutoff, which made an earlier
        # version of this function classify almost the entire page as "ink"
        # (confirmed on a real photo: median row darkness-count was ~99% of
        # the row width even in visibly blank gaps). Content rows mix black
        # ink and light background within the SAME row, so their std is
        # high; blank gap rows are close to uniform, so their std is low —
        # robust to the overall lighting/exposure of a given photo.
        row_std = arr.std(axis=1)
        threshold = _otsu_threshold(row_std)
        row_is_ink = row_std > threshold

        min_gap = max(4, h // 200)
        bands: list[tuple[int, int]] = []
        band_start = None
        gap_run = 0
        for y in range(h):
            if row_is_ink[y]:
                if band_start is None:
                    band_start = y
                gap_run = 0
            else:
                if band_start is not None:
                    gap_run += 1
                    if gap_run >= min_gap:
                        bands.append((band_start, y - gap_run + 1))
                        band_start = None
                        gap_run = 0
        if band_start is not None:
            bands.append((band_start, h))

        if bands:
            median_height = sorted(b[1] - b[0] for b in bands)[len(bands) // 2]
            merged: list[tuple[int, int]] = []
            for start, end in bands:
                if merged and (end - start) < median_height * 0.4:
                    prev_start, _ = merged[-1]
                    merged[-1] = (prev_start, end)
                else:
                    merged.append((start, end))
            bands = merged

        if len(bands) < 2:
            return [page_bytes]

        pad = max(6, int((h / len(bands)) * 0.15))
        crops = []
        for start, end in bands:
            y0 = max(0, start - pad)
            y1 = min(h, end + pad)
            crop = Image.open(io.BytesIO(page_bytes)).convert("RGB").crop((0, y0, w, y1))
            buf = io.BytesIO()
            crop.save(buf, format="PNG")
            crops.append(buf.getvalue())
        return crops
    except Exception as e:
        print(f"[split_page_into_rows] failed, sending whole page unsplit: {e}")
        return [page_bytes]


def _crop_row_background_columns(row_bytes: bytes) -> bytes:
    """
    Trims leftover LEFT/RIGHT background columns from a single row crop —
    a second, row-scoped pass at the same problem _detect_page_bounds
    solves at the whole-page level, needed because that page-level pass
    can miss a real background wedge entirely on a rotated photo.

    A photographed page that is even slightly rotated (a couple of
    degrees is enough, and easy to produce hand-holding a page) has a
    page edge whose x-position drifts as y increases. Over a WHOLE
    page's height, that drift can be 100+ px — enough that a column
    anywhere near the edge is genuinely "page" at some rows and
    genuinely "background" at others, which makes its per-column std
    over the FULL page height read as high-contrast "content" at every
    row it touches. _detect_page_bounds's column-std test (correctly)
    can't crop that column away, because by its own metric it isn't
    background — confirmed on the real problem photo, where a visible
    ~110px dark background wedge on the right survived that pass
    completely untouched (x0=0, x1=2160, the full original width).

    The SAME drift, measured across one row's much smaller height
    range (~100-250px vs. the full page), is only a few pixels — small
    enough that within a single row, the background columns are
    genuinely uniform low-std background from top to bottom. Re-running
    the column-std test at row scope, after split_page_into_rows has
    already narrowed the height range, recovers exactly the crop the
    page-level pass structurally cannot.

    This matters even though the interline/staff-line periodicity
    detector (_estimate_interline_px) is NOT directly corrupted by a
    uniform background strip — the detector mean-subtracts its ink
    profile, which cancels out a spatially-constant contribution
    (confirmed by direct measurement: cropping alone, without also
    dewarping, changed nothing for compute_row_readability). What the
    leftover background strip DOES corrupt is dewarp_row's own per-strip
    staff-line search: a strip sitting entirely inside a uniformly dark
    background reads as "ink" (>70% width covered) at literally every
    row within it, so dewarp_row's picked "topmost staff line" for that
    strip is really just the strip's own top edge — a garbage point
    that skews or defeats the quadratic curve fit dewarp_row needs to
    actually straighten the row. Cropping the background out here, before
    dewarp_row ever sees the row, is what lets dewarp_row (and therefore
    the interline detector downstream of it) do its job — confirmed on
    the real problem photo: 5 of its 8 previously-undetectable rows
    gained a valid interline reading once this crop ran first.

    Only crops horizontally — a row crop's vertical extent is already
    the output of split_page_into_rows' own band detection, and
    revisiting it here risks clipping real content the row detector
    already placed correctly. No-ops (returns input unchanged) if the
    image can't be decoded, no content signal is found, the crop would
    remove less than 1% of the width (not worth a re-encode), or the
    remaining width would fall under half the original (too aggressive
    to trust — same "don't guess" convention as every other no-op path
    in this file).
    """
    try:
        from PIL import Image
        import numpy as np
        import io

        img = Image.open(io.BytesIO(row_bytes)).convert("L")
        arr = np.array(img).astype(np.float64)
        h, w = arr.shape
        if h < 10 or w < 20:
            return row_bytes

        col_std = arr.std(axis=0)
        threshold = _otsu_threshold(col_std)
        content_cols = np.where(col_std > threshold)[0]
        if len(content_cols) == 0:
            return row_bytes

        x0, x1 = int(content_cols[0]), int(content_cols[-1]) + 1
        pad = max(4, int((x1 - x0) * 0.01))
        x0, x1 = max(0, x0 - pad), min(w, x1 + pad)

        if (x1 - x0) >= w * 0.99 or (x1 - x0) < w * 0.5:
            return row_bytes  # negligible crop, or too aggressive to trust

        cropped = Image.open(io.BytesIO(row_bytes)).convert("RGB").crop((x0, 0, x1, h))
        buf = io.BytesIO()
        cropped.save(buf, format="PNG")
        return buf.getvalue()
    except Exception as e:
        print(f"[_crop_row_background_columns] failed, using row unchanged: {e}")
        return row_bytes


def _compute_dynamic_wedges(measures: list[dict]) -> list[dict]:
    """
    Fold a run of consecutive measures that each carry the same single
    "cresc"/"dim" marker into one span, the vision-reader equivalent of a
    MusicXML DynamicWedge spanner. Factored out so it can run once against
    a single read's measures, or again against a reconciled/merged measures
    list (see read_score_notes_claude) without duplicating the logic.
    """
    wedges: list[dict] = []
    _run_kind = _run_start = _run_end = None
    for m in measures:
        _kinds = {str(n.get("dynamic")).lower() for n in m.get("notes", [])
                  if str(n.get("dynamic") or "").lower() in ("cresc", "dim")}
        _kind = next(iter(_kinds)) if len(_kinds) == 1 else None
        if _kind and _kind == _run_kind:
            _run_end = m["number"]
        else:
            if _run_kind:
                wedges.append({"kind": _run_kind, "start_measure": _run_start,
                                "end_measure": _run_end})
            _run_kind = _kind
            _run_start = _run_end = m["number"] if _kind else None
    if _run_kind:
        wedges.append({"kind": _run_kind, "start_measure": _run_start,
                        "end_measure": _run_end})
    return wedges


def _prepare_score_rows(pages: list[tuple[bytes, str]]) -> list[dict]:
    """
    Runs the full per-row preparation pipeline ONCE per page: split into
    systems, dewarp each system locally, measure its readability, and
    segment it into measure crops. Shared by both Claude's reading path
    and the deterministic validation/resolution path below so page
    download + split + dewarp work isn't duplicated between them.

    Returns a list of dicts, one per PAGE, each:
    {"page_mime": str, "page_bytes": bytes, "rows": [{"row_bytes": bytes
    (dewarped), "readability": dict, "segmentation": dict}, ...]}
    PDF pages pass through with an empty "rows" list — dewarping/
    segmentation only apply to raster images, matching
    split_page_into_rows' own existing image-only scope.
    """
    CLAUDE_IMAGE_TYPES = {"image/jpeg", "image/png", "image/webp", "image/gif"}
    prepared = []
    for pg_bytes, pg_mime in pages:
        if pg_mime not in CLAUDE_IMAGE_TYPES:
            prepared.append({"page_mime": pg_mime, "page_bytes": pg_bytes, "rows": []})
            continue
        row_crops = split_page_into_rows(pg_bytes)
        rows = []
        for row_idx, row_bytes in enumerate(row_crops):
            # Trim any leftover left/right background BEFORE dewarping —
            # see _crop_row_background_columns for why this has to run at
            # row scope (split_page_into_rows already narrowed the height
            # range enough that a rotated page's edge drift is small
            # again) and why it matters even though the interline
            # detector itself isn't directly corrupted by it: a
            # background strip left in the row instead corrupts
            # dewarp_row's own per-strip staff-line search, which is what
            # actually blocked interline detection on this project's real
            # problem photo.
            row_bytes = _crop_row_background_columns(row_bytes)
            dewarped = dewarp_row(row_bytes)
            readability = compute_row_readability(dewarped)
            if readability["quality"] != "good":
                # Generation still proceeds on a marginal/poor row (per the
                # spec: flagged, not blocked) — but this print is the only
                # record that a low-quality row was in play, for anyone
                # debugging a bad transcription after the fact. The
                # user-facing warning is a SEPARATE, earlier check (Task 13's
                # upload-time quality gate) — this log is for diagnostics,
                # not the user.
                print(f"[_prepare_score_rows] row {row_idx} quality={readability['quality']} "
                      f"interline_px={readability['interline_px']}: {readability['reasons']}")
            segmentation = split_row_into_measures(dewarped)
            rows.append({"row_bytes": dewarped, "readability": readability,
                         "segmentation": segmentation})
        prepared.append({"page_mime": pg_mime, "page_bytes": pg_bytes, "rows": rows})
    return prepared


def _call_claude_score_batch(vision_parts: list, prompt: str, anthropic_api_key: str,
                              start_measure: int, time_sig: str,
                              budget: "PaidCallBudget | None" = None) -> dict:
    """
    Sends one already-built vision_parts + prompt to Claude and parses the
    response — the single-request body extracted verbatim out of
    _read_score_notes_claude_once so it can be called once per batch when a
    read's images exceed the 20-image-per-request cap (see
    _read_score_notes_claude_once). `start_measure` is the batch's own
    starting measure number and `time_sig` is the original time-signature
    hint (both were closure variables of the original single function, now
    passed in explicitly since the moved body references them: start_measure
    in the anti-renumbering repair pass and the "numbering looks unread"
    warning, time_sig in a diagnostic log line) — the caller passes the
    running next_start_measure for every batch after the first, not the
    read's original start_measure, so the repair pass anchors each batch
    correctly. Returns the exact same dict shape _read_score_notes_claude_once
    used to return directly: on success, {"key_signature", "time_signature",
    "tempo_marking", "tempo_bpm", "wedges", "measures", "source":
    "claude_vision"}; on a partial-JSON parse failure, {"key_signature",
    "time_signature", "tempo_marking", "measures": [], "source":
    "claude_vision_partial"} or the fully-empty/error shape; on an
    exception, {"key_signature": None, ..., "measures": [], "error": ...}.
    """
    import anthropic as ac
    try:
        client = ac.Anthropic(api_key=anthropic_api_key)
    except Exception as e:
        print(f"[read_score_notes_claude] error: {e}")
        return {"key_signature": None, "time_signature": None, "tempo_marking": None,
                "measures": [], "error": f"{type(e).__name__}: {e}"}
    _messages = [{"role": "user", "content": [*vision_parts, {"type": "text", "text": prompt}]}]
    # Right-size the output reservation to this batch's actual content
    # instead of a flat 64000 ceiling every time, regardless of whether
    # the batch is a single row or a full 19-image page. A flat worst-case
    # ceiling means even a short, simple piece reserves (and gets refused
    # for) the same $0.996 as a dense 19-image batch. 4000 tokens/unit is
    # a deliberately generous per-row/per-pdf-page allowance: the old
    # max_tokens=8192 is independently known to have been too LOW for "a
    # couple of pages" (see the streaming comment below) -- i.e. under
    # roughly 4096/page for that real failure -- so this stays comfortably
    # above that known-insufficient point while still shrinking well below
    # 64000 for the common case of a short piece. 2000 is the same floor
    # resolution calls already use successfully for one measure; 64000 is
    # the existing, already-proven-safe ceiling for a genuinely large
    # batch -- this only ever asks for LESS than before, never more, so it
    # cannot introduce new truncation risk.
    _num_units = sum(1 for p in vision_parts if p.get("type") in ("image", "document"))
    _max_output_tokens = min(64000, max(2000, 4000 * max(1, _num_units)))
    _reserved_usd, _budget_ok = reserve_claude_call_budget(
        client, "claude-sonnet-5", _messages, max_output_tokens=_max_output_tokens, budget=budget)
    if not _budget_ok:
        return {"key_signature": None, "time_signature": None, "tempo_marking": None,
                "measures": [], "error": "paid-call budget exhausted or uncountable before this score read"}
    try:
        # MUST stream. A full score is one JSON object per NOTE, so a couple of
        # pages easily exceeded the old max_tokens=8192 and got cut off
        # mid-object, which failed the whole parse and silently dropped every
        # measure (score_parse: 0) — disabling DTW alignment, objective timing
        # and wrong-note checks. But simply raising max_tokens is not enough:
        # above roughly 20k the SDK refuses a non-streaming request outright
        # ("Streaming is required for operations that may take longer than 10
        # minutes"), which turned the truncation into a hard error. Streaming is
        # the supported way to ask for a long generation.
        with client.messages.stream(
            model="claude-sonnet-5",
            max_tokens=_max_output_tokens,
            # Reading a score is a deterministic extraction task, not a creative
            # one. At the API default (1.0) on the legacy model, the SAME photo
            # produced materially different parses run to run — 54 vs 64 vs 68
            # measures, and a time signature of 2/4 on one run and 3/4 on the
            # next for a page that plainly reads 3/4. claude-sonnet-5 rejects a
            # non-default temperature/top_p/top_k outright (400), so this
            # parameter is gone — determinism is now steered entirely by the
            # prompt's explicit instructions (see MEASURE NUMBERING below),
            # not an API knob. temperature=0 is still disallowed here, just no
            # longer expressible.
            messages=_messages,
        ) as stream:
            msg = stream.get_final_message()
        usage = getattr(msg, "usage", None)
        if usage is not None:
            print(f"[cost] _call_claude_score_batch model={msg.model} "
                  f"(per batch, sum for per-analysis total) "
                  f"input_tokens={usage.input_tokens} output_tokens={usage.output_tokens}")
            if budget is not None:
                budget.settle(_reserved_usd, actual_claude_call_cost_usd(
                    usage.input_tokens, usage.output_tokens))
        elif budget is not None:
            budget.settle(_reserved_usd, 0.0)  # no usage returned -- give the reservation back
        # Sonnet 5 runs adaptive thinking by default even when `thinking` is
        # omitted, so a `thinking` block can precede the `text` block in
        # msg.content — content[0] is not reliably the text. Filter by type
        # instead of indexing.
        raw    = "".join(block.text for block in msg.content if block.type == "text")
        if getattr(msg, "stop_reason", None) == "max_tokens":
            print(f"[read_score_notes_claude] hit max_tokens ({len(raw):,} chars) — "
                  f"salvaging the complete measures")
        parsed = extract_json_object(raw)
        if not parsed:
            # Log the TAIL too: for a truncation the head always looks fine, so
            # head-only logging hid the real cause.
            print(f"[read_score_notes_claude] no JSON | stop_reason="
                  f"{getattr(msg, 'stop_reason', None)} len={len(raw):,} "
                  f"| head: {raw[:200]} | tail: {raw[-200:]}")
            # Regex fallback: extract at least time/key signature even from truncated JSON
            import re as _re
            ts_m = _re.search(r'"time_signature"\s*:\s*"([^"]+)"', raw)
            ks_m = _re.search(r'"key_signature"\s*:\s*"([^"]+)"', raw)
            if ts_m or ks_m:
                print(f"[read_score_notes_claude] partial extract: ts={ts_m and ts_m.group(1)} ks={ks_m and ks_m.group(1)}")
                return {
                    "key_signature":  ks_m.group(1) if ks_m else None,
                    "time_signature": ts_m.group(1) if ts_m else None,
                    "tempo_marking":  None,
                    "measures":       [],
                    "source":         "claude_vision_partial",
                }
            return {"key_signature": None, "time_signature": None, "tempo_marking": None,
                    "measures": [], "error": "unparseable JSON from score read"}
        def _norm_note(n: dict) -> dict:
            # Accept both old long names (pitch/beat/duration_beats/articulation/dynamic)
            # and new compact names (p/b/d/a/dyn/r) — normalize to long form.
            # "is_rest" carries the "r" marker so a rest reads the same shape as
            # parse_musicxml's rest entries — pitch=None, is_rest=True.
            return {
                "pitch":          n.get("pitch") or n.get("p"),
                "is_rest":        bool(n.get("is_rest") or n.get("r") or False),
                "beat":           n.get("beat")  if n.get("beat")  is not None else n.get("b"),
                "duration_beats": n.get("duration_beats") if n.get("duration_beats") is not None else n.get("d"),
                "articulation":   n.get("articulation") or n.get("a"),
                "dynamic":        n.get("dynamic") or n.get("dyn"),
            }
        def _raw_row(m: dict):
            """The model's reported strip index, or None if it didn't give a
            usable one. Deliberately NOT defaulted to 1 here — on a
            multi-system page "the model didn't say" and "the model said
            row 1" mean very different things, and only the orchestration
            (which knows how many rows the page actually has) can decide
            safely. Collapsing them here would destroy that distinction
            before it reaches the code that needs it."""
            try:
                return int(m.get("row"))
            except (TypeError, ValueError):
                return None

        measures = [
            {**m, "page": int(m.get("pg") or m.get("page") or 1),
             "row": _raw_row(m), "notes": [
                _norm_note(n) for n in m.get("notes", [])
            ]}
            for m in (parsed.get("measures") or [])
            if isinstance(m.get("notes"), list)
        ]
        # DO NOT renumber to start at start_measure. This used to force
        # m["number"] = start_measure + i for every measure, which threw away the
        # printed numbers the prompt works hard to read and replaced them with a
        # consecutive run. Two things break as a result:
        #   * start_measure is where the STUDENT began playing, which is not where
        #     the PHOTO begins — a photo of the whole part renumbered so its first
        #     bar became m.20 shifted every label by the difference.
        #   * consecutive numbering cannot represent multirests. This part opens
        #     with an 11-bar rest and has 2/2/4-bar rests later; those consume
        #     measure numbers, so real numbering has gaps and the offset grows
        #     through the piece.
        # Symptom was a flag labelled m.30 whose Loop clip played printed m.20.
        # Keep whatever the page says; only repair entries that are unusable.
        _prev = None
        for i, m in enumerate(measures):
            try:
                n = int(m.get("number"))
            except (TypeError, ValueError):
                n = None
            # Numbers must be strictly increasing; anything else is a misread.
            if n is None or (_prev is not None and n <= _prev):
                n = (_prev + 1) if _prev is not None else start_measure
            m["number"] = n
            _prev = n
        wedges = _compute_dynamic_wedges(measures)
        total_notes = sum(len(m["notes"]) for m in measures)
        if measures:
            _nums = [m["number"] for m in measures]
            _gaps = sum(1 for a, b in zip(_nums, _nums[1:]) if b != a + 1)
            print(f"[read_score_notes_claude] {len(measures)} measures "
                  f"m.{_nums[0]}-{_nums[-1]}, {total_notes} notes, {_gaps} numbering gap(s) "
                  f"(gaps are expected wherever the part has multirests)")
            print(f"[read_score_notes_claude] time_signature="
                  f"{parsed.get('time_signature')!r} (hint was {time_sig!r})")
            if _gaps == 0 and _nums[0] == start_measure and len(_nums) > 8:
                print("[read_score_notes_claude] WARNING: numbering is perfectly "
                      "consecutive from start_measure — printed numbers may have been "
                      "ignored; measure labels could be offset from the page")
        else:
            print(f"[read_score_notes_claude] {len(measures)} measures, {total_notes} notes")
        return {
            "key_signature":  parsed.get("key_signature"),
            "time_signature": parsed.get("time_signature"),
            "tempo_marking":  parsed.get("tempo_marking"),
            "tempo_bpm":      parse_marked_bpm(parsed.get("tempo_marking")),
            "wedges":         wedges,
            "measures":       measures,
            # Was missing entirely on the success path — without it, run_full_analysis's
            # DTW-eligibility check ("claude_vision" in score_source) could never be true
            # for a successful photo-score parse, silently forcing every take with a
            # photo score (rather than MusicXML) onto the far less accurate beat-grid
            # alignment method regardless of how many notes were actually read.
            "source":         "claude_vision",
        }
    except Exception as e:
        # Surface the reason on the dict so it reaches pipeline_debug. A failed
        # score read silently disables DTW, objective timing and wrong-note
        # checks, so "score_parse: 0 measures" with no reason is not diagnosable
        # from the take row alone — it cost a full round trip to Modal logs.
        print(f"[read_score_notes_claude] error: {e}")
        if budget is not None and _reserved_usd:
            budget.settle(_reserved_usd, 0.0)  # request never billed -- give it back
        return {"key_signature": None, "time_signature": None, "tempo_marking": None,
                "measures": [], "error": f"{type(e).__name__}: {e}"}


def _read_score_notes_claude_once(
    pages: list[tuple[bytes, str]],
    prepared_pages: list[dict],
    start_measure: int, instrument: str, time_sig: str,
    anthropic_api_key: str,
    budget: "PaidCallBudget | None" = None,
) -> dict:
    import base64
    CLAUDE_IMAGE_TYPES = {"image/jpeg", "image/png", "image/webp", "image/gif"}
    # Anthropic enforces a much stricter per-image pixel cap once a request
    # carries more than 20 images — this is the exact mechanism behind a
    # real "many-image requests...2000 pixels" 400 error hit in production.
    # Anthropic's docs only state "more than 20 triggers the stricter cap";
    # the exact inclusive/exclusive boundary was never confirmed live, so
    # this is set to 19, not 20 — cheap insurance so a full batch never
    # sits exactly on the unconfirmed boundary. Splitting into multiple
    # requests of at most this many image blocks each keeps every image at
    # the full resolution _resize_for_claude already computed for it.
    MAX_IMAGES_PER_REQUEST = 19

    # One media block per uploaded file, in page order. A single multi-page PDF
    # still arrives as ONE document block and Claude reads all of its pages — that
    # path already worked and is unchanged. What was broken is several separate
    # files (the usual case: phone photos of each page), where only the first was
    # ever sent.
    #
    # Each IMAGE page is further split into per-system row crops (see
    # split_page_into_rows) before being sent — a dense, photographed page
    # sent whole was producing an unreliable read (see that function's
    # docstring).
    #
    # Each unit below becomes exactly one image-slot (a PDF document block or
    # one row image) — the flat list is built first, unchanged from before,
    # and batched into ≤20-image requests afterward as a separate pass.
    # Every unit (pdf or row) carries its own pg_num so a per-BATCH strip
    # note can be built below — the note must describe only the images
    # actually attached to that request, not the whole read's page layout
    # (a batch boundary can split a single page's strips across requests).
    units: list[dict] = []
    for pg_num, prepared_page in enumerate(prepared_pages, start=1):
        pg_mime = prepared_page["page_mime"]
        pg_bytes = prepared_page["page_bytes"]
        if pg_mime == "application/pdf":
            units.append({"kind": "pdf", "pg_num": pg_num, "pg_bytes": pg_bytes})
        elif pg_mime in CLAUDE_IMAGE_TYPES:
            # Row bytes are ALWAYS PNG here, regardless of pg_mime (the
            # ORIGINAL uploaded page's format) — split_page_into_rows,
            # dewarp_row, and split_row_into_measures all unconditionally
            # re-encode to PNG (see their `.save(buf, format="PNG")` calls).
            # Declaring pg_mime as the media_type for a row image was a
            # real, live bug: a JPEG-sourced photo's row crops were PNG
            # bytes labeled "image/jpeg", rejected outright once Claude
            # started strictly validating declared-vs-actual format
            # ("...specified using the image/jpeg media type, but the
            # image appears to be a image/png image"). resolve_measure_
            # disagreement already knew this and hardcodes "image/png"
            # (see its own comment) — this was the one place that didn't.
            for row_idx, row in enumerate(prepared_page["rows"], start=1):
                resized_bytes = _resize_for_claude(row["row_bytes"], "image/png")
                units.append({"kind": "row", "pg_num": pg_num, "row_idx": row_idx,
                              "mime": "image/png", "row_bytes": resized_bytes})
        else:
            print(f"[read_score_notes_claude] skipping unsupported mime: {pg_mime}")
    if not units:
        return {"key_signature": None, "time_signature": None,
                "tempo_marking": None, "measures": []}

    def _build_strip_note(batch_units: list[dict]) -> str:
        # Same message the original single-request function built from the
        # GLOBAL page_strip_counts, but scoped to only the units actually
        # attached to THIS batch — grouping consecutive units in the batch
        # by pg_num reproduces the identical text for the common single-
        # batch case (the whole read's units == the one batch's units) and
        # correctly describes a partial page's strips when a batch boundary
        # falls mid-page.
        groups: list[list] = []
        for u in batch_units:
            if groups and groups[-1][0] == u["pg_num"]:
                groups[-1][1] += 1
            else:
                groups.append([u["pg_num"], 1])
        if not any(count > 1 for _, count in groups):
            return ""
        ranges = []
        idx = 1
        for pg_num, count in groups:
            if count == 1:
                ranges.append(f"image {idx} is page {pg_num}")
            else:
                ranges.append(f"images {idx}-{idx + count - 1} are all horizontal strips of page {pg_num}, top to bottom")
            idx += count
        return (
            "\n\nSOME PAGES ARE SPLIT INTO STRIPS: to make dense systems easier to "
            "read accurately, one or more pages above have been cut into horizontal "
            "strips instead of sent as one image. " + "; ".join(ranges) + ". Strips "
            "of the SAME page are NOT separate pages — give every measure from those "
            "strips the SAME \"pg\" number, and continue measure numbering across "
            "strips exactly as you would within an unsplit page. Only advance \"pg\" "
            "and reset your reading context at an ACTUAL boundary between two "
            "different pages."
        )

    # Split `units` into batches of at most MAX_IMAGES_PER_REQUEST image-slots
    # each — every unit (pdf or row) occupies exactly one image-slot.
    batches: list[list[dict]] = []
    current: list[dict] = []
    for unit in units:
        if len(current) >= MAX_IMAGES_PER_REQUEST:
            batches.append(current)
            current = []
        current.append(unit)
    if current:
        batches.append(current)

    batch_results: list[dict] = []
    next_start_measure = start_measure
    for batch_idx, batch in enumerate(batches):
        vision_parts: list = []
        for unit in batch:
            if unit["kind"] == "pdf":
                b64 = base64.b64encode(unit["pg_bytes"]).decode()
                vision_parts.append({"type": "document", "source": {
                    "type": "base64", "media_type": "application/pdf", "data": b64}})
            else:
                vision_parts.append({"type": "text",
                                     "text": f"PAGE {unit['pg_num']} — ROW {unit['row_idx']}"})
                b64 = base64.b64encode(unit["row_bytes"]).decode()
                vision_parts.append({"type": "image", "source": {
                    "type": "base64", "media_type": unit["mime"], "data": b64}})

        # A batch after the first is a CONTINUATION of the same read, not a
        # fresh one — same "don't restart numbering" contract the existing
        # strip_note already gives Claude across pages within one request,
        # reused here across a REQUEST boundary. next_start_measure carries
        # forward the highest measure number actually returned so far.
        batch_note = _build_strip_note(batch)
        if batch_idx > 0:
            batch_note += (
                f"\n\nCONTINUATION: this is a continuation of the same page(s) you "
                f"were already reading. Measure numbering continues from where the "
                f"previous batch of images left off — the first measure you see "
                f"here is NOT measure 1 and is NOT necessarily {start_measure}; "
                f"continue counting forward from measure {next_start_measure}."
            )

        prompt = f"""You are an expert music engraver reading sheet music for a {instrument} student.

MEASURE NUMBERING — THE MOST IMPORTANT PART OF THIS TASK. Get this wrong and every piece of feedback points at the wrong bar.

1. The printed numbers on the page are the ONLY source of truth. These are the small boxed numbers above the staff (e.g. 12, 20, 38, 50, 58). Assign them exactly as printed.
2. MULTIRESTS CONSUME MEASURE NUMBERS. A bar drawn as a thick horizontal block with a number over it (e.g. "11", "4", "2") is that many WHOLE MEASURES of rest, not one measure. If a multirest of 11 sits before the bar printed "12", then those 11 rest measures are measures 1-11. After a multirest of N, the next measure number is (current + N). Skipping a multirest without advancing the count is the single most common way to get this wrong.
3. Number every measure continuously across the whole line, including measures that contain only rests. You will NOT output the rest measures (see below) — but they must still consume their numbers, so the measures you DO output carry their true printed numbers.
4. Therefore the "number" values you output will normally have GAPS in them (e.g. ... 37, then 40 ...). That is correct and expected. A perfectly consecutive 1,2,3,4... run is almost always a sign you renumbered — do not do that.
5. Do NOT start counting from the student's starting measure, and do not renumber to make the first measure you see come out as any particular value. Only if the page shows no printed numbers anywhere should you count barlines, and in that case the FIRST measure in the image is measure 1.

MULTIPLE PAGES: You may be given several images. They are consecutive pages of ONE part, in order. Measure numbering runs continuously ACROSS them — the first measure of page 2 is NOT measure 1, it continues from where page 1 ended. Do not restart numbering on a new page. For every measure, also return "pg": the 1-based number of the page you read it from (the first image is page 1). Also return "row" for every measure: the 1-based index of the STRIP (within its page) that you read that measure from, counting strips top to bottom. If a page was not split into strips, every measure on it has "row": 1.
{batch_note}
Time signature hint: {time_sig}. Use what you see in the image if different.

DURATION UNITS FOR COMPOUND TIME (6/8, 9/8, 12/8, and similar): one beat is a DOTTED QUARTER NOTE, not a plain quarter note. A 12/8 measure has 4 beats (not 6), a 9/8 measure has 3 beats (not 4.5), a 6/8 measure has 2 beats (not 3). Example: a 12/8 measure of four dotted-quarter notes in a row has notes starting at beat 1.0, 2.0, 3.0, 4.0, each with duration 1.0 — NOT beat 1.0, 2.5, 4.0, 5.5 with duration 1.5. For simple time signatures (4/4, 3/4, 2/4, etc.) one beat is a plain quarter note as usual — this only changes for compound meters.

Return every measure that CONTAINS AT LEAST ONE SOUNDED NOTE, in order. Omit measures that are entirely rest (including multirests) — but per the numbering rules above, they still consume their measure numbers. For each sounded note:
- "p": pitch in scientific notation ("D3", "F#4") — null only if notehead present but pitch unreadable
- "b": beat position in measure (1.0 = downbeat)
- "d": duration in beats (see DURATION UNITS above for compound time)
- "a": articulation — "staccato", "tenuto", "accent", or null
- "dyn": dynamic marking at this note — "pp","p","mp","mf","f","ff","cresc","dim", or null

Also return written rests of a beat or longer (do NOT report a multirest as a rest entry — those are already handled by the numbering rule above):
- "r": true, and no "p" (omit or leave null)
- "b": beat position where the rest begins
- "d": duration in beats

Use short field names to keep the JSON compact. Return JSON only (no markdown):
{{
  "key_signature": "...",
  "time_signature": "...",
  "tempo_marking": "...",
  "measures": [{{"number": {next_start_measure}, "pg": 1, "row": 1, "notes": [{{"p": "D3", "b": 1.0, "d": 1.5, "a": null, "dyn": "p"}}, {{"r": true, "b": 2.5, "d": 1.5}}]}}]
}}"""

        batch_result = _call_claude_score_batch(vision_parts, prompt, anthropic_api_key,
                                                 next_start_measure, time_sig, budget=budget)
        batch_results.append(batch_result)
        batch_measures = batch_result.get("measures") or []
        if batch_measures:
            next_start_measure = max(m["number"] for m in batch_measures) + 1

    # Merge: measures concatenate in batch order (each batch's numbers are
    # already absolute and correct — the repair pass inside
    # _call_claude_score_batch anchors each batch's own start_measure
    # correctly since next_start_measure was threaded into that batch's
    # call as its start_measure). Page-level facts (key/time signature,
    # tempo) take the first batch that has them, since these describe the
    # whole read, not a single batch. Wedges are recomputed fresh over the
    # full merged measures list, not concatenated per-batch, since a wedge
    # can only be judged across its full dynamic span. A single-batch read
    # (the common case, ≤20 images) behaves EXACTLY as before this task,
    # byte-for-byte: batch_results has one entry, which is exactly what
    # _read_score_notes_claude_once used to return directly.
    all_measures: list[dict] = []
    key_signature = time_signature = tempo_marking = tempo_bpm = None
    source = None
    error = None
    for batch_result in batch_results:
        all_measures.extend(batch_result.get("measures") or [])
        if key_signature is None:
            key_signature = batch_result.get("key_signature")
        if time_signature is None:
            time_signature = batch_result.get("time_signature")
        if tempo_marking is None:
            tempo_marking = batch_result.get("tempo_marking")
        if tempo_bpm is None:
            tempo_bpm = batch_result.get("tempo_bpm")
        if batch_result.get("source") == "claude_vision":
            source = "claude_vision"
        elif source is None:
            source = batch_result.get("source")
        if error is None:
            error = batch_result.get("error")

    # Cross-batch repair: _call_claude_score_batch's own repair pass only
    # guarantees strictly-increasing numbers WITHIN its own batch — its
    # `_prev` resets to None on every call, so it has no knowledge of the
    # previous batch's last number. A batch is a fresh, stateless API call;
    # if its images happen to carry no legible printed numbers, prompt rule
    # 5 tells the model to restart at measure 1 for "the FIRST measure in
    # the image", which would otherwise merge into something like
    # [12..40, 1..15] — duplicated, decreasing, and exactly the
    # "m.30 labeled but m.20 played" bug class _call_claude_score_batch's
    # own repair-pass comment describes. Re-running the same strictly-
    # increasing repair over the FULL merged list closes that gap. This is
    # a no-op whenever len(batches) == 1 (the common case): a single
    # batch's measures are already strictly increasing by construction, so
    # every number here already satisfies n > _prev and nothing is touched.
    _prev = None
    _cross_batch_corrections = 0
    for m in all_measures:
        try:
            n = int(m.get("number"))
        except (TypeError, ValueError):
            n = None
        if n is None or (_prev is not None and n <= _prev):
            n = (_prev + 1) if _prev is not None else start_measure
            _cross_batch_corrections += 1
        m["number"] = n
        _prev = n
    if _cross_batch_corrections:
        print(f"[read_score_notes_claude] cross-batch repair corrected "
              f"{_cross_batch_corrections} measure number(s) that were not strictly "
              f"increasing across the {len(batches)} request batch(es) — likely a "
              f"batch after the first restarted numbering instead of continuing it")

    result = {
        "key_signature": key_signature, "time_signature": time_signature,
        "tempo_marking": tempo_marking, "tempo_bpm": tempo_bpm,
        "wedges": _compute_dynamic_wedges(all_measures),
        "measures": all_measures,
    }
    if source:
        result["source"] = source
    if error and not all_measures:
        result["error"] = error
    return result


def _measure_fingerprint(m: dict) -> tuple:
    """
    Canonical, order-independent-in-formatting comparison key for a single
    measure's musical content — used to tell whether two independent vision
    reads of the SAME page actually agree on what a measure contains.

    Deliberately excludes "dynamic"/"articulation": those are secondary
    details a hallucinating read is less likely to invent consistently
    wrong, and including them would make near-miss reads (right pitches,
    slightly different marcato/accent guess) register as full disagreements,
    triggering an expensive third read for no real accuracy gain.
    """
    notes = m.get("notes") or []
    return tuple(
        (n.get("pitch"), bool(n.get("is_rest")),
         round(float(n.get("beat") or 0), 2), round(float(n.get("duration_beats") or 0), 2))
        for n in notes
    )


def _group_measure_numbers_by_row(reads: list[dict]) -> dict[tuple[int, int], list[int]]:
    """
    For each measure number appearing in ANY of the given reads,
    determines which (page, row) it belongs to by STRICT majority across
    however many of the reads report that measure at all, and groups
    measure numbers by their winning (page, row).

    Used both BEFORE Claude's own reads are reconciled (fed [read_a,
    read_b, read_c] so the tie-break step in the reconciliation loop
    knows each row's full Claude-side measure count before a winner is
    even picked) and AFTER reconciliation (fed [base_result], a single
    already-final read, for the per-measure loop's oemer_measure lookup)
    — a single-read list trivially satisfies "strict majority" for every
    measure it contains, so the same function serves both call shapes
    with no special-casing.

    A measure whose reads don't strictly majority-agree on its row (e.g.
    a genuine 1-1 tie between two different rows) is left out of EVERY
    row's list entirely — never guessed into row 1 or into whichever row
    happened to be checked first. This mirrors the exact "don't guess on
    ambiguous row provenance" rule read_score_notes_claude's own
    per-measure loop already applies to a single already-reconciled
    measure's row field.
    """
    by_number: dict[int, list[dict]] = {}
    for read in reads:
        if read.get("error"):
            continue
        for m in read.get("measures", []):
            by_number.setdefault(m["number"], []).append(m)

    result: dict[tuple[int, int], list[int]] = {}
    for number, candidates in by_number.items():
        rows = [(c.get("page", 1), c.get("row")) for c in candidates if c.get("row") is not None]
        if not rows:
            continue
        counts: dict[tuple[int, int], int] = {}
        for r in rows:
            counts[r] = counts.get(r, 0) + 1
        best_row, best_count = max(counts.items(), key=lambda kv: kv[1])
        if best_count * 2 <= len(rows):
            continue  # no strict majority — don't guess
        result.setdefault(best_row, []).append(number)
    return result


def _align_audiveris_measures(claude_numbers_by_row: dict[tuple[int, int], list[int]],
                               audiveris_by_row: dict[tuple[int, int], dict]) -> dict[int, dict]:
    """
    Given, for each (page, row), the list of Claude's own global measure
    numbers assigned to that row, and that row's Audiveris parse result
    (or a dict with an "error" key, or absent entirely), returns a flat
    {measure_number: audiveris_measure} map — one entry per measure that
    could be confidently aligned, entirely absent for any row where
    alignment isn't trustworthy.

    Alignment is POSITIONAL and ALL-OR-NOTHING PER ROW: Audiveris numbers
    measures 1..N within the row it was given, not globally (see
    _run_audiveris_on_row), so its Nth measure is assumed to correspond
    to the Nth of Claude's own row-assigned measure numbers (sorted
    ascending) — but ONLY when the two counts are exactly equal. A count
    mismatch means at least one side split/merged that row's content
    differently than the other, and guessing which measures line up
    would silently mismatch content across sources — every measure in
    that row is left OUT of the returned map instead, identical to
    oemer_measure=None for all of them. This is the same "don't guess"
    convention used throughout this file (_detect_page_bounds,
    _crop_row_background_columns, _group_measure_numbers_by_row above).

    Before trusting the count comparison at all, Claude's own
    measure-number set for the row must be a CONTIGUOUS run (no gaps).
    _group_measure_numbers_by_row can OMIT a measure number from a row's
    list entirely (no strict-majority row, or — in the pre-reconciliation
    tie-break call shape — a number only one of three reads reported,
    which is not even in the final candidate set). A gap means the count
    we're about to compare against Audiveris is already truncated, so a
    count that happens to match is coincidence, not agreement — aligning
    on it would zip Audiveris's measures against the WRONG Claude
    measures (e.g. Claude's real [1,2,3,4,5,6] truncated to [1,2,4,5,6]
    would align Audiveris's 4th measure, meant for Claude's 5, against
    Claude's 4). A gapped row is treated exactly like a count mismatch —
    skipped entirely, contributing nothing to the returned map.
    """
    aligned: dict[int, dict] = {}
    for row_key, claude_numbers in claude_numbers_by_row.items():
        audiveris_result = audiveris_by_row.get(row_key)
        if not audiveris_result or audiveris_result.get("error"):
            continue
        audiveris_measures = audiveris_result.get("measures") or []
        if len(audiveris_measures) != len(claude_numbers):
            continue
        if not claude_numbers:
            continue
        if max(claude_numbers) - min(claude_numbers) + 1 != len(claude_numbers):
            # Gap in Claude's row-assigned numbers — the count we just
            # compared is truncated, not real. Don't guess.
            continue
        for claude_number, audiveris_measure in zip(sorted(claude_numbers), audiveris_measures):
            aligned[claude_number] = audiveris_measure
    return aligned


def _detect_suspect_rest_gaps(
    claude_numbers_by_row: dict[tuple[int, int], list[int]],
    audiveris_by_row: dict[tuple[int, int], dict],
    start_measure: int,
) -> list[int]:
    """
    Catches a failure mode the disagreement-based reconciliation above
    structurally cannot see: Claude is prompted to OMIT any measure it
    judges entirely rest, and a later measure's number is inferred purely
    from the resulting gap (see read_score_notes_claude's prompt, rule 2:
    "MULTIRESTS CONSUME MEASURE NUMBERS"). When all independent reads
    agree to omit the same range — because they all misjudge how far a
    real multirest actually extends, not from random noise — there is
    nothing for the reads to disagree ON, so _measure_fingerprint-based
    reconciliation finds no dispute and the gap is trusted as a real rest.

    Root-caused 2026-11-29 on a real production take (Home Alone, Pt. 2):
    the printed page has a genuine 8-measure rest (measures 1-8) followed
    immediately by measures 9-14, which have real notes ("The House"
    theme, mp). All independent Claude reads omitted measures 9-14 too,
    extending the believed rest to 14 measures instead of 8 — six real
    measures silently graded as if they were rests, with the DOWNSTREAM
    audio-alignment step the only thing that ever caught it (six
    consecutive "early entrance during the rest" flags), well after the
    score had already been used for grading.
    _align_audiveris_measures (above) explicitly declines to cross-check
    a row with a gap in Claude's numbers ("a gapped row is treated
    exactly like a count mismatch — skipped entirely") specifically
    because a correct multirest ALSO produces a gap — so the one existing
    cross-validation signal in this function is, by design, silent on
    exactly the row shape this bug occurs in.

    This function does not try to recover alignment or invent note
    content — it only asks, independently of any count match: does
    Audiveris's own row-local read (anchored at its row's first measure,
    see run_audiveris_on_row) show real, non-rest content inside the
    span Claude's numbering implies is rest? Audiveris and Claude are
    independent algorithms reading the same ink, so this is a genuinely
    different signal from "do N parallel Claude reads disagree with each
    other" — it survives exactly the all-reads-agree-on-the-same-mistake
    case the existing reconciliation cannot.

    Scoped deliberately narrow:
      - Detection only. Returns a list of suspect GLOBAL measure numbers;
        never fabricates pitches, durations, or rest lengths for them.
        The caller's job is to surface these for human review via the
        existing mandatory score-review gate, not to grade against a guess.
      - A row absent from claude_numbers_by_row (Claude returned NOTHING
        for an entire system) is still checked against Audiveris when
        Audiveris succeeded on it, using Audiveris's own count to keep
        the running measure-number counter moving forward — there is
        nothing else to anchor on for a row Claude said nothing about.
      - Only measures Audiveris actually produced are checked (its crop
        or recognition can itself fail/undercount — this never invents
        positions beyond what Audiveris returned).
    """
    suspect: list[int] = []
    all_row_keys = set(claude_numbers_by_row) | set(audiveris_by_row)
    rows_in_order = sorted(all_row_keys, key=lambda k: (k[0], -1 if k[1] is None else k[1]))

    expected_row_start = start_measure
    for row_key in rows_in_order:
        numbers = sorted(claude_numbers_by_row.get(row_key, []))
        audiveris_result = audiveris_by_row.get(row_key)
        audiveris_measures = (audiveris_result.get("measures") or []
                              if audiveris_result and not audiveris_result.get("error") else [])

        if numbers:
            gap_len = numbers[0] - expected_row_start
            if gap_len > 0 and audiveris_measures:
                for pos in range(min(gap_len, len(audiveris_measures))):
                    if any(not n.get("is_rest") for n in audiveris_measures[pos].get("notes", [])):
                        suspect.append(expected_row_start + pos)
            expected_row_start = numbers[-1] + 1
        elif audiveris_measures:
            # Claude reported nothing at all for this row — check every
            # Audiveris measure it found, and advance the counter by
            # Audiveris's own count (the only information available for
            # a row Claude was silent on).
            for pos, am in enumerate(audiveris_measures):
                if any(not n.get("is_rest") for n in am.get("notes", [])):
                    suspect.append(expected_row_start + pos)
            expected_row_start += len(audiveris_measures)
        # A row with no Claude numbers and no usable Audiveris result
        # contributes nothing and cannot safely advance the counter —
        # left as a known gap in this detector's coverage rather than
        # guessed (same "don't guess" convention as the rest of this file).
    return suspect


def _recover_suspected_rest_gaps(
    claude_numbers_by_row: dict[tuple[int, int], list[int]],
    audiveris_by_row: dict[tuple[int, int], dict],
    start_measure: int,
    prepared_pages: list[dict],
    instrument: str, time_sig: str, anthropic_api_key: str,
    budget: "PaidCallBudget | None" = None,
    max_calls: int = 3,
) -> tuple[list[dict], list[int]]:
    """
    Attempts to resolve what _detect_suspect_rest_gaps flags, via one
    targeted resolve_suspected_rest_gap call PER AFFECTED ROW (every
    suspect number in the same row shares one call, not one call each).

    Walks rows the same way _detect_suspect_rest_gaps does (duplicated
    rather than sharing a helper — the two need different outputs at
    different points in the walk, and this file already accepts this
    kind of duplication elsewhere for the same reason: see
    page_omr_adapter.py's copied-verbatim otsu/binarize comment).

    Returns (recovered_measures, still_suspect):
      - recovered_measures: [{"number", "notes", "page", "row"}, ...] for
        every suspect number the targeted call confidently determined —
        whether that determination is real notes (recovered content to
        splice into the score) or a confirmed rest (the targeted
        re-read agrees with the original omission; trusted, not
        re-flagged). Never fabricated: only ever a number the call
        itself returned and that revalidated.
      - still_suspect: every originally-flagged number this function
        could not confirm (API failure, unparseable response,
        revalidation failure, missing row-crop bytes, or the max_calls
        cap reached) — these get no new measure dict; the caller's
        existing "suspected_omitted_measures" warning stays in place
        for them, unchanged from before this function existed.
    """
    recovered_measures: list[dict] = []
    still_suspect: list[int] = []
    calls_made = 0

    all_row_keys = set(claude_numbers_by_row) | set(audiveris_by_row)
    rows_in_order = sorted(all_row_keys, key=lambda k: (k[0], -1 if k[1] is None else k[1]))

    expected_row_start = start_measure
    for row_key in rows_in_order:
        page_idx, row_idx = row_key
        numbers = sorted(claude_numbers_by_row.get(row_key, []))
        audiveris_result = audiveris_by_row.get(row_key)
        audiveris_measures = (audiveris_result.get("measures") or []
                              if audiveris_result and not audiveris_result.get("error") else [])

        row_start_for_gap = expected_row_start
        if numbers:
            gap_len = numbers[0] - row_start_for_gap
            span = range(min(gap_len, len(audiveris_measures))) if gap_len > 0 else range(0)
            expected_row_start = numbers[-1] + 1
        elif audiveris_measures:
            span = range(len(audiveris_measures))
            expected_row_start += len(audiveris_measures)
        else:
            continue

        row_suspects: list[int] = []
        row_candidates: dict[int, dict] = {}
        for pos in span:
            am = audiveris_measures[pos]
            if any(not n.get("is_rest") for n in am.get("notes", [])):
                number = row_start_for_gap + pos
                row_suspects.append(number)
                row_candidates[number] = am

        if not row_suspects:
            continue

        if calls_made >= max_calls:
            still_suspect.extend(row_suspects)
            continue

        row_bytes = None
        if row_idx is not None and 0 <= page_idx - 1 < len(prepared_pages):
            prepared_rows = prepared_pages[page_idx - 1]["rows"]
            if 0 <= row_idx - 1 < len(prepared_rows):
                row_bytes = prepared_rows[row_idx - 1].get("row_bytes")
        if row_bytes is None:
            print(f"[_recover_suspected_rest_gaps] row {row_key} has suspects "
                  f"{row_suspects} but no usable row crop — leaving flagged")
            still_suspect.extend(row_suspects)
            continue

        calls_made += 1
        resolved = resolve_suspected_rest_gap(
            row_bytes, row_suspects, row_candidates,
            instrument, time_sig, anthropic_api_key, budget=budget)
        for number in row_suspects:
            if number in resolved:
                recovered_measures.append({
                    **resolved[number], "number": number,
                    "page": page_idx, "row": row_idx,
                })
            else:
                still_suspect.append(number)

    return recovered_measures, still_suspect


# Page-omr/copista source values — the only value either adapter's success
# path ever sets ("page_omr"/"copista"); a failed read never sets "source"
# at all (see score_pages_with_page_omr's and score_pages_with_copista's
# error-path returns), so there is nothing else to name here.
_PAGE_OMR_SOURCE = "page_omr"
_COPISTA_SOURCE = "copista"
_VISUAL_ENGINE_SOURCES = (_PAGE_OMR_SOURCE, _COPISTA_SOURCE)


def score_cache_matches_engine(cached_score_notes: dict, score_engine: str) -> bool:
    """
    True when a score_cache hit was produced by the CURRENTLY selected
    engine, False when it was produced by a different one.

    score_cache is keyed only by the photo's content hash (score_path),
    shared across whichever engine last wrote it — switching
    MEDIANT_SCORE_ENGINE does not change that key, so without this check a
    cache hit could silently serve a different engine's result regardless
    of which one is currently selected. See _score_pipeline's cache
    short-circuit (its only call site) for the full reasoning.

    score_engine is the raw MEDIANT_SCORE_ENGINE value ("page_omr",
    "copista", or "" for the default Claude/music21 path) — not a boolean,
    so a third engine never has to be threaded through as a second flag.
    """
    cached_source = cached_score_notes.get("source")
    if score_engine in _VISUAL_ENGINE_SOURCES:
        return cached_source == score_engine
    # Default path: a cache row from either experimental visual engine must
    # never be silently served when neither is currently selected.
    return cached_source not in _VISUAL_ENGINE_SOURCES


def is_vision_sourced_score(score_source: str) -> bool:
    """
    True for any photo-read (not deterministic MusicXML-parsed) score
    source — "claude_vision"/"claude_vision_partial" or either staging
    engine ("page_omr", "copista"). Used to gate score-DTW alignment
    eligibility (see its call site) and the reference-audio provenance
    gate (its other call site) identically for all of them: each is a real
    photo-read model with a measured, non-zero error rate, same risk class
    as Claude vision, not the deterministic-parse risk class music21 is.
    """
    return score_source.startswith("claude_vision") or score_source in _VISUAL_ENGINE_SOURCES


def read_score_notes_claude(
    pages: list[tuple[bytes, str]],
    start_measure: int, instrument: str, time_sig: str,
    anthropic_api_key: str,
    end_measure: int | None = None,
    budget: "PaidCallBudget | None" = None,
) -> dict:
    """
    Reads the score TWICE independently via _read_score_notes_claude_once and
    reconciles the two reads measure-by-measure, instead of trusting a single
    call.

    Needed because Claude vision's mistakes on dense, photographed pages are
    not random noise that averages out — they are CONSISTENT-LOOKING but
    WRONG patterns (mirror-image measures, duplicated measures) that read as
    confident, plausible transcription. A single read has no way to tell a
    confident wrong answer from a confident right one. Two independent reads
    of the identical images will themselves disagree wherever the underlying
    photo is genuinely ambiguous to the model — that disagreement IS the
    signal a single read can never produce.

    Where the two reads agree measure-for-measure (by _measure_fingerprint),
    that measure is high-confidence and used as-is. Where they disagree, a
    THIRD independent read breaks the tie by majority vote (2 of 3) rather
    than arbitrarily preferring the first read — an arbitrary preference
    would silently throw away exactly the cases this function exists to
    catch.

    Between 2026-10-09 and 2026-11-29, all three reads were dispatched in
    PARALLEL from the very start of this function (not two first with a
    third only conditionally dispatched after confirming A and B disagree)
    to trade money for latency: max(A,B,C) wall time instead of A+B+C, at
    the cost of always paying for a third Claude vision call even when A
    and B agree and it's discarded unused. Reverted 2026-11-29 (P0 cost
    directive) now that dollar cost, not wall time, is the binding
    constraint — a real production probe of this exact function
    (modal_worker/probe_result_2243.json) measured $0.98-$1.11 for ONE
    piece, and Gemini+coaching alone already spend ~92% of the $0.25 hard
    per-take ceiling. C is dispatched only once A and B are confirmed to
    disagree — see the dispatch site's own comment for the full reasoning.

    Beyond the two/three-way Claude cross-validation described above, this
    now also orchestrates the rest of the multi-signal pipeline built in
    Tasks 1-10: shared per-row prep (dewarp + readability + measure
    segmentation, once per page, via _prepare_score_rows), deterministic
    validation of every measure (validate_measure), and confidence fusion
    (fuse_measure_confidence) that routes any measure it marks
    needs_resolution through a single targeted, closed-ended resolution
    call (resolve_measure_disagreement) instead of another open re-read.

    OMR cross-validation is provided by Audiveris (not oemer — oemer was
    spiked and rejected; see docs/superpowers/specs/2026-09-23-audiveris-
    cross-validation-design.md for that history and for this feature's
    full design). Audiveris runs per-row, in parallel with Claude's own
    reads (see the dispatch/collect code near the top of this function),
    and its aligned results feed both the reconciliation loop's tie-break
    step and this function's per-measure fuse_measure_confidence calls.

    Return shape is unchanged from the prior single-read version. `end_measure`
    is new and optional (default None, preserving the old call shape for
    read_score_notes_for_reference_audio, which has no declared range): when
    given, it is the student's own last played measure, and the resolution-call
    budget below is spent on measures inside [start_measure, end_measure]
    FIRST. Root-caused 2026-10-10 on a real take ("Procession of the Nobles",
    m.20-37): the function reads the WHOLE photographed page (here, m.1-37)
    and resolved disagreements in page-scan order against a fixed call cap
    — so disagreements in measures the student never played (1-19) spent the
    budget before the scan ever reached measure 37, the one measure that
    actually mattered for that take. end_measure lets the same fixed budget
    be spent on the part of the score the student actually played, at no
    extra Claude-call cost.
    """
    prepared_pages = _prepare_score_rows(pages)

    # Dispatch Audiveris on every raster row NOW, in parallel, before
    # Claude's own sequential reads begin below — Audiveris takes
    # 60-120s per row, so dispatching it first lets its latency mostly
    # hide behind Claude's own read time instead of stacking on top of
    # it. PDF pages already have "rows": [] from _prepare_score_rows
    # (image-only scope, unchanged), so they dispatch zero calls here.
    audiveris_handles: dict[tuple[int, int], object] = {}
    for page_idx, prepared_page in enumerate(prepared_pages, start=1):
        for row_idx, row in enumerate(prepared_page["rows"], start=1):
            try:
                audiveris_handles[(page_idx, row_idx)] = run_audiveris_on_row.spawn(row["row_bytes"])
            except Exception as e:
                # C2: .spawn() itself failing (stale deploy, transient Modal
                # API error, oversized argument) must NOT propagate out of
                # this function — that would break the fail-open invariant
                # this whole feature is built on (see the collection loop's
                # own try/except below). Simply don't add this row's handle;
                # the collection loop then naturally skips it, producing
                # oemer_measure=None for this row exactly as if Audiveris had
                # never run.
                print(f"[read_score_notes_claude] Audiveris dispatch for row "
                      f"{(page_idx, row_idx)} failed: {e}")

    # Reverted 2026-11-29 (P0 cost directive): fire A and B first, dispatch
    # C only after confirming A and B actually disagree, instead of always
    # firing all three up front. The 2026-10-09 "fire all three" change
    # (see CHANGELOG/AGENT_TASKS for that pass) traded money for latency on
    # purpose — "a score where A and B agree now always pays for a third
    # Claude vision call it ends up discarding" was an accepted cost at the
    # time. That trade is no longer affordable: a real production probe of
    # this exact function (modal_worker/probe_result_2243.json) measured
    # $0.98-$1.11 for ONE piece, and Gemini+coaching alone already spend
    # ~92% of the $0.25 hard per-take ceiling — there is no room left to
    # pay for a third read that two-thirds of the time (whenever A and B
    # agree) is never even used. Every real eagerly-dispatched future_c
    # was paid for the moment .submit() ran, whether or not its result was
    # ever read — shutdown(wait=False) stops this function from BLOCKING
    # on it, it does not refund it. Dispatching C only when disagreements
    # are actually found (further down, at the exact point the pre-
    # 2026-10-09 code used to) restores that savings at the cost of paying
    # the latency back (A+B+C summed, not max(A,B,C)) on a genuinely
    # disagreement-heavy piece — accepted deliberately now that dollar
    # cost, not wall time, is the binding constraint.
    from concurrent.futures import ThreadPoolExecutor
    _read_pool = ThreadPoolExecutor(max_workers=2)
    future_a = _read_pool.submit(_read_score_notes_claude_once, pages, prepared_pages, start_measure, instrument, time_sig, anthropic_api_key, budget)
    future_b = _read_pool.submit(_read_score_notes_claude_once, pages, prepared_pages, start_measure, instrument, time_sig, anthropic_api_key, budget)
    read_a = future_a.result()
    read_b = future_b.result()

    # claude_agreement maps measure number -> "agree" | "disagree" |
    # "unavailable". Three states, never a boolean — see
    # fuse_measure_confidence's docstring for why collapsing
    # "unavailable" into "agree" is a correctness bug, not a shortcut.
    #
    # M2: this early return happens BEFORE we collect Audiveris results —
    # on a total-failure read there is no use for them, and there is no
    # reason to block waiting on Modal handles this function is about to
    # discard anyway. future_c is never dispatched in this branch (both
    # of the first two reads already failed outright — a third opinion
    # wouldn't change "nothing to compare"), so this shutdown has nothing
    # real left to stop; it's just the symmetric cleanup every other exit
    # from this pool already does.
    if read_a.get("error") and read_b.get("error"):
        _read_pool.shutdown(wait=False)
        return read_a

    # Collect Audiveris results now — by this point Claude's own two
    # reads have taken real wall-clock time, so most/all Audiveris calls
    # are typically already done. Any failure (crash, timeout) here
    # degrades that row to oemer_measure=None everywhere downstream,
    # identical to today's current behavior — never raises.
    #
    # I1: the timeout budget is a single deadline computed ONCE, not a
    # fixed 160s re-applied on every iteration — the latter could let N
    # rows each burn up to 160s serially (up to N*160s total), which is
    # additive against this function's own callers' Modal timeout
    # (run_full_analysis / generate_reference_audio_background, both
    # timeout=890) rather than the hidden/parallel latency this feature
    # was designed around. A single deadline bounds the TOTAL time this
    # loop can spend across all rows to roughly 160s.
    import time
    deadline = time.monotonic() + 160
    audiveris_by_row: dict[tuple[int, int], dict] = {}
    for row_key, handle in audiveris_handles.items():
        try:
            audiveris_by_row[row_key] = handle.get(timeout=max(0, deadline - time.monotonic()))
        except Exception as e:
            print(f"[read_score_notes_claude] Audiveris row {row_key} failed or timed out: {e}")

    if read_a.get("error"):
        _read_pool.shutdown(wait=False)  # one read already failed — read_c's tie-break role doesn't apply
        base_result = read_b
        # Only ONE read succeeded. There is no cross-validation signal at
        # all here — not agreement, not disagreement, just a single
        # uncorroborated observation per measure. Marking these
        # "unavailable" (rather than defaulting them to "agree") is what
        # stops a half-failed read from inheriting the confidence of two
        # matching reads.
        claude_agreement = {m["number"]: "unavailable" for m in read_b.get("measures", [])}
    elif read_b.get("error"):
        _read_pool.shutdown(wait=False)
        base_result = read_a
        claude_agreement = {m["number"]: "unavailable" for m in read_a.get("measures", [])}
    else:
        by_number_a = {m["number"]: m for m in read_a.get("measures", [])}
        by_number_b = {m["number"]: m for m in read_b.get("measures", [])}
        all_numbers = sorted(set(by_number_a) | set(by_number_b))
        disagreements = [
            n for n in all_numbers
            if _measure_fingerprint(by_number_a.get(n, {})) != _measure_fingerprint(by_number_b.get(n, {}))
        ]
        if not disagreements:
            _read_pool.shutdown(wait=False)  # A and B agreed — the speculative 3rd read goes unused
            print(f"[read_score_notes_claude] two independent reads agree on all "
                  f"{len(all_numbers)} measures — using read 1")
            base_result = read_a
            claude_agreement = {n: "agree" for n in all_numbers}
        else:
            # Split the disagreement by CAUSE before reporting it. A measure the
            # two reads simply don't agree EXISTS (present in one, absent from
            # the other) mismatches here for a completely different reason than
            # a measure both read and transcribed differently: `by_number_b.get(n, {})`
            # fingerprints an absent measure as (), so coverage divergence shows
            # up as content disagreement and inflates the headline rate. A raw
            # "disagree on 53/53" cannot be read as "this page is illegible"
            # without knowing which half it is.
            both = set(by_number_a) & set(by_number_b)
            coverage_only = [n for n in disagreements if n not in both]
            content_diff = [n for n in disagreements if n in both]
            print(f"[read_score_notes_claude] two independent reads disagree on "
                  f"{len(disagreements)}/{len(all_numbers)} measures {disagreements[:20]}"
                  f"{'...' if len(disagreements) > 20 else ''} — running a third read")
            print(f"[read_score_notes_claude] read coverage: A={len(by_number_a)} "
                  f"measures {min(by_number_a) if by_number_a else None}-"
                  f"{max(by_number_a) if by_number_a else None}, "
                  f"B={len(by_number_b)} measures {min(by_number_b) if by_number_b else None}-"
                  f"{max(by_number_b) if by_number_b else None}, "
                  f"both={len(both)}; disagreement cause: {len(content_diff)} content, "
                  f"{len(coverage_only)} coverage-only {coverage_only[:20]}")
            # Only dispatched now, having confirmed it's actually needed —
            # see the dispatch comment above this function's pool creation
            # for why this no longer fires eagerly alongside A and B.
            future_c = _read_pool.submit(_read_score_notes_claude_once, pages, prepared_pages, start_measure, instrument, time_sig, anthropic_api_key, budget)
            read_c = future_c.result()
            _read_pool.shutdown(wait=False)
            by_number_c = {m["number"]: m for m in read_c.get("measures", [])} if not read_c.get("error") else {}
            # I2: the tie-break below needs a time signature to convert
            # durations for _cross_source_measure_match, and must NOT use
            # the raw `time_sig` parameter — that's a caller-supplied HINT
            # (read_score_notes_for_reference_audio hardcodes "4/4"
            # regardless of the piece's actual signature) that can be
            # wrong or a placeholder. base_result's own "time_signature"
            # (built further below, AFTER the tie-break loop runs) is the
            # right value but computed too late for this use, so it's
            # computed here instead, from the same three reads, before the
            # tie-break loop needs it.
            tie_break_time_sig = _majority_vote(
                [read_a.get("time_signature"), read_b.get("time_signature"),
                 read_c.get("time_signature")]) or time_sig
            # Compute the tie-break alignment BEFORE reconciliation picks a
            # winner below — this is why _group_measure_numbers_by_row/
            # _align_audiveris_measures are called here with the raw
            # [read_a, read_b, read_c], not with the not-yet-built
            # reconciled result (see Task 4's docstring on why the same
            # two functions serve both call shapes).
            claude_numbers_by_row_prelim = _group_measure_numbers_by_row([read_a, read_b, read_c])
            aligned_omr_prelim = _align_audiveris_measures(claude_numbers_by_row_prelim, audiveris_by_row)
            usable_rows = sum(1 for r in audiveris_by_row.values() if r.get("measures"))
            print(f"[read_score_notes_claude] Audiveris: {len(audiveris_by_row)}/"
                  f"{len(audiveris_handles)} row(s) collected, {usable_rows} produced "
                  f"measures, {len(aligned_omr_prelim)} measure(s) aligned for tie-break")
            reconciled = []
            claude_agreement = {}
            for n in all_numbers:
                candidates = [by_number_a.get(n), by_number_b.get(n), by_number_c.get(n)]
                candidates = [c for c in candidates if c is not None]
                if not candidates:
                    continue
                fingerprints = [_measure_fingerprint(c) for c in candidates]
                counts: dict = {}
                for fp in fingerprints:
                    counts[fp] = counts.get(fp, 0) + 1
                winning_fp = max(counts, key=lambda fp: counts[fp])
                is_disagreement = counts[winning_fp] < 2 and len(candidates) >= 2
                omr_tie_break_winner = None
                if is_disagreement:
                    omr_measure = aligned_omr_prelim.get(n)
                    if omr_measure is None:
                        print(f"[read_score_notes_claude] m.{n}: disagreement, but no "
                              f"aligned Audiveris measure to consult")
                    else:
                        omr_matches = [c for c in candidates
                                       if _cross_source_measure_match(c, omr_measure, tie_break_time_sig)]
                        if len(omr_matches) == 1:
                            omr_tie_break_winner = omr_matches[0]
                        else:
                            print(f"[read_score_notes_claude] m.{n}: disagreement, Audiveris "
                                  f"consulted but matched {len(omr_matches)} candidate(s) — declining to guess")

                if omr_tie_break_winner is not None:
                    claude_agreement[n] = "disagree_omr_broke_tie"
                    winner = omr_tie_break_winner
                    print(f"[read_score_notes_claude] m.{n}: Audiveris broke a Claude-vs-Claude tie")
                else:
                    claude_agreement[n] = ("agree" if counts[winning_fp] >= 2
                                           else "unavailable" if len(candidates) < 2
                                           else "disagree")
                    winner = next(c for c, fp in zip(candidates, fingerprints) if fp == winning_fp)
                reconciled.append(winner)
            reconciled.sort(key=lambda m: m["number"])
            reads = [read_a, read_b, read_c]
            base_result = {
                "key_signature": _majority_vote(r.get("key_signature") for r in reads),
                "time_signature": _majority_vote(r.get("time_signature") for r in reads),
                "tempo_marking": _majority_vote(r.get("tempo_marking") for r in reads),
                "source": "claude_vision",
                "measures": reconciled,
            }
            base_result["tempo_bpm"] = parse_marked_bpm(base_result["tempo_marking"])
            # (M5, known limitation, deliberate) wedges are computed from
            # `reconciled` HERE, before the per-measure resolution pass
            # below runs and can replace some of these measures' dynamics
            # entirely (resolve_measure_disagreement's prompt only asks for
            # pitch/beat/duration — see its prompt string — and never
            # returns "dyn"). wedges are not recomputed afterward, so a
            # resolved measure's crescendo/decrescendo span is derived from
            # its PRE-resolution dynamics, not its resolved ones. Not
            # fixing this now: the prompt is deliberately NOT being
            # expanded (closed-ended and minimal is the whole point of
            # targeted resolution), and articulation has the same gap for
            # the same reason. Flagging it here so the next person touching
            # this knows it's known, not an oversight.
            base_result["wedges"] = _compute_dynamic_wedges(reconciled)

    # Final alignment for the corroboration lookup below — uses the
    # single, already-reconciled base_result (not the raw read_a/read_b/
    # read_c candidates the tie-break step used) since a winner has
    # already been picked for every measure by this point. M3: because
    # this computation and the tie-break's earlier one (aligned_omr_prelim,
    # above) run against genuinely different inputs — a single reconciled
    # read here vs. three raw candidate reads there, whose row assignments
    # and contiguity can differ — they CAN reach different verdicts about
    # whether a given row's data is trustworthy enough to align; that's
    # expected, not a bug, if a future maintainer notices it.
    claude_numbers_by_row = _group_measure_numbers_by_row([base_result])
    aligned_omr = _align_audiveris_measures(claude_numbers_by_row, audiveris_by_row)

    if base_result.get("error") or not base_result.get("measures"):
        return base_result

    resolved_time_sig = base_result.get("time_signature") or time_sig

    # Group by (page, row) — NOT by page. Grouping by page alone can only
    # fuse single-system pages, and the real target input (the photo this
    # whole redesign exists for) splits into 12 systems. Per-row grouping
    # is what lets the segmentation half of this pipeline (targeted
    # resolution crops) run on dense multi-system pages at all.
    #
    # Row provenance FAILS SAFE, never to row 1. On a 12-system page, a
    # measure whose "row" the model omitted or garbled is not "probably
    # row 1" — it is unknown, and silently calling it row 1 would compare
    # it against a completely unrelated system's crops, manufacturing
    # false resolution targets out of a bookkeeping gap. Unknown
    # provenance instead means row=None: that measure keeps its Claude
    # cross-validation and deterministic validation, and simply forgoes
    # the row-scoped crop-based resolution. Defaulting to 1 is only
    # correct when the page genuinely has one row.
    measures_by_row: dict = {}
    for m in base_result["measures"]:
        page_idx = m.get("page", 1)
        rows_on_page = (len(prepared_pages[page_idx - 1]["rows"])
                        if 0 <= page_idx - 1 < len(prepared_pages) else 0)
        raw_row = m.get("row")
        if rows_on_page <= 1:
            row_key = 1
        elif isinstance(raw_row, int) and 1 <= raw_row <= rows_on_page:
            row_key = raw_row
        else:
            row_key = None   # provenance unavailable — no row-scoped resolution crop
            print(f"[read_score_notes_claude] m.{m.get('number')} has no usable row "
                  f"provenance (got {raw_row!r}, page has {rows_on_page} rows) — "
                  f"skipping row-scoped crop fusion for it rather than guessing row 1")
        measures_by_row.setdefault((page_idx, row_key), []).append(m)

    # The GLOBALLY last measure of the whole score — only this one gets the
    # partial-measure exemption. Using "last of its page/row" instead would
    # exempt every system's final measure from duration validation, which
    # is most of the interior of the piece.
    last_measure_number = max(m["number"] for m in base_result["measures"])
    # Same reasoning for the FIRST measure exemption, keyed on the first
    # printed measure of the whole piece — NOT start_measure. start_measure
    # is where the STUDENT began playing (see the DO NOT renumber comment
    # above in this file), which for any interior take is an ordinary bar
    # with no anacrusis. Keying the exemption on start_measure gave every
    # such take's opening bar a free pass on the duration-sum check.
    first_measure_number = min(m["number"] for m in base_result["measures"])

    final_measures = []
    # Measures that need a resolve_measure_disagreement call get queued here
    # instead of resolved inline — see the parallel dispatch after this loop
    # for why. Each entry is (measure, crop_for_resolution, is_first, is_last).
    pending_resolutions = []
    unresolved_count = 0
    # C1: hard cap on resolution calls per read. A misread time signature
    # (this file's own docstrings record 2/4 vs 3/4 on different runs of
    # the SAME image) makes beats_per_measure_from_time_sig wrong for every
    # measure, which makes validate_measure invalid for all of them, which
    # makes fuse_measure_confidence's "invalid always wins" rule mark all
    # of them needs_resolution — a 50-measure page fans out to 50
    # sequential vision calls with no budget. Past the cap, refusing IS the
    # more correct outcome: a whole-score dispute rate is itself evidence
    # the read is untrustworthy, and paying for the remaining calls just to
    # confirm that would be waste. The measures skipped past the cap are
    # marked unresolved directly, same as a measure with no crop at all.
    # Was a hardcoded 25 (see P0 cost-control fix, 2026-11-26): a real take
    # that disagreed on 47 vs 43 measures hit exactly this cap, in 25 calls,
    # and that call count alone -- with no dollar limit alongside it -- still
    # produced a >=$1.28 overspend. The count cap stays as an outer ceiling;
    # MEDIANT_MAX_ANALYSIS_SPEND_USD (enforced per-call via `budget` below)
    # is what actually bounds the dollar cost now.
    _RESOLUTION_CALL_CAP = MEDIANT_MAX_RESOLUTION_CALLS
    resolution_calls_made = 0

    # row_key may be None (unknown provenance), which can't be compared to
    # an int — sort those last rather than letting sorted() raise.
    #
    # Built once, in page-scan order, as a flat list — then REORDERED below
    # before the fusion/resolution pass runs over it. Keeping the per-row
    # crop/segmentation setup in this first pass (unchanged from before)
    # means the reorder below is a pure priority change, not a second copy
    # of this logic.
    _candidates = []
    for (page_idx, row_idx), row_measures in sorted(
            measures_by_row.items(),
            key=lambda kv: (kv[0][0], float("inf") if kv[0][1] is None else kv[0][1])):
        row_measures.sort(key=lambda m: m["number"])
        row = None
        if row_idx is not None:
            prepared_rows = (prepared_pages[page_idx - 1]["rows"]
                             if 0 <= page_idx - 1 < len(prepared_pages) else [])
            if 0 <= row_idx - 1 < len(prepared_rows):
                row = prepared_rows[row_idx - 1]

        # --- Measure crops, for dispute resolution only -------------------
        segmentation = row["segmentation"] if row else {"measures": [], "confidence": 0.0}
        crops = None
        if segmentation["confidence"] >= 0.6:
            crops = (segmentation["measures"]
                     if align_claude_to_measure_crops(
                         row_measures, len(segmentation["measures"])) is not None
                     else None)

        for i, measure in enumerate(row_measures):
            # Resolve against the tightest image available: this measure's
            # own crop when segmentation was trustworthy, else the whole
            # row. The whole-PAGE fallback (I1) only applies when this hint
            # is still None once a measure actually needs resolution, so it
            # stays lazy, below.
            crop_hint = (crops[i] if crops is not None and i < len(crops)
                        else (row["row_bytes"] if row else None))
            _candidates.append((page_idx, measure, crop_hint))

    # D2: resolve the student's OWN played range [start_measure, end_measure]
    # first, ahead of the rest of the page, within the SAME fixed cap — zero
    # extra Claude calls. Root-caused 2026-10-10 on a real take ("Procession
    # of the Nobles", m.20-37): the old page-scan order spent the whole cap
    # on disagreements in measures the student never played (here, m.1-19)
    # before the scan ever reached measure 37, the one measure that actually
    # mattered for that take — "unresolved (cap reached)" on exactly the
    # measure the student's own report depended on. A stable sort keeps
    # original page-scan order within each tier, so end_measure=None (the
    # other call site, read_score_notes_for_reference_audio, which has no
    # declared range) is byte-for-byte the old behavior.
    if end_measure is not None:
        _candidates.sort(key=lambda c: 0 if start_measure <= c[1]["number"] <= end_measure else 1)

    for page_idx, measure, crop_hint in _candidates:
        is_first = measure["number"] == first_measure_number
        is_last = measure["number"] == last_measure_number
        validation = validate_measure(
            measure, instrument, resolved_time_sig,
            is_first_measure=is_first, is_last_measure=is_last,
        )
        # Real Audiveris corroboration, when this measure's row could
        # be confidently aligned (see _align_audiveris_measures) —
        # None (never {}) for every measure it could not align,
        # identical to the old permanently-unavailable behavior for
        # exactly those measures.
        oemer_measure = aligned_omr.get(measure["number"])
        fusion = fuse_measure_confidence(
            claude_agreement.get(measure["number"], "unavailable"),
            measure, oemer_measure, validation, resolved_time_sig)

        if fusion["needs_resolution"]:
            if resolution_calls_made >= _RESOLUTION_CALL_CAP:
                # C1: cap reached — do not place another call. See the
                # cap comment above for why refusing here is correct,
                # not merely cheap.
                measure = {**measure, "unresolved": True,
                           "issues": fusion["reasons"] +
                           [f"resolution call cap ({_RESOLUTION_CALL_CAP}) reached"]}
                final_measures.append(measure)
                unresolved_count += 1
                print(f"[read_score_notes_claude] m.{measure['number']} UNRESOLVED "
                      f"(cap): {measure.get('issues')}")
                continue

            crop_for_resolution = crop_hint
            if crop_for_resolution is None:
                crop_for_resolution = _whole_page_crop_for_resolution(
                    prepared_pages, page_idx)
            if crop_for_resolution is not None:
                resolution_calls_made += 1
                # Queued, not called inline — see the parallel dispatch
                # below. This measure is appended to final_measures
                # there instead of here.
                pending_resolutions.append((measure, crop_for_resolution, is_first, is_last))
                continue
            else:
                measure = {**measure, "unresolved": True,
                           "issues": fusion["reasons"]}

        if measure.get("unresolved"):
            unresolved_count += 1
            print(f"[read_score_notes_claude] m.{measure['number']} UNRESOLVED: "
                  f"{measure.get('issues')}")

        final_measures.append(measure)

    # Dispatch every queued resolve_measure_disagreement call in parallel
    # instead of one at a time. Each call resolves exactly ONE measure
    # against its own crop and never references another measure's result —
    # candidates is always [measure], a single-element list — so these were
    # never sequential for a correctness reason, only because the loop that
    # queued them happened to be. Confirmed on a real production take: ~19
    # of these calls ran sequentially and took ~3 minutes; concurrent, wall
    # time is bounded by the single slowest call, not their sum. Capped at
    # _RESOLUTION_CALL_CAP (25) workers by construction — pending_resolutions
    # can never exceed that, since resolution_calls_made gates queuing above.
    # resolve_measure_disagreement never raises (see its own docstring) and
    # creates its own Anthropic client per call, so this is safe to run
    # concurrently with no shared mutable state between threads.
    if pending_resolutions:
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=len(pending_resolutions)) as pool:
            resolved_list = list(pool.map(
                lambda job: resolve_measure_disagreement(
                    job[1], [job[0]], instrument, resolved_time_sig, anthropic_api_key,
                    is_first_measure=job[2], is_last_measure=job[3], budget=budget),
                pending_resolutions,
            ))
        for (measure, _crop, _is_first, _is_last), resolved in zip(pending_resolutions, resolved_list):
            resolved["number"] = measure["number"]
            resolved["page"] = measure.get("page", 1)
            resolved["row"] = measure.get("row", 1)
            if resolved.get("unresolved"):
                unresolved_count += 1
                print(f"[read_score_notes_claude] m.{resolved['number']} UNRESOLVED: "
                      f"{resolved.get('issues')}")
            final_measures.append(resolved)

    final_measures = sorted(final_measures, key=lambda m: m["number"])

    # Adjacent-duplicate hallucination check: Claude's vision reads can
    # duplicate one measure's content onto the NEXT measure number,
    # CONSISTENTLY across independent reads (see split_page_into_rows'
    # docstring for the whole-page version of this same failure mode,
    # and read_score_notes_claude's own docstring on "mirror-image
    # measures, duplicated measures" being confident-looking but wrong).
    # Neither the cross-read agreement check above nor Audiveris
    # corroboration can catch this — both check whether independent
    # SOURCES agree with each other, and a source that is wrong but
    # internally consistent with itself passes that check every time.
    # Confirmed live in production: measures 33 and 34 of a real take
    # came back byte-for-byte identical (same single note, same
    # duration) despite going through the full reconciliation pipeline
    # above, which corrupted the downstream measure-timeline alignment
    # and caused both a false wrong-note flag and a contradictory
    # dynamics judgment on the misassigned passage.
    #
    # Only a fingerprint match on truly ADJACENT numbers counts — a
    # numbering gap (e.g. either side of a multirest) means "next" in
    # this list isn't musically next on the page, so it says nothing
    # about duplication. Already-unresolved neighbors are skipped: they
    # already won't be reported as confirmed, so there's nothing this
    # check would additionally protect against.
    #
    # (branch review, 2026-09-30) SHORT measures only (<=3 notes): real
    # repertoire legitimately repeats a short figure back-to-back often
    # enough — a held whole-note re-struck across a barline, two
    # consecutively-written whole-rest bars, a short ostinato cell — that
    # flagging every exact match risked silently withholding correct
    # feedback on those. The real, confirmed production bug this check
    # exists for (m.33/34, above) was a single held note — exactly this
    # shape. A long, complex passage matching its neighbor NOTE-FOR-NOTE
    # (same pitches AND beats AND durations) is both far less likely to
    # be a coincidental legitimate repeat and far less likely to be
    # something Claude hallucinates byte-for-byte by accident, so
    # trading away that narrower slice of coverage is the right side of
    # the tradeoff: it keeps the check aimed at the shape of hallucination
    # actually observed, without silencing real feedback on legitimately
    # repeated longer passages.
    for i in range(1, len(final_measures)):
        prev_m, cur_m = final_measures[i - 1], final_measures[i]
        if cur_m.get("unresolved") or prev_m.get("unresolved"):
            continue
        if cur_m["number"] != prev_m["number"] + 1:
            continue
        if len(cur_m.get("notes") or []) > 3 or len(prev_m.get("notes") or []) > 3:
            continue
        if _measure_fingerprint(cur_m) != _measure_fingerprint(prev_m):
            continue
        for m in (prev_m, cur_m):
            m["unresolved"] = True
            m["issues"] = [
                f"measure {m['number']} is byte-for-byte identical to its "
                f"immediate neighboring measure — this is a known Claude "
                f"vision hallucination pattern (duplicating one measure's "
                f"content onto the next), not independently-agreeing "
                f"sources confirming real content. Declining to report "
                f"this measure's notes/rhythm/dynamics as confirmed rather "
                f"than risk exactly that failure mode."]
            unresolved_count += 1
            print(f"[read_score_notes_claude] m.{m['number']} UNRESOLVED: "
                  f"adjacent-duplicate with its neighbor")

    base_result["measures"] = final_measures
    # Surfaced so callers (and the Task 14 ground-truth test) can tell
    # "this measure is known-shaky" apart from "this measure was accepted
    # confidently" — the distinction the whole redesign turns on.
    base_result["unresolved_measure_count"] = unresolved_count
    if unresolved_count:
        print(f"[read_score_notes_claude] {unresolved_count} measure(s) could not be "
              f"resolved confidently out of {len(final_measures)}")

    # See _detect_suspect_rest_gaps's docstring: catches every-read-agrees-
    # on-the-same-mistake omissions the disagreement-based reconciliation
    # above cannot see. Uses claude_numbers_by_row / audiveris_by_row,
    # already computed earlier in this function for the tie-break and
    # fusion steps — no new Audiveris calls. _recover_suspected_rest_gaps
    # attempts an actual fix (a bounded, targeted re-verification call per
    # affected row), not just a flag — see its own docstring for why this
    # is safe: the task shape asks for an explicit answer per enumerated
    # measure number instead of inferring rest-by-omission, closing the
    # exact loophole that let every original read agree on the same gap.
    recovered_measures, suspected_omitted = _recover_suspected_rest_gaps(
        claude_numbers_by_row, audiveris_by_row, start_measure, prepared_pages,
        instrument, resolved_time_sig, anthropic_api_key, budget=budget)
    if recovered_measures:
        print(f"[read_score_notes_claude] recovered {len(recovered_measures)} "
              f"measure(s) a targeted re-read confirmed were silently omitted: "
              f"{[m['number'] for m in recovered_measures]}")
        base_result["measures"] = sorted(
            base_result["measures"] + recovered_measures, key=lambda m: m["number"])
    if suspected_omitted:
        print(f"[read_score_notes_claude] {len(suspected_omitted)} measure(s) still look "
              f"like they may have been silently omitted as rest, but could not be "
              f"confirmed by a targeted re-read: {suspected_omitted}")
    base_result["suspected_omitted_measures"] = suspected_omitted
    return base_result


def _majority_vote(values) -> object:
    """2-of-3 (or 1-of-2, if the third read never ran) majority vote over a
    small set of scalar values, falling back to the first non-None value if
    every candidate is distinct. Used to reconcile whole-score metadata
    fields (key/time signature, tempo marking) the same way individual
    measures are reconciled by _measure_fingerprint agreement."""
    values = [v for v in values if v is not None]
    if not values:
        return None
    counts: dict = {}
    for v in values:
        counts[v] = counts.get(v, 0) + 1
    return max(counts, key=lambda v: counts[v])


def beats_per_measure_from_time_sig(time_sig: str | None) -> int:
    import re
    m = re.match(r'^(\d+)\s*/\s*(\d+)$', (time_sig or "").strip())
    if not m:
        return 4
    num, denom = int(m.group(1)), int(m.group(2))
    is_compound = num % 3 == 0 and num // 3 >= 2 and denom >= 8
    return num // 3 if is_compound else num


def quarter_lengths_per_beat(time_sig: str | None) -> float:
    """
    How many quarterLengths one NOTATED BEAT is worth.

    music21 reports note durations as quarterLengths but reports `beat` in the
    time signature's own beat unit, and the timing analysis works on the beat
    axis. The two only agree when the beat IS a quarter. Getting this wrong made
    every note in 6/8 look ~33% too short (a dotted-quarter beat is 1.5
    quarterLengths) and every note in 2/2 look twice too long.

      4/4, 3/4, 2/4 -> 1.0     6/8, 9/8, 12/8 -> 1.5 (dotted-quarter beat)
      2/2           -> 2.0     3/8            -> 0.5 (three eighth beats)
    """
    import re
    m = re.match(r'^(\d+)\s*/\s*(\d+)$', (time_sig or "").strip())
    if not m:
        return 1.0
    num, denom = int(m.group(1)), int(m.group(2))
    if denom <= 0:
        return 1.0
    unit = 4.0 / denom                      # quarterLengths in one denominator unit
    is_compound = num % 3 == 0 and num // 3 >= 2 and denom >= 8
    return unit * 3.0 if is_compound else unit


# Written note values in quarterLengths, so feedback can name what the note is
# rather than only quoting milliseconds.
_NOTE_VALUES = [
    (6.0, "dotted whole note"), (4.0, "whole note"), (3.0, "dotted half note"),
    (2.0, "half note"), (1.5, "dotted quarter note"), (1.0, "quarter note"),
    (0.75, "dotted eighth note"), (0.5, "eighth note"),
    (0.375, "dotted sixteenth note"), (0.25, "sixteenth note"),
    (0.125, "thirty-second note"),
]


def note_value_name(quarter_length: float) -> str:
    """Name a written duration, e.g. 3.0 -> 'dotted half note'. '' if unrecognised."""
    for ql, name in _NOTE_VALUES:
        if abs(quarter_length - ql) < 0.02:
            return name
    return ""


def build_measure_audio_timeline(
    score: dict, time_sig: str, bpm: float, beats_per_measure: int,
) -> list[dict]:
    """
    [{"measure", "start_sec", "end_sec"}] for every measure in the score, in
    printed order, regardless of whether the measure contains any pitched
    notes (a rest-only or multirest measure still gets a time span — silence
    in the rendered audio is not a gap in this timeline).

    Assumes one constant time signature for the whole piece — the same
    assumption `score["time_signature"]` (a single top-level field, not
    per-measure) already makes everywhere else in this file. Not a new
    limitation introduced here.
    """
    sec_per_beat = 60.0 / bpm if bpm and bpm > 0 else 0.5
    numbers = sorted(
        m["number"] for m in score.get("measures", [])
        if isinstance(m.get("number"), int)
    )
    if not numbers:
        return []
    first = numbers[0]
    timeline = []
    for num in numbers:
        start_sec = (num - first) * beats_per_measure * sec_per_beat
        end_sec = start_sec + beats_per_measure * sec_per_beat
        timeline.append({
            "measure": num,
            "start_sec": round(start_sec, 3),
            "end_sec": round(end_sec, 3),
        })
    return timeline


def notes_to_timed_events(notes: list[dict], time_sig: str, bpm: float) -> list[dict]:
    """
    Convert flatten_score_notes() output into absolute-time note events:
    [{"midi", "start_sec", "end_sec", "measure"}].

    See this task's header comment for why dur_beats needs
    quarter_lengths_per_beat() as a divisor and abs_beat does not — they are
    different units (dur_beats is a quarterLength; abs_beat is already in
    notated-beat units) despite both having "beat" in the name.
    """
    qlb = quarter_lengths_per_beat(time_sig)
    sec_per_beat = 60.0 / bpm if bpm and bpm > 0 else 0.5
    events = []
    for n in notes:
        start_sec = n["abs_beat"] * sec_per_beat
        dur_notated_beats = (n["dur_beats"] / qlb) if qlb else n["dur_beats"]
        end_sec = start_sec + max(dur_notated_beats, 0.0) * sec_per_beat
        events.append({
            "midi": n["midi"],
            # Rounded to 6dp, not 3dp like build_measure_audio_timeline: at
            # 3dp, non-terminating quotients (e.g. 1.0/1.5 in 6/8 time) round
            # off by up to ~3.3e-4s, which is coarser than downstream
            # comparisons expect. 6dp keeps float noise out while staying
            # well under that tolerance.
            "start_sec": round(start_sec, 6),
            "end_sec": round(max(end_sec, start_sec), 6),
            "measure": n["measure"],
        })
    return events


def generate_reference_audio(score: dict, instrument: str, bpm: float) -> tuple[bytes, list[dict]]:
    """
    Render an AI reference performance of the WHOLE piece (not a played
    range — see this plan's Global Constraints) as WAV audio, plus a
    per-measure timeline for range-selection playback.

    Not unit-tested for actual audio correctness (pretty_midi/soundfile are
    mocked in the test harness, same convention as every other binary/IO-heavy
    dependency in this file) — test_generate_reference_audio_smoke only
    verifies the function runs end-to-end and returns the right shapes. Real
    audio-quality verification is a manual smoke test against a live Modal
    deployment (see this plan's Task 4).
    """
    time_sig = score.get("time_signature") or "4/4"
    beats_per_measure = beats_per_measure_from_time_sig(time_sig)
    notes = flatten_score_notes(score, None, None, beats_per_measure)
    events = notes_to_timed_events(notes, time_sig, bpm)
    timeline = build_measure_audio_timeline(score, time_sig, bpm, beats_per_measure)

    import pretty_midi
    safe_bpm = max(20.0, min(300.0, float(bpm))) if bpm else 120.0
    midi = pretty_midi.PrettyMIDI(initial_tempo=safe_bpm)
    inst = pretty_midi.Instrument(program=gm_program_for_instrument(instrument))
    transpose_semitones = transpose_for_instrument(instrument) or 0
    # Logging added 2026-09-10 while investigating a "wrong notes" report.
    # Turned out to be a flaw in the manual verification method, not this
    # code (a rotated source photo threw off a pixel-position pitch check) —
    # a real pyin trace against the rendered audio matched this exact data,
    # transposed correctly, note for note. Kept because it's what made that
    # possible to confirm quickly: the alternative was re-deriving pitch
    # from raw audio with no ground truth to check it against.
    for ev in events[:6]:
        print(f"[generate_reference_audio] note midi={ev['midi']} measure={ev.get('measure')} "
              f"transpose={transpose_semitones} final_pitch={max(0, min(127, int(ev['midi']) + transpose_semitones))}")
    for ev in events:
        if ev["end_sec"] <= ev["start_sec"]:
            continue
        pitch = max(0, min(127, int(ev["midi"]) + transpose_semitones))
        inst.notes.append(pretty_midi.Note(
            velocity=90, pitch=pitch, start=ev["start_sec"], end=ev["end_sec"],
        ))
    midi.instruments.append(inst)

    audio = midi.fluidsynth(fs=22050, sf2_path="/usr/share/sounds/sf2/FluidR3_GM.sf2")

    import soundfile as sf
    import io
    buf = io.BytesIO()
    sf.write(buf, audio, 22050, format="WAV")
    return buf.getvalue(), timeline


def read_score_notes_for_reference_audio(
    score_urls: list[str], instrument: str, anthropic_api_key: str,
    budget: "PaidCallBudget | None" = None,
) -> dict:
    """
    Downloads a take's score page(s) fresh and reads them via Claude vision,
    always anchored at measure 1 — deliberately NOT whatever measure any
    take happened to start playing at.

    Exists because trusting the shared score_cache table for "the whole
    piece" is unsound: score_cache is keyed by the uploaded image's content
    hash and shared by every take that reuses that exact photo, so it can
    hold a partial parse left over from whichever take first populated it.
    Confirmed live (2026-09-09): a 58-measure clarinet part was cached as
    just 16 measures (20-35) because an earlier take had only played that
    range — Claude's vision read apparently anchored on that take's own
    start_measure despite read_score_notes_claude's prompt explicitly
    warning against exactly this (rule #5: "Do NOT start counting from the
    student's starting measure"). Rather than try to detect an incomplete
    cache (no reliable signal generalizes — a score can legitimately start
    after a real multi-measure rest), reference-audio does its own
    independent, always-fresh, always-unbiased read instead of reusing
    score_cache at all.

    Returns the same shape read_score_notes_claude/parse_score_document
    return: a dict with "measures" (possibly empty) and optionally "error".
    Never raises — a download or parse failure comes back as an empty/error
    result so the caller can fall back rather than crash.
    """
    import httpx
    pages: list[tuple[bytes, str]] = []
    with httpx.Client(timeout=90) as client:
        for u in score_urls:
            if not u:
                continue
            try:
                resp = client.get(u, follow_redirects=True)
                resp.raise_for_status()
                pages.append((resp.content, page_mime_from_response(resp.headers.get("content-type"), "")))
            except Exception as e:
                print(f"[read_score_notes_for_reference_audio] failed to download page: {e}")
    if not pages:
        return {"measures": [], "error": "could not download any score pages"}

    kind = sniff_score_kind(pages[0][0], pages[0][1], score_urls[0] if score_urls else "")
    if kind in ("xml", "mxl"):
        return parse_score_document(pages[0][0], 1, instrument)
    if kind == "visual":
        if not anthropic_api_key:
            return {"measures": [], "error": "vision reading not configured"}
        return read_score_notes_claude(pages, 1, instrument, "4/4", anthropic_api_key, budget=budget)
    return {"measures": [], "error": f"unsupported score kind: {kind}"}


def read_score_notes_for_review(
    pages: list[tuple[bytes, str]], start_measure: int, instrument: str,
    anthropic_api_key: str | None, budget: "PaidCallBudget | None" = None,
) -> dict:
    """
    Reads already-downloaded score page(s) for the score-review checkpoint
    (see "MEDIANT — Implement Score Verification Before Grading"), using
    the SAME engine selection run_full_analysis's own _score_pipeline uses
    (MEDIANT_SCORE_ENGINE=page_omr/claude_vision when explicitly set,
    copista otherwise — see the DEFAULT engine change in "MEDIANT — P0:
    Make First-Time Sheet-Music Analysis Affordable", 2026-11-29) — unlike
    read_score_notes_for_reference_audio (Claude-only), this one must
    match whatever grading will actually use, or the student would be
    reviewing a different transcription than the one they're approving
    for grading. Pages are passed in already downloaded/orientation-
    normalized (the caller already does this for the download-once
    contract this shares with run_full_analysis) rather than re-downloaded
    here.

    Returns the same shape every other score reader returns: a dict with
    "measures" (possibly empty) and optionally "error". Never raises.
    """
    if not pages:
        return {"measures": [], "error": "no score pages provided"}

    kind = sniff_score_kind(pages[0][0], pages[0][1], "")
    if kind in ("xml", "mxl"):
        return parse_score_document(pages[0][0], start_measure, instrument)
    if kind == "visual":
        import os
        # Default (unset) is "copista" — the cheap, local-CPU-only engine,
        # not Claude vision. A from-scratch Claude-vision read of a dense,
        # never-before-seen photo was measured (real production probe) at
        # $0.6-1.5+ for ONE piece, which cannot fit the $0.25/take ceiling
        # even once (let alone the $0.05-$0.08 preferred average) — see
        # this round's validation report. The explicit escape hatch to
        # force the old behavior back is MEDIANT_SCORE_ENGINE=claude_vision
        # (e.g. for a manual A/B check or an emergency rollback); any other
        # unrecognized value also falls through to Claude vision below,
        # same fail-safe posture as before this change.
        score_engine = (os.environ.get("MEDIANT_SCORE_ENGINE") or "copista").strip().lower()
        if score_engine == "page_omr":
            from page_omr_adapter import score_pages_with_page_omr
            return score_pages_with_page_omr(pages, start_measure)
        if score_engine == "copista":
            return score_pages_with_copista(pages, start_measure, instrument)
        if not anthropic_api_key:
            return {"measures": [], "error": "vision reading not configured"}
        return read_score_notes_claude(pages, start_measure, instrument, "4/4", anthropic_api_key, budget=budget)
    return {"measures": [], "error": f"unsupported score kind: {kind}"}


def anchor_and_align_py(
    score: dict,
    events: list[dict],
    tempo_bpm: float | None,
    audio_duration: float,
    start_measure: int,
) -> tuple[list[dict], float, list[dict]]:
    if not events or not score.get("measures"):
        return [], 4.0, []
    bpm_per_measure = beats_per_measure_from_time_sig(score.get("time_signature"))
    t_anchor        = events[0]["time_sec"]
    played_duration = max(1.0, audio_duration - t_anchor)
    sec_per_measure = 4.0
    if tempo_bpm and bpm_per_measure:
        tempo_based = bpm_per_measure * (60.0 / tempo_bpm)
        if 1.0 <= tempo_based <= 30.0:
            sec_per_measure = tempo_based
    sec_per_measure = max(1.0, min(30.0, sec_per_measure))
    estimated_measures = max(1, int(played_duration / sec_per_measure + 0.5))
    last_measure = min(
        start_measure + estimated_measures - 1,
        score["measures"][-1]["number"],
    )
    valid = {m["number"] for m in score["measures"] if m["number"] <= last_measure}
    aligned = []
    for ev in events:
        m_raw = start_measure + int(max(0, ev["time_sec"] - t_anchor) / sec_per_measure)
        m = max(start_measure, min(last_measure, m_raw))
        if m in valid:
            aligned.append({**ev, "measure": m})
    ranges_map: dict = {}
    for ev in aligned:
        m = ev["measure"]
        if m not in ranges_map:
            ranges_map[m] = {"start": ev["time_sec"], "end": ev["time_sec"]}
        else:
            ranges_map[m]["start"] = min(ranges_map[m]["start"], ev["time_sec"])
            ranges_map[m]["end"]   = max(ranges_map[m]["end"],   ev["time_sec"])
    alignment_ranges = [
        {"measure": m, "start": r["start"], "end": max(r["end"], r["start"] + sec_per_measure * 0.9)}
        for m, r in sorted(ranges_map.items())
    ]
    print(f"[anchor_and_align_py] sec/measure={sec_per_measure:.2f}, aligned={len(aligned)}, ranges={len(alignment_ranges)}")
    return aligned, sec_per_measure, alignment_ranges


def _safe_measure_int(val) -> int | None:
    try: return int(val)
    except (TypeError, ValueError): return None


# Written (NOT concert/sounding) pitch range per instrument, generously
# bounded — this validator exists to catch GROSS errors (a two-octave
# misread), not to police advanced/altissimo technique, so ranges lean
# wide rather than tight. Keyed the same lowercase-name, longest-substring-
# match convention as INSTRUMENT_TRANSPOSE (see _instrument_lookup below).
# An instrument absent from this table is NOT flagged for range — missing
# data is not evidence of a problem (see validate_measure's docstring).
INSTRUMENT_WRITTEN_RANGE = {
    "piccolo": (62, 96), "flute": (60, 98), "oboe": (58, 93),
    "english horn": (58, 93), "cor anglais": (58, 93),
    "bassoon": (34, 75), "contrabassoon": (34, 70),
    "clarinet (b♭)": (40, 96), "clarinet (bb)": (40, 96), "bb clarinet": (40, 96),
    "clarinet": (40, 96), "clarinet (a)": (40, 96), "a clarinet": (40, 96),
    "clarinet (e♭)": (40, 96), "clarinet (eb)": (40, 96), "eb clarinet": (40, 96),
    "bass clarinet": (40, 94),
    "soprano saxophone": (58, 90), "alto saxophone": (58, 90),
    "tenor saxophone": (58, 90), "baritone saxophone": (58, 90),
    "alto sax": (58, 90), "tenor sax": (58, 90),
    "recorder": (60, 86),
    "trumpet (b♭)": (54, 86), "trumpet (bb)": (54, 86), "trumpet": (54, 86),
    "trumpet (c)": (54, 86), "cornet (b♭)": (54, 86), "cornet": (54, 86),
    "flugelhorn": (54, 86),
    "french horn (f)": (41, 84), "french horn": (41, 84), "horn": (41, 84),
    "trombone": (28, 70), "bass trombone": (24, 65),
    "euphonium": (28, 77), "tuba": (26, 65),
    "violin": (43, 100), "viola": (48, 88), "cello": (36, 84),
    "double bass": (28, 79),
}

# Instruments where more than one note at the same beat is EXPECTED, not
# suspicious — a short, explicit set, not derived from any transposition
# table (INSTRUMENT_TRANSPOSE encodes transposition amounts, not
# polyphony, and conflating the two was a real mistake caught during this
# spec's own review).
POLYPHONIC_INSTRUMENTS = {
    "piano", "organ", "harpsichord", "guitar", "classical guitar",
    "electric guitar", "bass guitar", "harp", "ukulele", "mandolin", "banjo",
}

# Bowed strings: LIMITED polyphony, not the free-for-all of POLYPHONIC_
# INSTRUMENTS above. A double stop (two notes at one onset) and,
# occasionally, a rolled triple/quadruple stop are idiomatic; anything
# beyond that is not. Owner Decisions D3 — see docs/superpowers/plans/
# 2026-09-12-reference-audio-recognition-pipeline.md.
#
# Distinct from POLYPHONIC_INSTRUMENTS in how BOTH validate_measure
# checks apply to them (see _validate_measure_impl below):
#   - the simultaneous-notes check is skipped entirely, same as fully
#     polyphonic instruments (a double stop is not "unexpected"), but
#   - the duration-sum check is NOT skipped — it runs on the sum of the
#     LONGEST duration per distinct onset (beat), not a plain sum of
#     every note. Two 4-beat notes in a 4-beat double stop then sum to
#     4 (correct), while an invented note at a NEW onset still overshoots
#     and is still caught. A plain sum, or skipping the check outright
#     like POLYPHONIC_INSTRUMENTS, would either false-flag every
#     legitimate double stop or forfeit the overshoot signal entirely.
#
# NAMING TRAP: do NOT add a bare "bass" key here — _instrument_lookup
# does substring matching (`k in key`), and a bare "bass" would match
# "bass clarinet" and "bass trombone", wrongly exempting them from the
# strictly-monophonic checks above. Use full names only.
LIMITED_POLYPHONY_INSTRUMENTS = {
    "violin", "fiddle",
    "viola",
    "cello", "violoncello",
    "double bass", "contrabass", "string bass", "upright bass",
}


def _instrument_lookup(table: dict, instrument: str):
    """Same normalized-string, longest-substring-match lookup convention
    as transpose_for_instrument (worker.py:3982), factored out so
    INSTRUMENT_WRITTEN_RANGE and POLYPHONIC_INSTRUMENTS resolve instrument
    strings identically to how INSTRUMENT_TRANSPOSE already does."""
    key = (instrument or "").strip().lower()
    if not key:
        return None
    if key in table:
        return table[key] if isinstance(table, dict) else True
    hits = [(len(k), (table[k] if isinstance(table, dict) else True))
            for k in table if k in key]
    return max(hits)[1] if hits else None


def validate_measure(measure: dict, instrument: str, time_sig: str,
                      is_first_measure: bool = False, is_last_measure: bool = False) -> dict:
    """
    Deterministic, model-independent checks on one measure's musical
    plausibility. Returns {"valid": bool, "issues": [str, ...]}.

    ASYMMETRIC BY DESIGN: `invalid` is strong evidence something is
    wrong. `valid` is NOT evidence something is right — a measure can
    have the correct note count, duration, range, and voice count while
    every individual pitch is wrong (e.g. printed C-D-E-F misread as
    C-D-F-G passes every check here). Never treat this function's
    `valid` result as sufficient justification for high confidence
    anywhere in the pipeline — see fuse_measure_confidence.

    is_first_measure / is_last_measure exempt a measure from the
    duration-sum check, because a pickup (anacrusis) and a final measure
    are both legitimately partial. These mean first/last **of the whole
    piece**, NOT of a page or system — every system's last measure is an
    ordinary interior measure of the piece and must still be validated.
    Callers computing these from a per-page or per-row slice would
    silently exempt most of the score.

    Expects `measure["notes"]` entries in the SAME shape
    read_score_notes_claude already normalizes to (pitch, is_rest, beat,
    duration_beats), with duration_beats in NOTATED BEAT units (matching
    Claude's own prompt convention) — NOT quarterLengths. A caller
    passing music21/oemer-sourced measures MUST convert duration_beats
    via quarter_lengths_per_beat(time_sig) first. (There is currently no
    such caller: OMR corroboration is live now (via Audiveris, not oemer —
    see docs/superpowers/specs/2026-09-23-audiveris-cross-validation-design.md
    for the full design), but Audiveris-sourced measures only ever reach
    this pipeline through fuse_measure_confidence's oemer_measure parameter
    and _cross_source_measure_match, which does its own
    quarter_lengths_per_beat conversion — never through validate_measure
    directly. So every live caller of THIS function is still
    Claude-sourced. This note is for whoever ever calls validate_measure
    directly with OMR-sourced measures.)

    Never raises. Every sibling in this file (compute_row_readability,
    dewarp_row, split_row_into_measures, resolve_measure_disagreement)
    wraps its body and degrades on failure; this function used to be the
    one exception — a malformed field from an upstream model (e.g.
    duration_beats reported as a word like "half" instead of a number)
    raised ValueError straight out of validate_measure and, unguarded
    inside a Task 11 per-measure loop, would take down the whole score
    read over one bad measure (I6 in the branch review). Per the
    asymmetry rule documented above, a check that could not run is
    reported as `invalid`, never `valid` — the same "fail closed" logic
    the asymmetry note already requires for a check that DID run and
    found nothing wrong.
    """
    try:
        return _validate_measure_impl(measure, instrument, time_sig,
                                       is_first_measure, is_last_measure)
    except Exception as e:
        print(f"[validate_measure] could not validate, reporting invalid: {e}")
        return {"valid": False, "issues": [f"could not validate: {e}"]}


def _validate_measure_impl(measure: dict, instrument: str, time_sig: str,
                            is_first_measure: bool, is_last_measure: bool) -> dict:
    notes = measure.get("notes") or []
    issues: list[str] = []
    is_fully_polyphonic_instrument = bool(_instrument_lookup(POLYPHONIC_INSTRUMENTS, instrument))
    is_limited_polyphony_instrument = bool(_instrument_lookup(LIMITED_POLYPHONY_INSTRUMENTS, instrument))

    # Duration-sum validation is MONOPHONIC-ONLY for a plain sum. Summing
    # every note's duration assumes the notes are sequential; on a fully
    # polyphonic instrument they may be simultaneous at arbitrary offsets,
    # so a single perfectly valid 3-beat triad in 3/4 sums to 9 beats and
    # would be flagged as "impossible" by a naive sum. Proper voice-aware
    # accounting for fully polyphonic instruments is real work, deliberately
    # out of scope for this iteration's budget — skipping the check for
    # them is the honest option: it forfeits a signal rather than emitting
    # a false one, and forfeiting a signal is safe here because `valid` is
    # never treated as evidence of correctness anyway (see this function's
    # asymmetry note above).
    #
    # Bowed strings (LIMITED_POLYPHONY_INSTRUMENTS) get a middle path
    # instead of being lumped into either bucket: their polyphony is
    # constrained to shared onsets (double/triple stops), not arbitrary
    # overlap, so the duration sum is taken per distinct onset — the
    # LONGEST duration_beats among notes sharing a beat, summed across
    # beats — rather than skipped outright (D3, Owner Decisions
    # 2026-09-13). A double stop (two 4-beat notes at beat 1 in 4/4) then
    # measures 4 beats, correctly, while an invented note at a NEW onset
    # still overshoots and is still caught — the signal survives instead
    # of being forfeited. Strictly monophonic instruments keep the
    # existing plain sum below unchanged: with exactly one note per
    # onset, per-onset-max-then-sum and a plain sum are the same number,
    # so there is nothing to gain from routing them through the new path,
    # and keeping the two paths separate keeps this diff minimal and the
    # unchanged path visibly unchanged.
    if not is_first_measure and not is_last_measure and not is_fully_polyphonic_instrument:
        if is_limited_polyphony_instrument:
            longest_per_onset: dict[float, float] = {}
            for n in notes:
                b = round(float(n.get("beat") or 0), 2)
                d = float(n.get("duration_beats") or 0)
                if d > longest_per_onset.get(b, 0.0):
                    longest_per_onset[b] = d
            total_beats = sum(longest_per_onset.values())
        else:
            total_beats = sum(float(n.get("duration_beats") or 0) for n in notes)
        expected = beats_per_measure_from_time_sig(time_sig)
        # ONE-SIDED by design: only flag OVERSHOOT (total_beats > expected).
        # The score-reading prompt (worker.py's read-score-notes prompt)
        # explicitly instructs the model to "return written rests of a beat
        # or longer" — sub-beat rests (an eighth or sixteenth rest) are
        # therefore DELIBERATELY ABSENT from every measure Claude reports,
        # by the prompt's own contract, not a recognition gap. A measure
        # short by exactly a sub-beat rest's worth of beats (e.g. a
        # quarter + eighth-rest + eighth + half in 4/4 sums to 3.5, not 4)
        # is the EXPECTED, correct shape of that measure's data, not
        # evidence of a misread. A two-sided check flagged every such
        # measure `invalid`, which fed fuse_measure_confidence's
        # `invalid always wins` rule and forced needs_resolution=True on
        # perfectly good measures — in the worst case (mixed practice with
        # short rests scattered throughout a piece) escalating to the
        # whole-generation refusal gate in _generate_reference_audio.
        # Overshoot has no such legitimate explanation — there is no
        # prompt contract under which Claude is instructed to report MORE
        # duration than the bar actually holds — so it stays a signal
        # worth keeping: it still catches invented/duplicated notes.
        # Do NOT change this back to a two-sided `abs(...)` check; that
        # was tried and is exactly the bug this comment documents.
        if total_beats - expected > 0.05:
            issues.append(f"duration sum {total_beats:.2f} beats exceeds the "
                           f"{expected} beats expected for {time_sig}")

    written_range = _instrument_lookup(INSTRUMENT_WRITTEN_RANGE, instrument)
    if written_range:
        lo, hi = written_range
        for n in notes:
            if n.get("is_rest") or not n.get("pitch"):
                continue
            midi = midi_from_name(n["pitch"])
            if midi is not None and not (lo <= midi <= hi):
                issues.append(f"pitch {n['pitch']} (MIDI {midi}) is outside the "
                               f"instrument's written range [{lo}, {hi}]")

    if not is_fully_polyphonic_instrument and not is_limited_polyphony_instrument:
        by_beat: dict[float, int] = {}
        for n in notes:
            if n.get("is_rest") or not n.get("pitch"):
                continue
            b = round(float(n.get("beat") or 0), 2)
            by_beat[b] = by_beat.get(b, 0) + 1
        simultaneous = [b for b, count in by_beat.items() if count > 1]
        if simultaneous:
            issues.append(f"unexpected polyphony for a monophonic instrument at "
                           f"beat(s) {simultaneous}")

    return {"valid": not issues, "issues": issues}


def align_claude_to_measure_crops(claude_row_measures: list[dict], crop_count: int) -> list[dict] | None:
    """
    [Revision 2 from the spec] Positionally aligns Claude's measures for
    ONE row (already ordered left-to-right by printed number) to that
    row's measure-crop list from split_row_into_measures, by INDEX —
    never by any measure number oemer itself might separately infer.

    Returns None (alignment refused) if Claude's measure count for this
    row doesn't match crop_count. This mismatch means either
    segmentation or Claude's read is wrong for this row; forcing a
    positional match anyway would silently mislabel every measure after
    the first disagreement, which is worse than not aligning at all.

    (M1) Also refused if the row's measure NUMBERS aren't contiguous.
    split_row_into_measures segments every printed measure in the row,
    but the read prompt explicitly instructs Claude to "omit measures
    that are entirely rest." A row where Claude drops k rest measures
    and segmentation loses k barlines (independently, for its own
    reasons) can still pass the bare count check — with every remaining
    crop off by one position. Resolution would then show the model a
    DIFFERENT measure's crop, get a confident and clean-revalidating
    transcription back, and return it unflagged: a confidently wrong bar,
    the exact failure this whole pipeline exists to eliminate. Requiring
    max-min+1 == count catches any single contiguous gap (the common
    case: a run of omitted rests) without needing to know which measures
    were omitted.
    """
    if len(claude_row_measures) != crop_count:
        return None
    numbers = [m["number"] for m in claude_row_measures]
    if numbers and (max(numbers) - min(numbers) + 1) != len(numbers):
        return None
    return list(claude_row_measures)


def _cross_source_measure_match(claude_measure: dict, oemer_measure: dict,
                                 time_sig: str | None) -> bool:
    """
    Compares a Claude-sourced measure against an OMR (oemer)-sourced
    measure for FUSION purposes only.

    This is deliberately NOT `_measure_fingerprint` and must not be
    merged into it — `_measure_fingerprint` exists to compare two
    same-source Claude reads (see its own docstring; `read_score_notes_claude`
    depends on that exact same-source behaviour and must keep working
    unchanged). Reusing it verbatim across two INDEPENDENT sources was
    the bug: Claude and oemer share neither a pitch-spelling nor a
    duration-unit convention, so comparing their raw fingerprints
    produces false mismatches on ordinary, correctly-read notation:

      * Pitch spelling. Claude is prompted for scientific notation
        ("Bb4"); parse_musicxml (which is what produces oemer's
        measures) emits music21's `nameWithOctave` for the same note
        ("B-4"). Comparing MIDI values via midi_from_name, rather than
        the raw strings, sidesteps every such spelling difference — it
        hit every flat note in every flat key otherwise (per
        midi_from_name's own docstring, "most clarinet writing").
      * Duration units. `parse_musicxml` reports `duration_beats` as a
        music21 quarterLength (see its own worker.py:1497 comment);
        Claude reports notated beats, per its own prompt. The two units
        only coincide in simple time (4/4, 3/4, 2/4) — in 6/8, 2/2, 3/8
        etc. every duration differs by quarter_lengths_per_beat(time_sig).
        Dividing the OMR side's duration by that factor puts both sides
        in the same unit before comparing.

    An EMPTY note list on either side is NEVER treated as a match, even
    against another empty list. Two same-source empty fingerprints are
    legitimately equal (`_measure_fingerprint({}) == _measure_fingerprint
    ({"notes": []})`), but here that would let an unread/empty OMR
    candidate "corroborate" an empty Claude measure at high confidence —
    a measure with no notes validating clean and playing as silence, the
    only false-"high" path found in the branch's fail-open review (I5).
    An empty measure is therefore only ever "unavailable", never a match.
    """
    claude_notes = claude_measure.get("notes") or []
    oemer_notes = oemer_measure.get("notes") or []
    if not claude_notes or not oemer_notes:
        return False
    qlpb = quarter_lengths_per_beat(time_sig) or 1.0

    def _norm(notes, from_quarter_lengths):
        out = []
        for n in notes:
            pitch = n.get("pitch")
            midi = midi_from_name(pitch) if pitch else None
            dur = float(n.get("duration_beats") or 0)
            if from_quarter_lengths:
                dur = dur / qlpb
            out.append((midi, bool(n.get("is_rest")),
                        round(float(n.get("beat") or 0), 2), round(dur, 2)))
        return tuple(out)

    return _norm(claude_notes, False) == _norm(oemer_notes, True)


def fuse_measure_confidence(claude_agreement: str, claude_measure: dict,
                             oemer_measure: dict | None, validation: dict,
                             time_sig: str | None = None) -> dict:
    """
    Combines three signals into one fusion outcome for a single measure.

    claude_agreement is a FOUR-state value, not a boolean:
      * "agree"                — 2+ independent Claude reads produced identical content
      * "disagree"             — independent Claude reads contradicted each other
      * "unavailable"          — only ONE Claude read succeeded, so there was no
                                 cross-validation at all
      * "disagree_omr_broke_tie" — Claude's own reads disagreed with each other, but
                                 an independent Audiveris (OMR) reading matched exactly
                                 one of the disagreeing candidates, breaking the tie

    The four-state distinction is load-bearing. A boolean collapses
    "unavailable" into "agree", which would silently grant a lone,
    uncorroborated observation the same confidence as two independent
    reads that matched. One observation is not agreement — it is an
    absence of evidence either way, and it only becomes acceptable when
    some OTHER independent source (OMR) corroborates it.

    [Revision 2 from the spec] validate_measure's `invalid` is checked
    FIRST and always wins — a measure that fails deterministic checks is
    never rescued by Claude/OMR agreement. Its `valid` verdict is never,
    on its own, sufficient for confidence; every acceptance path below
    also requires positive corroboration from at least two independent
    observations.

    `time_sig` is keyword-with-default so existing call sites and tests
    that only compare simple-time, already-matching-unit measures (where
    quarter_lengths_per_beat is 1.0 either way) keep working unchanged;
    pass it whenever the actual time signature is known, so compound/cut
    time measures fuse correctly (see _cross_source_measure_match).

    `oemer_measure` is treated as UNAVAILABLE (same as `None`) whenever
    it is falsy or carries no notes — an empty OMR reading is an absent
    observation, not a "measure with zero notes" match against anything,
    including another empty measure (see _cross_source_measure_match's
    docstring for the false-"high" path this closes, I5 in the branch
    review).
    """
    if not oemer_measure or not oemer_measure.get("notes"):
        oemer_measure = None

    if not validation.get("valid", False):
        return {"confidence": "low", "needs_resolution": True,
                "reasons": ["validator invalid: " + "; ".join(validation.get("issues", []))]}

    if claude_agreement == "disagree_omr_broke_tie":
        return {"confidence": "high", "needs_resolution": False,
                "reasons": ["Claude's own reads disagreed with each other; an "
                            "independent OMR (Audiveris) reading broke the tie"]}

    if claude_agreement == "disagree":
        return {"confidence": "low", "needs_resolution": True,
                "reasons": ["Claude's own independent reads disagreed on this measure"]}

    if claude_agreement == "unavailable":
        if oemer_measure is None:
            return {"confidence": "low", "needs_resolution": True,
                    "reasons": ["only one Claude read succeeded and no OMR reading is "
                                "available — the measure has exactly one uncorroborated "
                                "observation behind it"]}
        if _cross_source_measure_match(claude_measure, oemer_measure, time_sig):
            return {"confidence": "medium", "needs_resolution": False,
                    "reasons": ["one Claude read, independently corroborated by OMR"]}
        return {"confidence": "low", "needs_resolution": True,
                "reasons": ["one Claude read, contradicted by OMR"]}

    if oemer_measure is None:
        return {"confidence": "medium", "needs_resolution": False,
                "reasons": ["Claude agrees with itself, OMR unavailable for this measure, "
                            "validator passed"]}

    oemer_matches = _cross_source_measure_match(claude_measure, oemer_measure, time_sig)
    if oemer_matches:
        return {"confidence": "high", "needs_resolution": False,
                "reasons": ["Claude agrees with itself, OMR independently matches, validator passed"]}

    return {"confidence": "low", "needs_resolution": True,
            "reasons": ["Claude agrees with itself but OMR independently disagrees — "
                        "this is exactly the 'consistent wrong answer' case same-model "
                        "cross-validation alone cannot catch"]}


def resolve_measure_disagreement(measure_crop_bytes: bytes, candidates: list[dict],
                                  instrument: str, time_sig: str,
                                  anthropic_api_key: str,
                                  is_first_measure: bool = False,
                                  is_last_measure: bool = False,
                                  budget: "PaidCallBudget | None" = None) -> dict:
    """
    Closed-ended disagreement resolution for ONE low-confidence measure
    (the measures fuse_measure_confidence marked needs_resolution=True).

    [Revision 2 from the spec]: replaces the old approach of "just read
    it again" (open-ended, on the whole row/page) with a strictly easier
    task — a tight crop of just this one measure, plus the specific
    candidates already produced, asking the model to pick a match or
    transcribe only this small crop if none match. Structurally harder
    for the model to keep generating a plausible-but-wrong pattern, since
    there's no multi-measure context left to pattern-match against.

    NEVER FAILS OPEN. Every measure reaching this function is here
    because something was already wrong with it — the validator called it
    impossible, or two independent recognizers disagreed. Silently
    returning the first candidate on an API/parse failure would hand back
    exactly the kind of unverified answer that produces confident-wrong
    audio, which is the single failure mode this whole pipeline exists to
    eliminate. So: the resolved result is RE-VALIDATED, and if it still
    doesn't hold up (or the call failed outright), the measure is
    returned marked `"unresolved": True` with its issues attached. The
    caller decides what to do with an unresolved measure; what it must
    NOT do is treat it as confidently correct.

    is_first_measure / is_last_measure MUST be threaded through from the
    caller to the revalidation below. A legitimate one-beat pickup in 4/4
    is exempt from the duration-sum check in the main validation pass; if
    revalidation here forgets that exemption, it re-measures the pickup
    against a full 4 beats, fails it, and marks a CORRECTLY resolved
    measure unresolved — turning the pickup bar of every disputed piece
    into a permanent false alarm.

    Returns a measure dict {"notes": [...]} plus, when resolution
    failed, "unresolved": True and "issues": [...]. Never raises.
    """
    import base64, anthropic as ac

    if not candidates:
        return {"notes": [], "unresolved": True,
                "issues": ["resolve_measure_disagreement called with no candidates"]}

    b64 = base64.b64encode(measure_crop_bytes).decode()
    candidates_text = "\n".join(
        f"Candidate {i+1}: " + ", ".join(
            f"{n.get('pitch') or 'rest'}@beat{n.get('beat')}for{n.get('duration_beats')}beats"
            for n in c.get("notes", [])
        )
        for i, c in enumerate(candidates)
    )
    prompt = f"""You are an expert music engraver verifying a single measure for a {instrument} part.

Here is one measure, cropped tightly from the printed page. Independent readings already produced these candidates:

{candidates_text}

Inspect the printed measure carefully. Which candidate number matches exactly what's printed? If none match exactly, transcribe ONLY this measure yourself.

Return JSON only (no markdown):
{{"matched_candidate": <candidate number, or null if none match>, "notes": [{{"p": "D3", "b": 1.0, "d": 1.5}}]}}

If matched_candidate is not null, "notes" may be empty — the matched candidate's own notes will be used."""

    try:
        client = ac.Anthropic(api_key=anthropic_api_key)
    except Exception as e:
        print(f"[resolve_measure_disagreement] failed: {e}")
        return {**candidates[0], "unresolved": True,
                "issues": [f"resolution call failed: {e}"]}
    _messages = [{"role": "user", "content": [
        {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": b64}},
        {"type": "text", "text": prompt},
    ]}]
    _reserved_usd, _budget_ok = reserve_claude_call_budget(
        client, "claude-sonnet-5", _messages, max_output_tokens=2000, budget=budget)
    if not _budget_ok:
        return {"notes": [], "unresolved": True,
                "issues": ["paid-call budget exhausted or uncountable before this resolution call"]}

    try:
        with client.messages.stream(
            model="claude-sonnet-5",
            max_tokens=2000,
            # No temperature param — claude-sonnet-5 rejects a non-default
            # temperature/top_p/top_k with a 400 (see _call_claude_score_batch
            # for the full history of why this measure-resolution call, like
            # the primary score-read call, wants deterministic output).
            messages=_messages,
        ) as stream:
            msg = stream.get_final_message()
        usage = getattr(msg, "usage", None)
        if usage is not None:
            print(f"[cost] resolve_measure_disagreement model={msg.model} "
                  f"input_tokens={usage.input_tokens} output_tokens={usage.output_tokens}")
            if budget is not None:
                budget.settle(_reserved_usd, actual_claude_call_cost_usd(
                    usage.input_tokens, usage.output_tokens))
        elif budget is not None:
            budget.settle(_reserved_usd, 0.0)
        # See _call_claude_score_batch: adaptive thinking can put a thinking
        # block before the text block, so filter by type rather than index.
        raw = "".join(block.text for block in msg.content if block.type == "text")
        parsed = extract_json_object(raw) or {}

        resolved = None
        matched = parsed.get("matched_candidate")
        if isinstance(matched, int) and not isinstance(matched, bool) and 1 <= matched <= len(candidates):
            # Copy — this must not be a live reference into the caller's
            # candidates list. The caller (Task 11) overwrites number/page/
            # row on the returned dict, and a shared reference would mutate
            # the caller's own input in place. A copy also guarantees any
            # stale "unresolved"/"issues" key a candidate happened to carry
            # doesn't leak through a *successful* match unmasked.
            resolved = {**candidates[matched - 1]}
        else:
            notes = parsed.get("notes")
            if isinstance(notes, list) and notes:
                def _norm_note(n: dict) -> dict:
                    return {
                        "pitch": n.get("pitch") or n.get("p"),
                        "is_rest": bool(n.get("is_rest") or n.get("r") or False),
                        "beat": n.get("beat") if n.get("beat") is not None else n.get("b"),
                        "duration_beats": n.get("duration_beats") if n.get("duration_beats") is not None else n.get("d"),
                    }
                resolved = {"notes": [_norm_note(n) for n in notes]}

        if resolved is None:
            return {**candidates[0], "unresolved": True,
                    "issues": ["resolution produced neither a candidate match nor a transcription"]}

        # Re-validate: a resolution that still fails deterministic checks
        # has not actually resolved anything, and must not be handed back
        # as if it had. The first/last flags are threaded through so a
        # legitimately partial pickup or final bar isn't failed here for
        # the very property that makes it correct.
        recheck = validate_measure(resolved, instrument, time_sig,
                                    is_first_measure=is_first_measure,
                                    is_last_measure=is_last_measure)
        if not recheck["valid"]:
            return {**resolved, "unresolved": True, "issues": recheck["issues"]}
        return resolved
    except Exception as e:
        print(f"[resolve_measure_disagreement] failed: {e}")
        if budget is not None and _reserved_usd:
            budget.settle(_reserved_usd, 0.0)
        return {**candidates[0], "unresolved": True,
                "issues": [f"resolution call failed: {e}"]}


def resolve_suspected_rest_gap(
    row_crop_bytes: bytes,
    suspect_numbers: list[int],
    audiveris_candidates: dict[int, dict],
    instrument: str, time_sig: str, anthropic_api_key: str,
    budget: "PaidCallBudget | None" = None,
) -> dict[int, dict]:
    """
    Targeted re-verification for the measure numbers _detect_suspect_rest_gaps
    flags (see its docstring for the failure this exists to catch: every
    independent Claude read agreeing to omit a range that actually has
    real notes, extending a genuine multirest further than it really goes).

    Deliberately NOT a reuse of resolve_measure_disagreement, even though
    the shape rhymes: that function needs a TIGHT single-measure crop,
    positionally indexed against a segmentation crop list — and
    align_claude_to_measure_crops's own docstring already explains why
    that positional indexing cannot be trusted inside a misjudged
    multirest region (barline-detection segmentation can lose exactly
    the same barlines the OCR/Claude read did, for the same reason, so a
    crop meant for measure 11 can silently be measure 9's). Using the
    WHOLE ROW crop sidesteps that entirely — no per-measure positional
    indexing, nothing to misalign.

    The task shape is also deliberately different from the original
    read: that prompt infers rest-measure numbers by OMISSION (see
    read_score_notes_claude's own prompt, rule 3) — the exact mechanism
    that let every read agree on the same wrong gap. This prompt instead
    asks for an EXPLICIT yes/no per enumerated measure number, with
    Audiveris's own (possibly wrong) read offered as a candidate to
    verify against, not to trust — closing the loophole a plausible,
    confident omission can slip through.

    Returns {measure_number: {"notes": [...]}} — ONLY for numbers the
    model could confidently answer for (whether that answer is real
    notes or a confirmed rest; both are a real determination, not a
    fabrication). A number from suspect_numbers that is ABSENT from the
    return means this call could not determine it (API failure,
    unparseable response, or the model simply didn't answer for it) —
    the caller's existing suspicion flag for that number must stay in
    place, unchanged, for human review. Never raises, never invents a
    pitch, duration, or rest length for a number it could not confirm.
    """
    import base64, anthropic as ac

    if not suspect_numbers:
        return {}

    b64 = base64.b64encode(row_crop_bytes).decode()
    candidates_text = "\n".join(
        f"Measure {n}: " + (", ".join(
            f"{note.get('pitch') or 'rest'}@beat{note.get('beat')}for{note.get('duration_beats')}beats"
            for note in audiveris_candidates.get(n, {}).get("notes", [])
        ) or "rest")
        for n in sorted(suspect_numbers)
    )
    numbers_list = ", ".join(str(n) for n in sorted(suspect_numbers))

    prompt = f"""You are an expert music engraver verifying specific measures for a {instrument} part, cropped from one line of a printed page.

An earlier reading of this same line believed measure(s) {numbers_list} were entirely silent — part of a longer multirest than they actually are. A SEPARATE, independent recognition pass found what might be real notes there instead. Look carefully at exactly these measure(s), counting from the printed measure numbers on the page, and determine for each one whether it is truly rest or has real notes.

The independent pass's own reading, for comparison only — it may be wrong, verify it against what's actually printed, don't just copy it:
{candidates_text}

Time signature: {time_sig}.

You MUST answer for EVERY measure number listed above ({numbers_list}), even any you conclude are truly rest — this is the one case where a rest measure must be reported explicitly, not omitted.

Return JSON only (no markdown):
{{"measures": [{{"number": {sorted(suspect_numbers)[0]}, "notes": [{{"p": "D3", "b": 1.0, "d": 1.5}}]}}, {{"number": {sorted(suspect_numbers)[-1]}, "notes": [{{"r": true, "b": 1.0, "d": 2.0}}]}}]}}"""

    try:
        client = ac.Anthropic(api_key=anthropic_api_key)
    except Exception as e:
        print(f"[resolve_suspected_rest_gap] failed: {e}")
        return {}

    _messages = [{"role": "user", "content": [
        {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": b64}},
        {"type": "text", "text": prompt},
    ]}]
    _reserved_usd, _budget_ok = reserve_claude_call_budget(
        client, "claude-sonnet-5", _messages, max_output_tokens=2000, budget=budget)
    if not _budget_ok:
        print("[resolve_suspected_rest_gap] paid-call budget exhausted or uncountable — declining to call")
        return {}

    try:
        with client.messages.stream(
            model="claude-sonnet-5",
            max_tokens=2000,
            messages=_messages,
        ) as stream:
            msg = stream.get_final_message()
        usage = getattr(msg, "usage", None)
        if usage is not None:
            print(f"[cost] resolve_suspected_rest_gap model={msg.model} "
                  f"input_tokens={usage.input_tokens} output_tokens={usage.output_tokens}")
            if budget is not None:
                budget.settle(_reserved_usd, actual_claude_call_cost_usd(
                    usage.input_tokens, usage.output_tokens))
        elif budget is not None:
            budget.settle(_reserved_usd, 0.0)

        raw = "".join(block.text for block in msg.content if block.type == "text")
        parsed = extract_json_object(raw) or {}
        returned_measures = parsed.get("measures")
        if not isinstance(returned_measures, list):
            return {}

        def _norm_note(n: dict) -> dict:
            return {
                "pitch": n.get("pitch") or n.get("p"),
                "is_rest": bool(n.get("is_rest") or n.get("r") or False),
                "beat": n.get("beat") if n.get("beat") is not None else n.get("b"),
                "duration_beats": n.get("duration_beats") if n.get("duration_beats") is not None else n.get("d"),
            }

        resolved: dict[int, dict] = {}
        for m in returned_measures:
            number = m.get("number")
            if not isinstance(number, int) or number not in suspect_numbers:
                continue
            notes = m.get("notes")
            if not isinstance(notes, list):
                continue
            candidate = {"notes": [_norm_note(n) for n in notes] if notes else
                         [{"pitch": None, "is_rest": True, "beat": 1.0, "duration_beats": None}]}
            # Re-validate exactly like resolve_measure_disagreement: a
            # determination that doesn't hold up deterministically has not
            # actually resolved anything. is_first/is_last intentionally
            # omitted here (always False) — a suspected rest-gap, by
            # definition, lies strictly AFTER a multirest this read itself
            # produced a later measure number for, so it is never the
            # piece's true first measure; closer to real risk of a false
            # "invalid" on an ordinary interior bar than of masking a
            # legitimate pickup/final-bar exemption.
            recheck = validate_measure(candidate, instrument, time_sig,
                                        is_first_measure=False, is_last_measure=False)
            if recheck["valid"]:
                resolved[number] = candidate
            else:
                print(f"[resolve_suspected_rest_gap] m.{number}: targeted re-read did not "
                      f"revalidate ({recheck['issues']}) — leaving it flagged, not guessing")
        return resolved
    except Exception as e:
        print(f"[resolve_suspected_rest_gap] failed: {e}")
        if budget is not None and _reserved_usd:
            budget.settle(_reserved_usd, 0.0)
        return {}


# Sounding pitch relative to WRITTEN pitch, in semitones. Keep in sync with
# src/lib/instruments.js — the form sends these exact names.
INSTRUMENT_TRANSPOSE = {
    "piccolo": 12, "flute": 0, "oboe": 0, "english horn": -7, "cor anglais": -7,
    "bassoon": 0, "contrabassoon": -12,
    "clarinet (b\u266d)": -2, "clarinet (bb)": -2, "bb clarinet": -2, "clarinet": -2,
    "clarinet (a)": -3, "a clarinet": -3,
    "clarinet (e\u266d)": 3, "clarinet (eb)": 3, "eb clarinet": 3,
    "bass clarinet": -14,
    "soprano saxophone": -2, "alto saxophone": -9, "tenor saxophone": -14,
    "baritone saxophone": -21, "alto sax": -9, "tenor sax": -14,
    # NOTE: a bare "saxophone" is deliberately ABSENT. The profile
    # instrument list offers plain "Saxophone", which used to resolve to
    # -9 — alto. A tenor player choosing it got a 5-semitone error on
    # every note, i.e. a whole score of wrong-note flags on correct
    # playing. With no entry, `declared` is None and the offset measured
    # from the audio is used instead, which is right far more often than
    # a guess between four instruments a fifth apart.
    "recorder": 0,
    "trumpet (b\u266d)": -2, "trumpet (bb)": -2, "trumpet": -2, "trumpet (c)": 0,
    "cornet (b\u266d)": -2, "cornet": -2, "flugelhorn": -2,
    "french horn (f)": -7, "french horn": -7, "horn": -7,
    "trombone": 0, "bass trombone": 0, "euphonium": 0, "tuba": 0,
    "violin": 0, "viola": 0, "cello": 0, "double bass": -12, "harp": 0,
    "classical guitar": -12, "electric guitar": -12, "guitar": -12,
    "bass guitar": -12, "ukulele": 0, "mandolin": 0, "banjo": 0,
    "piano": 0, "organ": 0, "harpsichord": 0, "voice": 0,
    "marimba": 0, "vibraphone": 0, "xylophone": 12, "glockenspiel": 24,
    "timpani": 0, "snare drum": 0, "drum set": 0,
}


# Set by find_wrong_note_candidates, read by run_full_analysis so the
# transposition decision reaches pipeline_debug. This was invisible, which is
# exactly why a "wrong note" that was really a B-flat transposition took a
# round of guesswork to pin down instead of being readable off the take.
_LAST_TRANSPOSE_DEBUG: str = ""

# Tier B findings deleted by the confirmed-only filter, kept for diagnostics so
# the gate's false-positive rate is measurable. Never shown to the student.
_LAST_DROPPED_UNCONFIRMED: list = []

# Evidence bundle from the most recent compare_and_coach_claude call, read by
# run_full_analysis and posted to the webhook. Same channel pattern as
# _LAST_DROPPED_UNCONFIRMED above.
_LAST_EVIDENCE: dict = {}

# Measure numbers the score reader marked `unresolved` (owner decision D1) as
# of the most recent compare_and_coach_claude call — the set score-dependent
# findings were suppressed for. compare_and_coach_claude's return type is
# `list[dict]` (the flags) and stays that way, so this out-of-band channel is
# how a caller finds out WHICH measures were skipped and why, same pattern as
# _LAST_DROPPED_UNCONFIRMED / _LAST_EVIDENCE above. Set unconditionally at the
# very top of the function, before any of its early returns, so it always
# reflects the current call even when that call produces zero flags.
# assess_quality does NOT read this — it derives the same set independently
# from `score`, so coverage reporting works even on a call that never reaches
# compare_and_coach_claude at all.
_LAST_SKIPPED_UNRESOLVED_MEASURES: list = []


def _note_transposition_debug(msg: str) -> None:
    global _LAST_TRANSPOSE_DEBUG
    _LAST_TRANSPOSE_DEBUG = msg


def transpose_for_instrument(instrument: str) -> int | None:
    """Declared-instrument transposition, or None when we do not recognise it."""
    key = (instrument or "").strip().lower()
    if not key:
        return None
    if key in INSTRUMENT_TRANSPOSE:
        return INSTRUMENT_TRANSPOSE[key]
    # Longest-substring match so "Bb Clarinet 1" or "Alto Saxophone (Eb)" resolve.
    hits = [(len(k), v) for k, v in INSTRUMENT_TRANSPOSE.items() if k in key]
    return max(hits)[1] if hits else None


# General MIDI program numbers (0-indexed, per the GM spec) for every
# instrument in src/lib/instruments.js's INSTRUMENT_OPTIONS list. Same
# normalized-string-with-longest-substring-match shape as
# INSTRUMENT_TRANSPOSE/transpose_for_instrument, reusing the same key set
# where an instrument appears in both tables, so a string that already
# resolves correctly for transposition resolves the same way here.
#
# Percussion (snare drum, drum set) is deliberately ABSENT: GM drum kits are
# selected by MIDI channel 10, not a program number, and the flattened note
# list's "pitch" field has no meaningful sense for unpitched percussion in
# the first place — these fall through to the piano default below, same as
# any unrecognised instrument. A few entries (bass clarinet, euphonium,
# mandolin, cornet, flugelhorn, contrabassoon) have no distinct GM program
# and reuse the closest available family member — a known, deliberate
# approximation, not a bug.
INSTRUMENT_GM_PROGRAM = {
    "piccolo": 72, "flute": 73, "oboe": 68,
    "english horn": 69, "cor anglais": 69,
    "bassoon": 70, "contrabassoon": 70,
    "clarinet (b♭)": 71, "clarinet (bb)": 71, "bb clarinet": 71, "clarinet": 71,
    "clarinet (a)": 71, "a clarinet": 71,
    "clarinet (e♭)": 71, "clarinet (eb)": 71, "eb clarinet": 71,
    "bass clarinet": 71,
    "soprano saxophone": 64, "alto saxophone": 65, "tenor saxophone": 66,
    "baritone saxophone": 67, "alto sax": 65, "tenor sax": 66,
    "recorder": 74,
    "trumpet (b♭)": 56, "trumpet (bb)": 56, "trumpet": 56, "trumpet (c)": 56,
    "cornet (b♭)": 56, "cornet": 56, "flugelhorn": 56,
    "french horn (f)": 60, "french horn": 60, "horn": 60,
    "trombone": 57, "bass trombone": 57, "euphonium": 58, "tuba": 58,
    "violin": 40, "viola": 41, "cello": 42, "double bass": 43, "harp": 46,
    "classical guitar": 24, "electric guitar": 27, "guitar": 24,
    "bass guitar": 33, "ukulele": 24, "mandolin": 105, "banjo": 105,
    "piano": 0, "organ": 19, "harpsichord": 6, "voice": 52,
    "marimba": 12, "vibraphone": 11, "xylophone": 13, "glockenspiel": 9,
    "timpani": 47,
}

_GM_PROGRAM_DEFAULT = 0   # Acoustic Grand Piano — silence would be worse


def gm_program_for_instrument(instrument: str) -> int:
    """
    General MIDI program number for the declared instrument, or Acoustic Grand
    Piano (0) when unrecognised. Unlike transpose_for_instrument, this never
    returns None — an unmatched instrument should not block audio generation.
    """
    key = (instrument or "").strip().lower()
    if not key:
        return _GM_PROGRAM_DEFAULT
    if key in INSTRUMENT_GM_PROGRAM:
        return INSTRUMENT_GM_PROGRAM[key]
    hits = [(len(k), v) for k, v in INSTRUMENT_GM_PROGRAM.items() if k in key]
    return max(hits)[1] if hits else _GM_PROGRAM_DEFAULT


def find_wrong_note_candidates(
    aligned: list[dict],
    score: dict,
    instrument: str = "",
) -> list[str]:
    """
    Direct CREPE-vs-score comparison to surface wrong note candidates.

    These become CONFIRMED "error" flags shown to the student as fact, so the
    bar for calling a note wrong is deliberately high — a false "you played the
    wrong note" against correct playing costs far more trust than a missed one.
    A candidate must survive all of:

      * confidently tracked (conf ≥ 65) and pitch-stable (spread ≤ 40¢)
      * long enough to be a note rather than a click or scrape
      * ≥2 semitones from every pitch in its measure AND its neighbours, so
        alignment slop is not blamed on the student
      * not an octave displacement (pitch-class distance ≥ 2)
      * measured or declared instrument transposition already applied

    and then the whole set must survive a global sanity gate: if a quarter of
    the notes look wrong, the score read or alignment is broken rather than the
    playing, and nothing is reported at all.
    """
    _note_transposition_debug("not evaluated")
    if not aligned or not score.get("measures"):
        return []

    # Build map: measure_number → list of expected MIDI pitches
    score_by_measure: dict[int, list[int]] = {}
    for m in score["measures"]:
        midis = []
        for n in m.get("notes", []):
            # Rests now carry an explicit "pitch": None entry, so a bare
            # `.get("pitch", "")` would return None (the default only fires on a
            # MISSING key) and midi_from_name(None) would crash on .strip().
            midi = midi_from_name(n.get("pitch") or "")
            if midi is not None:
                midis.append(midi)
        if midis:
            score_by_measure[m["number"]] = midis

    if not score_by_measure:
        return []

    # ── Transposition guard ────────────────────────────────────────────────
    # CREPE hears SOUNDING pitch; the score shows WRITTEN pitch. For a
    # transposing instrument those differ by a fixed interval — a B-flat
    # clarinet (this repertoire) sounds a major 2nd BELOW what is written, an
    # E-flat alto sax a major 6th below. Comparing the two directly makes every
    # correctly-played note look ~2 semitones wrong, which is exactly the
    # "wrong note flags are mostly wrong, the notes I played are right" report.
    #
    # Rather than hard-code a table of instruments (and get it wrong for octave
    # choices, capos, or a student reading a concert-pitch part), measure the
    # offset: take the median semitone difference between each played note and
    # the note DTW matched it to. A real transposition shows up as a tight
    # cluster; genuinely wrong notes are scattered and leave the median at 0.
    # Measure the offset against the note DTW actually MATCHED, not the nearest
    # note in the bar. "Nearest in the bar" hides the very thing we are looking
    # for: on a stepwise passage a 2-semitone shift usually lands exactly on a
    # neighbouring scale degree that is also in that measure, so the difference
    # reads as 0 and the transposition stays invisible. (Measured on a synthetic
    # B-flat part: nearest-in-bar gave a median of 0 with the diffs split evenly
    # between -2 and 0; the matched note gives a clean -2.)
    diffs: list[int] = []
    for ev in aligned:
        ev_midi = ev.get("midi_raw", ev.get("midi"))
        matched = midi_from_name(ev.get("score_pitch") or "")
        if ev_midi is None or matched is None or ev.get("confidence", 0) < 50:
            continue
        diffs.append(int(ev_midi) - matched)
    declared = transpose_for_instrument(instrument)
    measured = None
    if len(diffs) >= 8:
        ordered = sorted(diffs)
        median  = ordered[len(ordered) // 2]
        # Only trust it if most notes agree — otherwise this is just bad playing,
        # not a transposition, and shifting would hide the real errors.
        agree = sum(1 for d in diffs if abs(d - median) <= 1)
        if agree >= 0.6 * len(diffs):
            measured = median

    if declared is not None and measured is not None and abs(measured - declared) > 1:
        # The student said one thing and the audio says another. One of them is
        # wrong and we cannot tell which — a B-flat player reading a concert
        # score looks identical to a broken alignment from here. Guessing means
        # accusing someone of wrong notes they did not play, so say nothing.
        _note_transposition_debug(
            f"CONFLICT declared={declared:+d} ({instrument}) vs measured="
            f"{measured:+d} — wrong-note detection disabled for this take")
        print(f"[find_wrong_note_candidates] SUPPRESSED — {instrument!r} implies "
              f"{declared:+d} semitones but the audio measures {measured:+d}. "
              f"Cannot tell which reading is right, so no wrong notes are reported.")
        return []

    # The student's declaration is now a required field, so prefer it: it is a
    # stated fact, where the measurement is inferred from a DTW alignment that
    # may itself be wrong. They agree in the normal case anyway.
    transpose = declared if declared is not None else (measured or 0)
    _note_transposition_debug(
        f"declared={declared if declared is not None else 'none'} "
        f"measured={measured if measured is not None else 'none'} applied={transpose:+d}")
    if transpose:
        print(f"[find_wrong_note_candidates] applying {transpose:+d} semitones "
              f"(declared={declared}, measured={measured}) for {instrument!r}")
        score_by_measure = {m: [p + transpose for p in ps] for m, ps in score_by_measure.items()}

    # ── Evidence gates ─────────────────────────────────────────────────────
    # These flags are emitted as CONFIRMED and shown as fact, so the bar for
    # calling a note wrong is deliberately high. A wrong note is a sustained,
    # confidently-tracked pitch that does not belong. Anything transient is a
    # key click, a bow scrape, a breath, a reverb tail or a CREPE octave slip —
    # none of which are the student playing a wrong note.
    MIN_CONF    = 65     # well above the 50 used for softer flags
    # `end_sec` is the NEXT onset, so this is an inter-onset interval, not a
    # true note length. Keep the floor under a 16th at 120bpm (0.125s) or fast
    # passages would become invisible to the detector; genuine key clicks, bow
    # scrapes and transients sit well below 80ms.
    MIN_DUR_SEC = 0.08
    MAX_SPREAD  = 40     # a sliding/unstable reading has no pitch to judge

    # First and last onset of each measure — the only places where an off-by-one
    # alignment can plausibly put a correctly-played note in the wrong bar.
    _by_measure: dict[int, list[float]] = {}
    for ev in aligned:
        if ev.get("measure") is not None and ev.get("time_sec") is not None:
            _by_measure.setdefault(ev["measure"], []).append(ev["time_sec"])
    _measure_edges = {m: {min(ts), max(ts)} for m, ts in _by_measure.items() if ts}

    # A squeak is not a wrong note, and must never be reported as one.
    #
    # Until 2026-08-22 clarinet register-break events were deleted outright, so
    # they could not reach this detector. Keeping them (so cracks are reportable
    # at all) opened a path: `looks_like_squeak` accepts an event that is brief
    # AND *any one of* unstable / low-confidence / noisy — so an event kept on
    # TIMBRE alone can still be confidently tracked and stable in pitch, which
    # clears every gate below. To this detector it then looks exactly like a
    # deliberately played note a 12th above the written one.
    #
    # These events are already reported, correctly, by the crack detector.
    _flatness_ref = take_flatness_median(aligned)
    _skipped_squeaks = 0

    considered = 0                       # notes that passed the gates
    suspects: list[dict] = []
    for ev in aligned:
        m_num   = ev.get("measure")
        ev_midi = ev.get("midi_raw", ev.get("midi"))  # unclamped — accurate comparison
        ev_conf = ev.get("confidence", 0)
        if m_num is None or ev_midi is None:
            continue
        if ev.get("squeak_suspect") or looks_like_squeak(ev, _flatness_ref) is True:
            _skipped_squeaks += 1
            continue
        # Duration is unknown on some paths. Skip the gate rather than the note:
        # treating "unknown" as "too short" silently switched the whole detector
        # off, which a test caught only because it asserted real notes ARE found.
        t0, t1 = ev.get("time_sec"), ev.get("end_sec")
        dur = (float(t1) - float(t0)) if (t0 is not None and t1) else None
        if (ev_conf < MIN_CONF
                or (dur is not None and dur < MIN_DUR_SEC)
                or ev.get("cents_spread", 0) > MAX_SPREAD):
            continue
        own = score_by_measure.get(m_num)
        if not own:
            continue
        considered += 1

        # A note sitting one bar off in the alignment is an alignment error, not
        # a wrong note. But alignment slop is a BOUNDARY phenomenon, so only the
        # first and last note of a measure get the neighbouring bars' pitches
        # added. Extending it to every note was far too permissive: on
        # scale-like writing three bars of pitches cover most of the scale, and
        # nothing can ever be called wrong. A test caught that immediately.
        expected = list(own)
        if ev.get("time_sec") in _measure_edges.get(m_num, ()):
            for nb in (m_num - 1, m_num + 1):
                expected.extend(score_by_measure.get(nb, []))

        min_dist = min(abs(ev_midi - e) for e in expected)

        # Pitch-class distance (mod 12, circular) — octave displacement has
        # pc_dist == 0 and is not a wrong note.
        ev_pc       = ev_midi % 12
        min_pc_dist = min(min(abs(ev_pc - (e % 12)), 12 - abs(ev_pc - (e % 12)))
                          for e in expected)

        # If the note is exactly right under the UNtransposed reading, that is
        # the fingerprint of a transposition artifact rather than a mistake —
        # the shape the user saw as "wrong note" flags on correct playing.
        # Requiring an exact match keeps this narrow: it will not swallow a
        # genuine wrong note, which lands on no reading in particular.
        if transpose and any(ev_midi == p - transpose for p in own):
            continue

        if min_dist >= 2 and min_pc_dist >= 2:
            # Report against the note DTW actually matched where we have it —
            # that names what should have sounded at this instant, rather than
            # whichever note in the bar happens to be closest to the mistake.
            # score_pitch is the WRITTEN pitch straight off the page, so it
            # needs the same transposition as everything else in
            # score_by_measure. Mixing the two named a note the student never
            # saw and reported a distance that did not match it.
            matched  = midi_from_name(ev.get("score_pitch") or "")
            in_bar   = min(own, key=lambda e: abs(ev_midi - e))
            ref      = (matched + transpose) if matched is not None else in_bar
            # The distance must be the distance to the note we NAME. `min_dist`
            # is the minimum over the whole (possibly neighbour-expanded) pitch
            # set and is what the gates above are judged on, but printing it
            # beside `ref` produced arithmetic the student can check and find
            # wrong — e.g. "detected G#4, score has D4 (5 semitones away)" when
            # G#4 to D4 is 6. Gate on the set; report against the named note.
            named_dist = abs(ev_midi - ref)
            suspects.append({
                "measure": m_num, "conf": ev_conf,
                "dur": dur if dur is not None else 0.25,
                "dist": named_dist, "time": ev.get("time_sec") or 0.0,
                "played": ev_midi, "expected": ref, "hz": ev.get("pitch_hz", 0),
            })

    # ── Global sanity gate ─────────────────────────────────────────────────
    # A student does not play a quarter of their notes wrong. If the detector
    # thinks they did, the detector is broken — a misread score, a bad DTW
    # alignment, or a transposition we failed to measure — and every flag it
    # produces is noise. Staying silent is strictly better than filling the
    # page with confident wrong-note claims about correct playing, which is
    # exactly what was reported.
    if _skipped_squeaks:
        print(f"[find_wrong_note_candidates] skipped {_skipped_squeaks} squeak-shaped "
              f"event(s) — cracks are reported by the crack detector, not as wrong notes")
    if considered >= 12 and len(suspects) > 0.25 * considered:
        print(f"[find_wrong_note_candidates] SUPPRESSED — {len(suspects)}/{considered} "
              f"notes ({100 * len(suspects) / considered:.0f}%) look wrong, which means "
              f"the score read, alignment or transposition is off, not the playing")
        return []

    # One per measure, keeping the most certain: longest and most confident,
    # then furthest from the written pitch.
    best: dict[int, dict] = {}
    for sp in suspects:
        prev = best.get(sp["measure"])
        key  = (sp["conf"] * min(sp["dur"], 0.5), sp["dist"])
        if prev is None or key > (prev["conf"] * min(prev["dur"], 0.5), prev["dist"]):
            best[sp["measure"]] = sp

    ranked = sorted(best.values(),
                    key=lambda x: -(x["conf"] * min(x["dur"], 0.5)))
    # Capped low on purpose: a handful of certain calls is more useful, and more
    # believable, than twenty marginal ones.
    return [
        f"wrong_note | measure {sp['measure']} | "
        f"CREPE detected {midi_to_scientific(sp['played'])} "
        f"({sp['hz']:.0f} Hz, conf={sp['conf']}%, {sp['dur']:.2f}s), "
        f"score has {midi_to_scientific(sp['expected'])} "
        f"({sp['dist']} semitones away) at t={sp['time']:.2f}s"
        for sp in ranked[:6]
    ]


# Marked levels on a single ordered scale. Only the ordering matters: dynamics
# are relative, and "f is louder than p" is the claim we can actually check.
_DYNAMIC_RANK = {
    "ppp": 0, "pp": 1, "p": 2, "mp": 3, "mf": 4, "f": 5, "ff": 6, "fff": 7,
    "sf": 6, "sfz": 6, "fp": 5, "rf": 6, "rfz": 6,
}
_DYN_MIN_NOTES   = 4    # notes needed at a level before it can be compared
_DYN_MIN_DB      = 3.0  # dB between levels below which there is no real contrast
_DYN_INVERT_DB   = 2.0  # dB the wrong way before calling it inverted


def analyze_dynamics_vs_score(aligned: list[dict], score: dict) -> dict:
    """
    Check dynamics against the score's own markings.

    Dynamics was the one category with no objective corroboration: events only
    carried a three-way loudness bucket (which cannot measure contrast — a
    player with no range and a player with full range produce the same string)
    and `parse_musicxml` hard-coded every note's dynamic to None. So if Gemini
    said "no contrast at the piano marking", nothing could check it.

    Two things are checkable and worth stating:
      contrast — the marked levels are all played at the same volume
      inverted — a section marked louder is actually played softer

    Deliberately RELATIVE. Absolute dBFS depends on mic distance and gain, so
    only differences *within one take* mean anything. Returns
    {"ok": False, "reason": …} when the score carries no usable markings, so
    the caller reports nothing rather than guessing.
    """
    if not aligned:
        return {"ok": False, "reason": "no aligned events"}

    # measure -> prevailing marking, carried FORWARD across measures.
    #
    # The two score sources disagree about what "dynamic" means per note.
    # parse_musicxml now stamps the prevailing marking on every note, but the
    # vision reader returns `dyn` only on the note where the marking is printed
    # — every later note is null. Reading it per measure without carrying it
    # forward therefore gave photo-based scores a handful of isolated measures,
    # never enough to clear the two-levels/four-notes bar, so dynamics silently
    # did nothing for exactly the scores most users upload.
    #
    # A marking applies until the next one. Do that here, once, so both sources
    # behave identically regardless of how the parser filled the field.
    dyn_by_measure: dict[int, str] = {}
    prevailing: str | None = None
    for m in sorted((mm for mm in score.get("measures", [])
                     if isinstance(mm.get("number"), int)),
                    key=lambda mm: mm["number"]):
        for n in m.get("notes", []):
            d = str(n.get("dynamic") or "").strip().lower()
            if d in _DYNAMIC_RANK:
                prevailing = d
                break
        if prevailing:
            dyn_by_measure[m["number"]] = prevailing

    if len(set(dyn_by_measure.values())) < 2:
        return {"ok": False, "reason": "score has fewer than two distinct dynamic markings"}

    # Loudness per marked level. One reading per note (DTW is many-to-one), and
    # only notes loud enough to have been tracked confidently.
    by_level: dict[str, list[float]] = {}
    seen_idx: set = set()
    for ev in aligned:
        db = ev.get("db")
        m  = ev.get("measure")
        if db is None or m is None or ev.get("confidence", 0) < 50:
            continue
        si = ev.get("score_idx")
        if si is not None:
            if si in seen_idx:
                continue
            seen_idx.add(si)
        lvl = dyn_by_measure.get(m)
        if lvl:
            by_level.setdefault(lvl, []).append(float(db))

    usable = {k: v for k, v in by_level.items() if len(v) >= _DYN_MIN_NOTES}
    if len(usable) < 2:
        return {"ok": False, "reason": "not enough notes under two different markings"}

    med = {k: median(v) for k, v in usable.items()}
    ranked = sorted(med, key=lambda k: _DYNAMIC_RANK[k])
    softest, loudest = ranked[0], ranked[-1]
    spread = med[loudest] - med[softest]

    findings: dict = {"ok": True, "levels": {k: round(v, 1) for k, v in med.items()},
                      "spread_db": round(spread, 1), "contrast": None, "inverted": []}

    if spread < _DYN_MIN_DB:
        findings["contrast"] = {
            "softest": softest, "loudest": loudest,
            "spread_db": round(spread, 1),
            "measures": sorted({m for m, d in dyn_by_measure.items() if d in (softest, loudest)}),
        }

    # Any pair played the wrong way round, not just the extremes.
    for i in range(len(ranked)):
        for j in range(i + 1, len(ranked)):
            lo, hi = ranked[i], ranked[j]
            if med[lo] - med[hi] >= _DYN_INVERT_DB:
                findings["inverted"].append({
                    "quieter_marking": hi, "louder_marking": lo,
                    "delta_db": round(med[lo] - med[hi], 1),
                    "measures": sorted({m for m, d in dyn_by_measure.items() if d == hi}),
                })

    print(f"[dynamics] levels={findings['levels']} spread={spread:.1f}dB "
          f"contrast={'yes' if findings['contrast'] else 'no'} "
          f"inverted={len(findings['inverted'])}")
    return findings


_WEDGE_MIN_NOTES = 6     # a slope through fewer points is noise
_WEDGE_MIN_DB    = 1.5   # dB the loudness must move across the whole span


def analyze_wedges(aligned: list[dict], wedges: list[dict]) -> list[dict]:
    """
    Does a written crescendo or diminuendo actually happen?

    Uses the per-note `db` already measured over the note BODY (the window that
    was fixed so articulation stops leaking into dynamics). Relative within the
    take only — absolute dBFS is a fact about mic placement, not playing.
    """
    if not aligned or not wedges:
        return []
    out: list[dict] = []
    for wd in wedges:
        try:
            lo, hi = int(wd["start_measure"]), int(wd["end_measure"])
        except (KeyError, TypeError, ValueError):
            continue
        pts = sorted(
            ((float(e["time_sec"]), float(e["db"])) for e in aligned
             if e.get("db") is not None and e.get("time_sec") is not None
             and e.get("measure") is not None and lo <= int(e["measure"]) <= hi
             and e.get("confidence", 0) >= 50),
            key=lambda p: p[0])
        if len(pts) < _WEDGE_MIN_NOTES:
            continue
        # Compare the two halves rather than fitting a line: a wedge is a
        # direction, and the halves' medians are robust to one loud note.
        half = len(pts) // 2
        first = median([d for _, d in pts[:half]]) or 0.0
        last = median([d for _, d in pts[-half:]]) or 0.0
        delta = last - first
        wants_louder = str(wd.get("kind", "cresc")).startswith("cresc")
        achieved = delta >= _WEDGE_MIN_DB if wants_louder else delta <= -_WEDGE_MIN_DB
        if not achieved:
            out.append({"kind": "cresc" if wants_louder else "dim",
                        "start_measure": lo, "end_measure": hi,
                        "delta_db": round(delta, 1)})
    return out


def find_crack_candidates(aligned: list[dict]) -> list[str]:
    """
    Detect squeaks, cracks and register breaks.

    These are NOT wrong notes and must not share that detector. A wrong note is
    a sustained, confidently-tracked pitch that does not belong;
    `find_wrong_note_candidates` is deliberately strict about exactly that
    (conf >= 65, >= 80ms, stable pitch) — which rejects every squeak, since a
    squeak is short, unstable and violently high. Gating Gemini's "a squeak
    breaks the line" on the wrong-note detector therefore threw the observation
    away, and unconfirmed issues are dropped, so cracks became invisible.

    A crack has its own signature: the pitch leaps FAR ABOVE the note being
    played, briefly, and then comes back. On a clarinet that is typically the
    12th; on brass and flute an octave or more — but the detector deliberately
    takes no `instrument` argument. The interval varies by instrument AND by how
    the crack happens, and a per-instrument threshold tuned on no data would
    reject real cracks while looking authoritative. The generic test (up, far,
    brief, returns) already separates a crack from a written leap.

    Pitch geometry alone still confuses a squeak with a written leap that
    happens to be brief, so the jump must ALSO carry the acoustic signature of a
    squeak (see `looks_like_squeak`). Where timbre cannot be measured the
    geometric test stands on its own — an unmeasurable note must not become an
    automatic negative.

    A second signature needs no pitch jump at all: an airy, noise-like burst
    where a tone should be. That is a split note or an air-ball, and no
    pitch-based test can see it.

    Returns evidence strings for the coaching prompt, one per measure.
    """
    if not aligned:
        return []

    by_measure: dict[int, dict] = {}
    ordered = sorted((e for e in aligned if e.get("time_sec") is not None),
                     key=lambda e: e["time_sec"])
    flatness_ref = take_flatness_median(ordered)
    for i, ev in enumerate(ordered):
        m = ev.get("measure")
        midi = ev.get("midi_raw", ev.get("midi"))
        if m is None or midi is None:
            continue
        t   = float(ev["time_sec"])
        # Uninterrupted span, not the dropout-tolerant one — see
        # `looks_like_squeak`. A squeak measured by held_sec looks long.
        dur = float(ev.get("stable_sec") or ev.get("held_sec") or 0.0)

        # Reference pitch = the notes around it, so this works whether or not
        # the score matched: a crack stands out against its own neighbours.
        neigh = [ordered[j].get("midi_raw", ordered[j].get("midi"))
                 for j in range(max(0, i - 3), min(len(ordered), i + 4)) if j != i]
        neigh = [n for n in neigh if n is not None]
        if len(neigh) < 2:
            continue
        neigh.sort()
        ref = neigh[len(neigh) // 2]

        squeak = looks_like_squeak(ev, flatness_ref)

        jump = midi - ref
        # Up, far, and brief — a sustained high note is just a high note.
        if jump >= 7 and dur <= 0.28:
            # It has to come back down: a crack is an interruption, not a leap
            # into a new register. Compare against what follows.
            after = [ordered[j].get("midi_raw", ordered[j].get("midi"))
                     for j in range(i + 1, min(len(ordered), i + 4))]
            after = [n for n in after if n is not None]
            if after and min(abs(n - ref) for n in after) > 4:
                continue
            # Timbre must agree, when timbre is measurable. `None` = unmeasurable,
            # and the geometric evidence carries it alone.
            if squeak is False:
                continue
            prev = by_measure.get(m)
            if prev is None or jump > prev.get("jump", 0):
                by_measure[m] = {"kind": "jump", "jump": jump, "time": t,
                                 "dur": dur, "midi": midi, "ref": ref}
            continue

        # ── Noise burst: a split/airy note that never leaves its own pitch ──
        # Deliberately stricter than the jump branch. There is no corroborating
        # pitch geometry here, so the spectrum alone has to carry it: markedly
        # noisier than this take's norm AND badly tracked. Anything looser turns
        # ordinary breath noise into a flag.
        if (flatness_ref and isinstance(ev.get("flatness"), (int, float))
                and isinstance(ev.get("confidence"), (int, float))
                and ev["flatness"] >= flatness_ref * 3.0
                and ev["confidence"] <= 55
                and dur <= 0.35):
            if by_measure.get(m) is None:      # a real pitch jump outranks this
                by_measure[m] = {"kind": "noise", "time": t, "dur": dur,
                                 "midi": midi, "ref": ref,
                                 "flat_x": ev["flatness"] / flatness_ref}

    out = []
    for m in sorted(by_measure):
        d = by_measure[m]
        if d.get("kind") == "noise":
            out.append(
                f"crack | measure {m} | note came out airy and unfocused rather "
                f"than as a clear tone ({d['flat_x']:.1f}x the take's usual noise "
                f"level) for {d['dur']:.2f}s at t={d['time']:.2f}s"
            )
        else:
            out.append(
                f"crack | measure {m} | pitch jumped {d['jump']} semitones above the "
                f"surrounding line ({midi_to_scientific(d['ref'])} -> "
                f"{midi_to_scientific(d['midi'])}) for {d['dur']:.2f}s at "
                f"t={d['time']:.2f}s"
            )
    if out:
        print(f"[find_crack_candidates] {len(out)} crack/squeak candidate(s)")
    return out[:8]


_TEMPO_MARK_PCT = 15.0   # below this, a performance is simply not a metronome


def parse_marked_bpm(marking) -> float | None:
    """
    A number from a tempo marking, or None.

    "Allegro" is a tempo WORD, not a tempo. Mapping words to BPM ranges would be
    inventing a number the page does not carry, which is the kind of fabrication
    this pipeline exists to avoid.
    """
    if marking is None:
        return None
    if isinstance(marking, (int, float)):
        return float(marking) if 20 <= float(marking) <= 300 else None
    import re as _re
    m = _re.search(r'(\d{2,3})(?:\.\d+)?', str(marking))
    if not m:
        return None
    val = float(m.group(1))
    return val if 20 <= val <= 300 else None


def check_tempo_vs_marking(fitted_bpm, marked_bpm) -> dict | None:
    """
    How the played tempo compares with the printed one.

    Reported as FACT, not fault. A student practising deliberately slowly has
    made no mistake, and nothing here can tell practice from error — so the
    wording names both numbers and judges neither.
    """
    try:
        f = float(fitted_bpm or 0.0)
        m = float(marked_bpm or 0.0)
    except (TypeError, ValueError):
        return None
    if f <= 0 or m <= 0:
        return None
    pct = (f - m) / m * 100.0
    if abs(pct) < _TEMPO_MARK_PCT:
        return None
    return {"pct": round(abs(pct), 1),
            "direction": "faster" if pct > 0 else "slower",
            "fitted": round(f, 1), "marked": round(m, 1)}


_TEMPO_DECLARED_PCT = 15.0   # same tolerance as the marked-tempo check


def check_tempo_vs_declared(fitted_bpm, declared_bpm) -> dict | None:
    """
    How the played tempo compares with what the student said they'd play.

    Same posture as check_tempo_vs_marking: reported as fact, not fault. A student
    who declared 80 and drifted to 95 made a tempo-stability observation available,
    not a mistake against the score. This is deliberately independent of
    check_tempo_vs_marking — both can fire on the same take (declared slower than
    marked, then played faster than declared, is two true, non-contradictory facts).
    """
    try:
        f = float(fitted_bpm or 0.0)
        d = float(declared_bpm or 0.0)
    except (TypeError, ValueError):
        return None
    if f <= 0 or d <= 0:
        return None
    pct = (f - d) / d * 100.0
    if abs(pct) < _TEMPO_DECLARED_PCT:
        return None
    return {"pct": round(abs(pct), 1),
            "direction": "faster" if pct > 0 else "slower",
            "fitted": round(f, 1), "declared": round(d, 1)}


_REST_ONSET_GRACE   = 0.15   # s after the rest starts before an onset counts
_REST_MIN_CONF      = 65     # same bar as the wrong-note detector
_REST_MAX_SPREAD    = 40     # cents; a sliding reading is not a held note
_REST_MIN_HELD      = 0.15   # s of actual sound


def find_rest_violations(aligned, rest_windows, measure_span_fn,
                         beats_per_measure) -> list[str]:
    """
    Sustained playing where the score is silent.

    This accuses a student of playing where they believe they rested, so the bar
    is deliberately the wrong-note detector's, not something looser. A note
    RINGING INTO a rest is correct playing — that is release, not sound — so an
    onset must start meaningfully after the rest begins to count at all.

    `measure_span_fn(measure) -> (start_sec, end_sec) | None` is supplied by the
    caller rather than resolved here, so this stays a pure function testable
    without the timeline, the score reader, or any audio.
    """
    if not aligned or not rest_windows:
        return []
    bpm_m = max(1, int(beats_per_measure or 4))
    out: list[str] = []
    for win in rest_windows:
        span = measure_span_fn(win["measure"])
        if not span:
            continue                     # cannot place this rest in time
        m_start, m_end = span
        m_dur = max(0.01, m_end - m_start)
        spb = m_dur / bpm_m
        r_start = m_start + (win["start_beat"] - 1.0) * spb
        r_end = min(m_end, m_start + (win["end_beat"] - 1.0) * spb)
        if r_end - r_start <= 0:
            continue
        for ev in aligned:
            t = ev.get("time_sec")
            if t is None:
                continue
            # Must START inside the rest, past the grace window — anything
            # earlier is the previous note still sounding.
            if not (r_start + _REST_ONSET_GRACE <= float(t) < r_end):
                continue
            if ev.get("confidence", 0) < _REST_MIN_CONF:
                continue
            if ev.get("cents_spread", 0) > _REST_MAX_SPREAD:
                continue
            if float(ev.get("held_sec") or 0.0) < _REST_MIN_HELD:
                continue
            out.append(
                f"rest_violation | measure {win['measure']} | "
                f"a {win['beats']:g}-beat rest is written here but a note sounds "
                f"for {float(ev.get('held_sec') or 0):.2f}s at t={float(t):.2f}s")
            break                        # one per rest window
    return out[:6]


# ── Change 2: severity-weighted score formula ─────────────────────────────────
# Base weights by flag type. `magnitude` names the field on the flag dict that
# holds a numeric deviation value; None means no magnitude scaling.
# Tune these values without touching the formula — the formula reads from here.
FLAG_WEIGHTS: dict[str, dict] = {
    "error":        {"base": 8.0,  "magnitude": None},           # wrong notes — binary, high cost
    "intonation":   {"base": 3.0,  "magnitude": "cents_deviation"},   # scaled by ¢ off
    "timing":       {"base": 2.5,  "magnitude": "timing_deviation_ms"},# scaled by ms off
    "rhythm":       {"base": 2.5,  "magnitude": "timing_deviation_ms"},
    "dynamics":     {"base": 2.5,  "magnitude": None},
    "articulation": {"base": 2.0,  "magnitude": None},
    "phrasing":     {"base": 1.5,  "magnitude": None},
    "voicing":      {"base": 1.5,  "magnitude": None},
    "tone":         {"base": 2.0,  "magnitude": None},     # Gemini-only → softer
    "technique":    {"base": 1.5,  "magnitude": None},     # Gemini visual → softer
    "posture":      {"base": 1.0,  "magnitude": None},     # global/soft — lowest weight
}
_CENTS_SCALE    = 25.0   # 25¢ off → multiplier 1.0; 50¢ → 2.0; 10¢ → 0.4
_TIMING_MS_SCALE = 400.0  # 400ms off → multiplier 1.0; 800ms → 2.0; 200ms → 0.5




def _flag_penalty(flag: dict) -> float:
    """Return the weighted penalty for a single flag."""
    ftype = flag.get("type", "")
    w     = FLAG_WEIGHTS.get(ftype, {"base": 2.0, "magnitude": None})
    base  = w["base"]
    mag   = w["magnitude"]

    if mag == "cents_deviation":
        c    = flag.get("cents_deviation")
        mult = min(2.5, max(0.4, abs(c) / _CENTS_SCALE)) if c is not None else 1.0
    elif mag == "timing_deviation_ms":
        ms   = flag.get("timing_deviation_ms")
        mult = min(2.0, max(0.4, ms / _TIMING_MS_SCALE)) if ms is not None else 1.0
    else:
        mult = 1.0

    # Unconfirmed flags never reach here: `compare_and_coach_claude` filters
    # `deduped_issues` to confirmed=True before building flags (a deliberate
    # product decision — hedged findings were removed on 2026-07-24). The old
    # `_UNCONFIRMED_MULT` discount and the grouped/occurrences branch were both
    # written for the earlier hedging model and had no reachable producer once
    # `_group_similar_flags` stopped being called; they read as live policy while
    # doing nothing, which is exactly how this file's tier logic came to be
    # described wrongly. Deleted rather than left as decoration.
    return base * mult


def compute_weighted_score(flags: list[dict]) -> int:
    """Replace the flat -6/flag formula with a severity-weighted penalty sum."""
    total = sum(_flag_penalty(f) for f in flags)
    return max(45, min(98, round(95 - total)))


# ── Change 4: Gemini measure-number cross-validation ─────────────────────────
def validate_gemini_measures(assessment: dict, score: dict) -> tuple[dict, int]:
    """
    Remove Gemini items with impossible measure numbers (≤ 0).

    We intentionally do NOT discard based on the parsed score range because
    read_score_notes_claude may only return a partial parse (e.g. 8 of 20
    measures) — discarding Gemini flags for the unparsed tail would silently
    drop real feedback for the second half of the performance.

    Returns (validated_assessment, n_discarded).
    """
    discarded = 0
    validated: dict = {}

    for cat in ("intonation_issues", "rhythm_issues", "wrong_notes_cracks",
                "dynamics_issues", "tone_issues"):
        items = assessment.get(cat, [])
        clean = []
        for item in items:
            if isinstance(item, dict):
                raw_m = item.get("measure")
                try:
                    m = int(raw_m)
                    if m <= 0:
                        print(f"[gemini_validate] discarding {cat} m.{m} — impossible measure number")
                        discarded += 1
                        continue
                except (ValueError, TypeError, AttributeError):
                    pass  # keep if measure is unparseable — can't validate
            clean.append(item)
        validated[cat] = clean

    # Preserve visual / non-measure categories unchanged
    for k in ("posture_issues", "technique_issues", "overall"):
        validated[k] = assessment.get(k, [] if k != "overall" else "")

    if discarded:
        print(f"[gemini_validate] discarded {discarded} items with impossible measure numbers")

    return validated, discarded


def build_measure_timeline(
    measure_lo: int,
    measure_hi: int,
    anchors: dict,
    sec_per_measure: float,
    last_event_time: float | None = None,
    piece_len: float = 0.0,
) -> list[dict]:
    """
    Build THE measure->time map: one contiguous, non-overlapping span per measure
    covering measure_lo..measure_hi inclusive.

    Why this exists. Measure labels and Loop windows used to be produced by two
    separate ~70-line functions, each with the same seven-tier ladder (DTW ranges,
    scaled beats, two-point map, uniform tempo, raw beats, ...), kept mirrored by
    hand. Because each resolved its tier INDEPENDENTLY per call, a flag's label
    could come from the DTW tier while its Loop window came from the beat-grid
    tier — two different models of where a measure sits. That is the root cause of
    every "the number doesn't match the clip" and "the loop doesn't stop at the
    right measure" bug: not arithmetic, but two sources of truth.

    Here the tier is chosen ONCE by the caller (it supplies whatever anchors it
    has), and every consumer reads the single array this returns. Disagreement
    becomes structurally impossible rather than something to keep re-fixing.

    `anchors` maps measure number -> the time that measure is known to start.
    Measures with no anchor (rest-only bars, multirests, anything the detector
    missed) are INTERPOLATED between neighbouring anchors on the measure-number
    axis, so they still get real bounds instead of falling through to a different
    model. Interpolating on measure number — not on "index of measures we
    happened to detect" — is what makes an 11-bar multirest occupy eleven bars of
    time rather than collapsing to nothing.

    Returns [{"measure": int, "start": float, "end": float}], ascending, where
    every end == the next measure's start.
    """
    if measure_hi < measure_lo:
        measure_hi = measure_lo
    spm = float(sec_per_measure) if sec_per_measure and sec_per_measure > 0.05 else 1.0

    # Keep only usable anchors, and enforce that time increases with measure
    # number. A single mis-assigned onset would otherwise invert a segment and
    # produce a negative-length measure.
    pts: list[tuple[int, float]] = []
    for m, t in sorted((int(k), float(v)) for k, v in anchors.items()
                       if v is not None and measure_lo <= int(k) <= measure_hi):
        if not pts or t > pts[-1][1]:
            pts.append((m, t))

    starts: dict[int, float] = {}
    if len(pts) >= 2:
        for m in range(measure_lo, measure_hi + 1):
            if m <= pts[0][0]:
                m0, t0 = pts[0]
                m1, t1 = pts[1]
                slope = (t1 - t0) / max(1, m1 - m0)
                starts[m] = t0 - slope * (m0 - m)
            elif m >= pts[-1][0]:
                m0, t0 = pts[-2]
                m1, t1 = pts[-1]
                slope = (t1 - t0) / max(1, m1 - m0)
                starts[m] = t1 + slope * (m - m1)
            else:
                for (ma, ta), (mb, tb) in zip(pts, pts[1:]):
                    if ma <= m <= mb:
                        frac = (m - ma) / max(1, mb - ma)
                        starts[m] = ta + frac * (tb - ta)
                        break
    else:
        base_m, base_t = pts[0] if pts else (measure_lo, 0.0)
        for m in range(measure_lo, measure_hi + 1):
            starts[m] = base_t + (m - base_m) * spm

    # Strictly increasing, with a floor so no measure can be zero-length.
    MIN_DUR = 0.12
    ordered = sorted(starts)
    for i, m in enumerate(ordered):
        starts[m] = max(0.0, starts[m])
        if i and starts[m] < starts[ordered[i - 1]] + MIN_DUR:
            starts[m] = starts[ordered[i - 1]] + MIN_DUR

    # end == next start, so the spans tile the timeline with no gaps or overlaps.
    # The final measure has no successor: run it to the last sounded note plus a
    # measure, which is what makes Loop include that measure's last note instead
    # of stopping on its onset.
    out: list[dict] = []
    for i, m in enumerate(ordered):
        if i + 1 < len(ordered):
            end = starts[ordered[i + 1]]
        else:
            end = max(starts[m] + spm, (last_event_time or 0.0) + spm * 0.5)
            if piece_len > 0:
                end = min(end, piece_len)
            end = max(end, starts[m] + MIN_DUR)
        out.append({"measure": m, "start": round(starts[m], 4), "end": round(end, 4)})
    return out


def assign_flag_keys(flags: list[dict]) -> None:
    """
    Stamp a stable `flag_key` on each flag, in place.

    `flag_annotations` was keyed on flag_index — the flag's POSITION in the
    array. Re-running an analysis reorders flags, so every annotation then
    pointed at a different flag than the teacher looked at, silently corrupting
    the only ground truth this project has.

    Dedup guarantees one flag per (measure, type), so "type:measure" identifies
    a flag by what it SAYS rather than where it sits. The relabel pass can move
    a flag's measure after dedup, which can collide two same-type flags onto one
    key, so collisions take a suffix in array order.
    """
    seen: dict[str, int] = {}
    for f in flags:
        base = f"{f.get('type', 'issue')}:{f.get('measure', '?')}"
        n = seen.get(base, 0) + 1
        seen[base] = n
        f["flag_key"] = base if n == 1 else f"{base}#{n}"


def compare_and_coach_claude(
    score: dict, aligned: list[dict], alignment_ranges: list[dict],
    tempo: dict, piece_title: str, composer: str, instrument: str,
    gemini_assessment: dict, anthropic_api_key: str,
    user_note: str = "",
    video_duration: float = 0.0,
    start_measure: int = 1,
    beat_times: list | None = None,
    beats_per_measure: int | None = None,
    end_measure: int | None = None,
    dtw_verified: bool = False,
    declared_bpm: float | None = None,
    unreliable_measures: list[int] | None = None,
    budget: "PaidCallBudget | None" = None,
) -> list[dict]:
    # Reset before ANY early return can execute (there are three below). Modal
    # reuses warm containers across invocations, so without this reset an early
    # return would leave the PREVIOUS take's evidence bundle in the global and
    # the webhook would post one student's measurements as another's. Same
    # convention as _note_transposition_debug resetting _LAST_TRANSPOSE_DEBUG
    # at entry.
    global _LAST_EVIDENCE
    _LAST_EVIDENCE = {}

    # Measures assess_quality already flagged as having an implausible aligned
    # span (_find_alignment_anomalies) -- their time->measure mapping itself is
    # suspect, so a flag landing on exactly one of these should not claim the
    # same precise single-measure confidence as every other flag. Hedged at
    # emission (below), not by dropping the flag: the observation may still be
    # real, only its location is uncertain.
    _unreliable_measure_set = set(unreliable_measures or [])

    # D1: measures the score reader could not read reliably. Computed here —
    # the earliest point in the function — and published to the module-level
    # channel immediately, before any of the early returns below can fire, so
    # the caller learns which measures were unresolved even on a call that
    # produces no flags at all. `flatten_score_notes` (DTW's note input) is
    # deliberately NOT filtered on this set: the student still played those
    # bars, and dropping them from DTW's input would stretch the remaining
    # notes across audio that still contains them, corrupting alignment of
    # the trusted measures too. Suppression happens below, at flag emission.
    global _LAST_SKIPPED_UNRESOLVED_MEASURES
    unresolved_measures: set[int] = {
        int(m["number"]) for m in score.get("measures", [])
        if m.get("unresolved") and m.get("number") is not None
    }
    _LAST_SKIPPED_UNRESOLVED_MEASURES = sorted(unresolved_measures)

    import anthropic as ac, re
    # Switched from claude-sonnet-5 2026-11-29 ("MEDIANT — Optimize the
    # Actual Cost of Performance Analysis"): this call already hands Claude
    # every musical fact pre-computed (type/location/"observed" per issue)
    # and asks only for a tightly-bounded title+body per issue -- closer to
    # templated writing than open-ended reasoning, which is exactly the
    # shape a cheaper model should handle well. Validated with a bounded,
    # explicitly-approved real comparison (not assumed): the identical
    # prompt, built from two real production takes' already-evidenced
    # facts, sent once each to Haiku and compared against the REAL Sonnet
    # output already shipped for those same facts. Haiku was MORE
    # compliant with this prompt's own rules on every axis checked (no
    # hedging language despite "state as fact"; stayed within the 40-word
    # body limit where Sonnet's real output averaged 70-86 words; correct
    # "Sharp"/"Flat"-opening intonation titles where Sonnet's real titles
    # put a forbidden cents number in 13/13 intonation flags instead;
    # far fewer notation terms asserted that weren't in "observed") while
    # costing ~40-45x less on those two real cases. See
    # CLAUDE_HAIKU_5_5_INPUT_PER_TOKEN's own comment for the cost figures.
    CLAUDE_MODEL = "claude-haiku-5-5"
    allowed_types = {
        "intonation", "timing", "rhythm", "articulation", "dynamics",
        "voicing", "phrasing", "tone", "error", "posture", "technique",
    }
    # D1's owner-decided split of `allowed_types` (== TYPE_LABEL's keys,
    # below): these three are audio/video-only observations that do not
    # depend on the transcription being correct, so they are never
    # suppressed for an unresolved measure. Everything else compares the
    # performance against the transcription and IS suppressed — including
    # "voicing", which the owner's split did not name explicitly; treated as
    # score-dependent here, fail-safe, since it compares notes against the
    # score exactly like "error"/"intonation" do.
    NON_SCORE_DEPENDENT_TYPES = {"tone", "posture", "technique"}
    # Unfretted strings require tighter intonation; flag at 8¢ instead of 10¢
    is_string = any(x in instrument.lower() for x in ("violin", "viola", "cello", "double bass"))
    cents_flag_threshold = 8 if is_string else 10

    events_by_measure: dict[int, list] = {}
    for ev in aligned:
        events_by_measure.setdefault(ev["measure"], []).append(ev)

    valid_measures   = {m["number"] for m in score.get("measures", [])}
    score_measure_map = {m["number"]: m for m in score.get("measures", [])}

    # Collect all measure numbers Gemini flagged AND the earliest timestamp Gemini
    # gave for each measure. Gemini watches the whole video + reads the score, so its
    # "time" field is the most reliable clock anchor we have — we use it to build loop
    # ranges when CREPE alignment didn't cover that measure (the common case for
    # visual/PDF scores). Without this, flags collapse onto the few measures CREPE
    # aligned, and loops play a fraction of a second instead of the passage.
    gemini_flagged_nums: set[int] = set()
    gemini_measure_time: dict[int, float] = {}   # measure → earliest seconds seen
    for _cat in ("intonation_issues", "rhythm_issues", "wrong_notes_cracks", "dynamics_issues", "tone_issues"):
        for _item in gemini_assessment.get(_cat, []):
            if isinstance(_item, dict):
                try:
                    _m = int(_item["measure"])
                except (KeyError, ValueError, TypeError):
                    continue
                gemini_flagged_nums.add(_m)
                _t = parse_mmss_to_seconds(_item.get("time"))
                if _t is not None:
                    prev = gemini_measure_time.get(_m)
                    if prev is None or _t < prev:
                        gemini_measure_time[_m] = _t

    # Synthesize skeleton entries for Gemini-flagged measures not in the parsed score.
    # This handles the case where read_score_notes_claude only returned a partial parse
    # (e.g. the first 8 of 20 measures) — without this, the second-half feedback is lost.
    for _n in gemini_flagged_nums:
        if _n > 0 and _n not in score_measure_map:
            score_measure_map[_n] = {"number": _n, "notes": []}

    # played_measures = CREPE-covered measures ∪ ALL Gemini-flagged measures.
    # Do NOT intersect with valid_measures — the score parse may be incomplete.
    active_nums = (set(events_by_measure.keys()) | gemini_flagged_nums)
    played_measures = [score_measure_map[n] for n in sorted(active_nums) if n in score_measure_map]
    # Fallback: if score has measures but neither source found any, use all score measures
    if not played_measures and score_measure_map:
        played_measures = [score_measure_map[n] for n in sorted(score_measure_map)]

    if not played_measures and not gemini_assessment:
        return []
    range_map        = {r["measure"]: r for r in alignment_ranges}
    range_start_map  = {r["measure"]: r["start"] for r in alignment_ranges}
    bpm              = beats_per_measure_from_time_sig(score.get("time_signature"))

    # Estimate a typical measure duration (seconds) for building loop windows when
    # neither CREPE nor Gemini give an explicit range. Prefer the median of measured
    # CREPE ranges; fall back to a musically sane default.
    _rng_durs = sorted(
        max(0.3, r["end"] - r["start"]) for r in alignment_ranges if r["end"] > r["start"]
    )
    if _rng_durs:
        est_measure_sec = _rng_durs[len(_rng_durs) // 2]
    elif tempo.get("bpm") and bpm:
        est_measure_sec = (60.0 / max(30.0, float(tempo["bpm"]))) * bpm
    else:
        est_measure_sec = 2.5
    est_measure_sec = max(1.2, min(8.0, est_measure_sec))

    # Full measure span, used to place a flag proportionally along the recording when
    # we have no explicit time anchor at all.
    _span_nums = (
        set(valid_measures)
        | set(gemini_flagged_nums)
        | {r["measure"] for r in alignment_ranges}
        | set(events_by_measure.keys())
    )
    _span_nums = {n for n in _span_nums if isinstance(n, int) and n > 0}
    span_min = min(_span_nums) if _span_nums else 1
    span_max = max(_span_nums) if _span_nums else 1
    piece_len = video_duration if video_duration and video_duration > 0 else (
        max((r["end"] for r in alignment_ranges), default=0.0) or (len(_span_nums) * est_measure_sec)
    )

    # Bounds for mapping a timestamp → measure. The LOW end must be the true first
    # measure of the piece (1, or the parsed minimum) — NOT span_min, because when
    # Gemini mislabels every issue as the last measure, span_min would collapse to
    # that same number and defeat the spread. Assuming the piece starts at measure 1
    # lets us distribute issues across the whole recording by their real timestamps.
    measure_lo = min(valid_measures) if valid_measures else 1
    measure_hi = span_max
    if measure_hi <= measure_lo:
        measure_lo = 1
        measure_hi = max(span_max, len(score.get("measures", [])) or 1, 1)

    import bisect as _bisect

    # End-measure anchor for an EXACT two-point time->measure map, plus the time that
    # anchor corresponds to (the last playing moment — NOT the full duration, which may
    # include trailing silence). Both are set below.
    anchor_end: int | None = None
    anchor_time: float | None = None
    # Real detected beat onsets, RESCALED so the anchored last beat lands exactly on
    # anchor_time. Set once anchor_end/anchor_time are known (below). This is the most
    # accurate measure-boundary source available: raw beat_times reflect the performer's
    # ACTUAL tempo (rubato, a march that isn't perfectly metronomic) far better than a
    # straight-line or constant-tempo assumption — the rescale just removes whatever
    # drift a raw, uncorrected beat count would otherwise accumulate by the end.
    scaled_beat_times: list[float] | None = None

    # ── THE measure<->time map ─────────────────────────────────────────────
    # One timeline, built once, read by everything: flag labels, Loop windows,
    # posture placement, span merging. This replaced two ~70-line functions that
    # each walked the same seven-tier ladder (DTW ranges / scaled beats /
    # two-point map / uniform tempo / raw beats / ...) and resolved their tier
    # INDEPENDENTLY per call — so a flag could be labelled from the DTW tier
    # while its Loop window came from the beat-grid tier. Two models of where a
    # measure sits is what produced every "number doesn't match the clip" and
    # "loop doesn't stop at the right measure" report. The tier is now chosen
    # once, below, and turned into a single contiguous array.
    #
    # Built lazily: anchor_end is computed further down, and these closures are
    # only ever called after that point.
    _timeline_cache: dict = {}

    def _timeline() -> list[dict]:
        if "tl" in _timeline_cache:
            return _timeline_cache["tl"]
        bpm_grid = beats_per_measure if (beats_per_measure and beats_per_measure >= 1) else bpm
        bpm_grid = max(1, int(bpm_grid or 4))

        lo = int(start_measure)
        hi = int(anchor_end) if anchor_end and anchor_end > lo else None
        seen = [int(e["measure"]) for e in (aligned or []) if e.get("measure") is not None]
        seen += [int(r["measure"]) for r in (alignment_ranges or [])]
        if seen:
            lo = min(lo, min(seen))
            hi = max(hi or lo, max(seen))
        if hi is None:
            hi = lo
        hi = max(hi, lo)

        last_t = max([0.0] + [float(e["time_sec"]) for e in (aligned or []) if e.get("time_sec") is not None])

        # Where the MUSIC starts, which is not where the recording starts. Takes
        # open with the player settling, breathing, adjusting the stand — CREPE
        # emits low-periodicity events for that, and whichever measure they land
        # on absorbs the whole run-up, so the first measure was being labelled
        # over the seconds before a note was played. Require a confident event
        # that is followed by another within two seconds, so an isolated key
        # click or breath cannot open the piece.
        # Require DENSITY, not just a neighbour: the first confident event that has
        # at least three confident events within the following two seconds. A
        # phrase begins with several notes in quick succession; a key click or a
        # stand knock does not. (Merely "followed by another within 2s" was not
        # enough — an isolated click 1.6s before the real entry still qualified
        # and opened the piece early.)
        # Cross-reference against the NOTE COMPARISON first. An event that DTW
        # matched to a score note is, by definition, the player playing the
        # piece — far stronger evidence of "the music started here" than
        # loudness or periodicity, which a breath or a key click also satisfy.
        # The density rule below is the fallback for when DTW has nothing.
        music_t0 = None
        _matched = sorted(float(e["time_sec"]) for e in (aligned or [])
                          if e.get("time_sec") is not None
                          and e.get("score_idx") is not None
                          and e.get("confidence", 0) >= 50)
        # DTW will happily match a stray click to a score note, so being matched
        # is necessary but not sufficient — the note also has to sit in a cluster
        # of other matched notes. A phrase arrives together; a knock does not.
        # (A test caught this: noise 2.4s before the entry was matched, and on
        # its own it opened the piece there.)
        for _i, _t in enumerate(_matched):
            if sum(1 for _u in _matched[_i:] if _u - _t <= 2.0) >= 3:
                music_t0 = _t
                break
        if music_t0 is not None:
            print(f"[measure_timeline] music starts at the first note matched to "
                  f"the score: {music_t0:.2f}s")

        if music_t0 is None:
            _conf = sorted(float(e["time_sec"]) for e in (aligned or [])
                           if e.get("time_sec") is not None and e.get("confidence", 0) >= 50)
            for _i, _t in enumerate(_conf):
                _near = sum(1 for _u in _conf[_i:] if _u - _t <= 2.0)
                if _near >= 3:
                    music_t0 = _t
                    break
            if music_t0 is None and _conf:
                music_t0 = _conf[0]

        # Tier choice happens HERE and only here.
        anchors: dict[int, float] = {}
        tier = "uniform"
        if dtw_verified and aligned:
            for e in aligned:
                m, t = e.get("measure"), e.get("time_sec")
                if m is None or t is None:
                    continue
                # Ignore anything before the music actually starts, so the run-up
                # is not folded into the first measure.
                if music_t0 is not None and float(t) < music_t0 - 0.05:
                    continue
                # A measure begins at its first real NOTE. Anchoring on any event
                # lets a low-periodicity blip (breath, key noise, stand knock)
                # inside the bar pull its start earlier than anything audible.
                if e.get("confidence", 0) < 50:
                    continue
                m = int(m)
                if m not in anchors or t < anchors[m]:
                    anchors[m] = float(t)
            if len(anchors) < 2:      # nothing confident — fall back to any event
                for e in aligned:
                    m, t = e.get("measure"), e.get("time_sec")
                    if m is None or t is None:
                        continue
                    if music_t0 is not None and float(t) < music_t0 - 0.05:
                        continue
                    m = int(m)
                    if m not in anchors or t < anchors[m]:
                        anchors[m] = float(t)
            tier = "dtw_onsets"
        if len(anchors) < 2 and alignment_ranges:
            anchors = {int(r["measure"]): float(r["start"]) for r in alignment_ranges}
            tier = "alignment_ranges"
        if len(anchors) < 2 and scaled_beat_times and len(scaled_beat_times) >= 2:
            anchors = {}
            for m in range(lo, hi + 1):
                idx = (m - lo) * bpm_grid
                if 0 <= idx < len(scaled_beat_times):
                    anchors[m] = float(scaled_beat_times[idx])
            tier = "scaled_beats"
        if len(anchors) < 2 and anchor_end and anchor_time and anchor_end > lo and anchor_time > 0:
            anchors = {lo: 0.0, int(anchor_end): float(anchor_time)}
            tier = "two_point"

        spm = None
        if len(anchors) >= 2:
            ks = sorted(anchors)
            spread_m, spread_t = ks[-1] - ks[0], anchors[ks[-1]] - anchors[ks[0]]
            if spread_m > 0 and spread_t > 0:
                spm = spread_t / spread_m
        if not spm or spm <= 0.05:
            _bpm_hint = 0.0
            try:
                _bpm_hint = float((tempo or {}).get("bpm") or 0.0)
            except (TypeError, ValueError):
                _bpm_hint = 0.0
            spm = (60.0 / _bpm_hint * bpm_grid) if _bpm_hint > 20 else 2.0

        tl = build_measure_timeline(lo, hi, anchors, spm,
                                    last_event_time=last_t, piece_len=piece_len)

        # Sanity gate. Anchors are only as good as the alignment behind them, and
        # the alignment is only as good as the score read. A bad read (wrong
        # measure count, hallucinated numbering) makes DTW dump most of the audio
        # onto one measure, and the timeline faithfully renders that as a single
        # measure spanning half the recording — a real take shipped m.20 running
        # 2.0s-19.3s while every other measure was ~1s. That is never musically
        # real, and it is better to fall back to an even distribution than to show
        # a Loop that plays seventeen seconds of music labelled as one bar.
        durs = sorted(r["end"] - r["start"] for r in tl)
        if len(durs) >= 4:
            med = durs[len(durs) // 2]
            worst = durs[-1]
            if med > 0 and worst > med * 4.0:
                print(f"[measure_timeline] REJECTED tier={tier}: measure spans "
                      f"range {durs[0]:.2f}-{worst:.2f}s against a median of "
                      f"{med:.2f}s — alignment is untrustworthy (usually a bad "
                      f"score read). Falling back to an even distribution.")
                # Spread the measures over the part of the recording that has
                # MUSIC in it. Starting at 0 put the whole run-up inside the first
                # measure — the loop for m.20 opened on the player still getting
                # ready, which is exactly what this fallback is supposed to avoid.
                t_begin = music_t0 if music_t0 is not None else 0.0
                n_meas = max(1, hi - lo + 1)
                step = max(0.25, (max(last_t, t_begin + spm) - t_begin) / n_meas)
                even = {m: t_begin + (m - lo) * step for m in range(lo, hi + 1)}
                tl = build_measure_timeline(lo, hi, even, step,
                                            last_event_time=last_t, piece_len=piece_len)
                tier += "+rejected_uneven"

        # Final floor: whatever tier produced this, no measure may begin before
        # the first note was played.
        if music_t0 is not None and tl and tl[0]["start"] < music_t0 - 0.05:
            shift = music_t0 - tl[0]["start"]
            for r in tl:
                r["start"] = round(r["start"] + shift, 4)
                r["end"] = round(r["end"] + shift, 4)
            print(f"[measure_timeline] shifted +{shift:.2f}s so m.{tl[0]['measure']} "
                  f"starts on the first note ({music_t0:.2f}s), not the run-up")

        print(f"[measure_timeline] tier={tier} m.{lo}-{hi} ({len(tl)} measures) "
              f"spm={spm:.2f}s anchors={len(anchors)} music_t0="
              f"{('%.2f' % music_t0) if music_t0 is not None else 'n/a'}")
        _timeline_cache["tl"] = tl
        _timeline_cache["idx"] = {r["measure"]: r for r in tl}
        return tl

    def measure_from_notes(tsec: float | None) -> int | None:
        """
        Which measure a moment belongs to, decided by the NOTES rather than by
        elapsed time: snap to the nearest event DTW matched against the score's
        pitch sequence, and take that note's measure.

        Time lookup answers "what should be sounding now if the tempo held";
        this answers "which written note was actually sounding", which is what a
        teacher means by "the issue is in bar 24". They agree in steady playing
        and diverge exactly where it matters — after a hesitation, a dropped
        note, or any rubato. Falls back to the timeline when there is no note
        correspondence (no score DTW, or a moment with no detected pitch).
        """
        if tsec is None or not aligned:
            return None
        best, best_d = None, None
        for e in aligned:
            t, m = e.get("time_sec"), e.get("measure")
            if t is None or m is None or e.get("confidence", 100) < 25:
                continue
            d = abs(float(t) - float(tsec))
            if best_d is None or d < best_d:
                best, best_d = int(m), d
        # Only trust the snap when a real note is nearby; past that the nearest
        # note says nothing useful about this moment.
        if best is not None and best_d is not None and best_d <= 1.5:
            return best
        return None

    def time_to_measure(tsec: float | None) -> int | None:
        """Recording time -> measure number. Reads the canonical timeline."""
        if tsec is None:
            return None
        tl = _timeline()
        if not tl:
            return None
        if tsec < tl[0]["start"]:
            return tl[0]["measure"]
        for r in tl:
            if r["start"] <= tsec < r["end"]:
                return r["measure"]
        return tl[-1]["measure"]

    def measure_to_time_range(m0: int, m1: int | None = None) -> tuple[float, float]:
        """
        Measure(s) -> [start, end) window. The exact inverse of time_to_measure by
        construction: same array, no parallel tier ladder to keep in sync.

        The end is the NEXT measure's start, so a Loop plays the labelled measure
        through its final note instead of stopping on that note's onset — which is
        what made loops cut off early.
        """
        tl = _timeline()
        if not tl:
            return (0.0, 0.0)
        idx = _timeline_cache["idx"]
        # Clamp into the timeline instead of falling back to tl[0]. A measure that
        # is not in the timeline (Gemini's own printed number, or one parsed out
        # of free text) used to silently resolve to the FIRST measure, so the Loop
        # played bar one while the flag said bar thirty. Clamping keeps the window
        # adjacent to what was asked for, and the invariant pass below then
        # relabels the flag to whatever actually plays.
        lo_m, hi_m = tl[0]["measure"], tl[-1]["measure"]
        a = idx.get(min(max(int(m0), lo_m), hi_m)) or tl[0]
        b = idx.get(min(max(int(m1), lo_m), hi_m)) if m1 else None
        t0, t1 = a["start"], (b or a)["end"]
        if t1 <= t0:
            t1 = a["end"]
        # Shave a hair off each edge so a loop does not audibly clip the first note
        # of the following measure. Skipped for the very first measure (nothing
        # before it to bleed in) and whenever it would collapse a short window.
        spb = (t1 - t0) / max(1, bpm)
        margin = min(0.25, spb * 0.15)
        s_adj = t0 + (margin if int(m0) > int(tl[0]["measure"]) else 0.0)
        e_adj = t1 - margin
        if e_adj - s_adj < 0.5:
            return (t0, t1)
        return (s_adj, e_adj)

    evidence_candidates: list[str] = []
    for m in played_measures:
        events  = sorted(events_by_measure.get(m["number"], []), key=lambda e: e["time_sec"])
        r       = range_map.get(m["number"])
        m_start = r["start"] if r else (events[0]["time_sec"] if events else 0)
        m_dur   = max(0.5, r["end"] - r["start"]) if r else 4.0
        spb     = m_dur / max(1, bpm)
        for ev in events:
            cents = ev.get("cents_offset")
            if cents is not None and abs(cents) >= cents_flag_threshold and ev.get("confidence", 100) >= 50 and ev.get("cents_spread", 0) <= 35:
                beat = max(1, round((ev["time_sec"] - m_start) / spb + 1, 2))
                sign = "+" if cents > 0 else ""
                evidence_candidates.append(
                    f"intonation | measure {m['number']} beat {beat} | {'/'.join(ev['pitches'])} is {sign}{cents}¢ at {ev['time_sec']:.2f}s"
                )
        gaps = [events[i+1]["time_sec"] - events[i]["time_sec"] for i in range(len(events) - 1)]
        if len(gaps) >= 4:
            # Local name was `median`, which SHADOWED the module-level median()
            # helper for the rest of this function.
            gap_median = median(gaps) or 0.0
            for i, gap in enumerate(gaps):
                if gap_median > 0 and gap > gap_median * 2.2 and gap > 0.8:
                    beat = max(1, round((events[i]["time_sec"] - m_start) / spb + 1, 2))
                    evidence_candidates.append(
                        f"timing | measure {m['number']} near beat {beat} | {gap:.2f}s gap after {'/'.join(events[i]['pitches'])} at {events[i]['time_sec']:.2f}s"
                    )
    # `evidence_candidates` is consumed in full further down (Tier B corroboration
    # and the timing/intonation confirmation sets). It used to also be ranked by
    # magnitude into a `strongest` shortlist, but that list only ever fed the
    # evidence bail-out that has since been removed — nothing read it — so the
    # ranking has gone with it rather than being left as work done for nothing.

    # Add direct CREPE-vs-score wrong note candidates
    wrong_note_candidates = find_wrong_note_candidates(aligned, score, instrument)
    crack_candidates      = find_crack_candidates(aligned)
    dynamics_report       = analyze_dynamics_vs_score(aligned, score)

    # Objective timing must be computed BEFORE the no-evidence guard below and
    # counted as evidence in its own right. A performance that is in tune, on the
    # right notes, and that Gemini had no comment on can still be rhythmically
    # wrong — that used to return zero flags here, which is exactly the "nothing
    # on timing" gap this analysis exists to close.
    timing_report = None
    if score.get("measures") and any(ev.get("score_idx") is not None for ev in aligned):
        try:
            # Feed it only the MUSIC. Events picked up while the player was still
            # getting ready sit before the first note but still get matched to a
            # score note, so the tempo fit starts the piece early and the opening
            # downbeat is then reported as a "late arrival" — it was late relative
            # to the run-up, not to the playing. _timeline() already works out
            # where the music starts; reuse that single definition rather than
            # inventing a second one here.
            _tl = _timeline()
            _music_start = _tl[0]["start"] if _tl else None
            _musical = [
                ev for ev in aligned
                if _music_start is None or (ev.get("time_sec") is None
                                            or float(ev["time_sec"]) >= _music_start - 0.05)
            ]
            if len(_musical) < len(aligned):
                print(f"[compare_and_coach_claude] timing: ignoring "
                      f"{len(aligned) - len(_musical)} pre-music event(s) before "
                      f"{_music_start:.2f}s so the opening is not judged late")
            timing_report = analyze_timing_vs_score(_musical, score, bpm)
        except Exception as e:                      # never fail the whole analysis
            print(f"[compare_and_coach_claude] timing analysis error: {e}")
            timing_report = None

    # Playing through a written rest. This lives with the timing block rather
    # than beside the other detector calls above because it needs the CANONICAL
    # timeline to place a rest in seconds at all, and `_timeline()` is what
    # decides where the music starts — the same reason the timing fit is here.
    # Measures outside the timeline resolve to None and are skipped, which is
    # how rests the student never reached stay silent.
    rest_candidates: list[str] = []
    try:
        _rest_wins = collect_rest_windows(score, bpm)
        if _rest_wins:
            _tl_idx = {r["measure"]: r for r in _timeline()}
            def _span(m):
                r = _tl_idx.get(int(m))
                return (r["start"], r["end"]) if r else None
            rest_candidates = find_rest_violations(aligned, _rest_wins, _span, bpm)
            if rest_candidates:
                print(f"[compare_and_coach_claude] {len(rest_candidates)} "
                      f"rest violation(s)")
    except Exception as e:                # never fail an analysis over a detector
        print(f"[compare_and_coach_claude] rest detection error: {e}")

    # `crepe_has_data` and `has_gemini_data` used to live here to feed the early
    # bail-out. They are gone with it — leaving them would be a standing
    # invitation to wire a new short-circuit back up to a hand-written list.
    # NOTE: there is deliberately no early "do we have any evidence?" bail-out
    # here. There used to be, and it listed its sources by hand — so every new
    # detector had to be remembered in two places, and a take whose ONLY problem
    # was a newly added detector returned nothing, because the function exited
    # before the section that would have reported it. Cracks and dynamics were
    # both silently swallowed that way.
    #
    # The authoritative check is `if not canonical` further down: it runs AFTER
    # every section has had its say, so it asks what was actually found rather
    # than what someone remembered to list. Nothing between here and there costs
    # an API call, so the short-circuit bought nothing anyway. Do not reintroduce
    # it — add detectors, and the check below picks them up for free.

    # If alignment produced no ranges, synthesize from actual event timestamps.
    # Previously used hardcoded start=0 end=30 for every measure, making all Loop
    # buttons play the same 30-second clip regardless of which measure was flagged.
    if not alignment_ranges and played_measures:
        fallback_ranges = []
        total_evs = sorted(aligned, key=lambda e: e["time_sec"]) if aligned else []
        duration_hint = (total_evs[-1]["time_sec"] + 2.0) if total_evs else 30.0
        sec_per_measure = duration_hint / max(len(played_measures), 1)
        for i, m in enumerate(played_measures):
            evs = sorted(events_by_measure.get(m["number"], []), key=lambda e: e["time_sec"])
            if evs:
                start = evs[0]["time_sec"]
                end   = evs[-1].get("end_sec", evs[-1]["time_sec"] + sec_per_measure)
            else:
                start = i * sec_per_measure
                end   = start + sec_per_measure
            fallback_ranges.append({"measure": m["number"], "start": start, "end": max(end, start + 0.5)})
        alignment_ranges = fallback_ranges
        # Refresh the range lookups so resolve_loop_range (called later) can use these.
        range_map.clear()
        range_map.update({r["measure"]: r for r in alignment_ranges})
        range_start_map.clear()
        range_start_map.update({r["measure"]: r["start"] for r in alignment_ranges})

    # valid_list = every measure Claude is allowed to flag. It must cover everything
    # we actually show Claude (played_measures) plus every measure Gemini flagged and
    # every aligned measure — otherwise Claude's flag is silently dropped at validation
    # and whole sections of the piece disappear from the report.
    valid_list_set: set[int] = set(r["measure"] for r in alignment_ranges)
    valid_list_set |= {m["number"] for m in played_measures}
    valid_list_set |= set(gemini_flagged_nums)
    if not valid_list_set and score.get("measures"):
        valid_list_set = {m["number"] for m in score["measures"]}
    gemini_measures = set(gemini_flagged_nums)
    valid_list = sorted(n for n in valid_list_set if isinstance(n, int) and n > 0)

    # ── Gemini-first canonical issue set ──────────────────────────────────
    # Gemini watched the full video AND read the score, so it is the PRIMARY author
    # of flags for note errors, timing, dynamics, tone, posture, and technique. CREPE
    # owns intonation (precise cents) and corroborates note/timing issues. Claude is
    # used ONLY to write the coaching text for this fixed list — it can no longer drop
    # issues, which is exactly what previously capped coverage at a handful of flags.

    # CREPE corroboration sets (which measures the signal independently supports)
    timing_conf_measures: set[int] = set()
    timing_gap_ms: dict[int, float] = {}
    for cand in evidence_candidates:
        if cand.startswith("timing |"):
            mm = re.search(r'measure (\d+)', cand)
            gm = re.search(r'(\d+\.\d+)s gap', cand)
            if mm:
                _m = int(mm.group(1))
                timing_conf_measures.add(_m)
                if gm:
                    timing_gap_ms[_m] = round(float(gm.group(1)) * 1000, 1)
    # Gemini's rhythm observations were corroborated only by measures that
    # already produced a full timing FLAG. But CREPE's timing findings are
    # deliberately conservative (a measure must clear the placement threshold,
    # or drift, or a duration ratio), so an audible unevenness that sits under
    # those bars had nothing to confirm it — and unconfirmed issues are dropped
    # outright, so the observation vanished rather than being reported.
    #
    # Corroborate against the raw note residuals instead: if the notes in that
    # measure are measurably uneven at all, Gemini saying so is confirmed.
    # timing_report is None whenever the score-DTW path did not run at all (a
    # failed score read, or too few matched onsets). Guarding on `.get` alone
    # crashed the whole analysis there — found by running the no-score path.
    #
    # The first version of this took ANY single note in the bar whose raw
    # residual exceeded 55 ms. Three things were wrong with that, and together
    # they made the corroboration gate a pass-through — it confirmed very nearly
    # any rhythm claim Gemini cared to make:
    #
    #   1. 55 ms is below this pipeline's own measurement noise. Onsets come off
    #      a 23 ms librosa grid, are deduped at 50 ms, and the candidate list is
    #      padded with synthetic probes every 350 ms inside sustained notes.
    #   2. It was a max over the bar, so one bad onset spoke for every note.
    #   3. `residual_ms` is stored UN-de-trended, and the grid is anchored so the
    #      first note's residual is zero by construction — any error in that one
    #      onset is added to every residual in the piece as a constant, lifting
    #      the whole take past the threshold at once.
    #
    # Gemini's rhythm category covers two different claims, and one statistic
    # cannot corroborate both:
    #
    #   "this bar sits behind the beat" -> the whole bar is displaced, so the
    #                                      bar's MEDIAN deviation is large.
    #   "the eighths are uneven"        -> alternate notes are displaced, so the
    #                                      median is washed out. A real swung bar
    #                                      measures [0, 75, 0, 75]: median 37.5,
    #                                      but every consecutive pair JUMPS 75.
    #
    # Take either, both against the same floor, so neither is a way in for noise.
    if isinstance(timing_report, dict) and timing_report.get("ok") is not False:
        _rows = timing_report.get("notes") or []
        _spb  = float(timing_report.get("spb") or 0.5)
        # De-trend exactly as the placement check does: a constant offset across
        # the whole take is a grid artefact, not something the player did.
        _centre = median([float(r.get("residual_ms") or 0.0) for r in _rows]) or 0.0
        _by_meas: dict[int, list[float]] = {}
        for _row in _rows:
            try:
                _m = int(_row["measure"])
            except (KeyError, TypeError, ValueError):
                continue
            _by_meas.setdefault(_m, []).append(
                float(_row.get("residual_ms") or 0.0) - _centre)
        _floor = max(_TIMING_RHYTHM_CONF_MS, _TIMING_RHYTHM_CONF_FRAC * _spb * 1000.0)
        for _m, _devs in _by_meas.items():
            if len(_devs) < 2:
                continue
            _offset = abs(median([abs(d) for d in _devs]) or 0.0)
            _rough  = median([abs(_devs[i] - _devs[i - 1])
                              for i in range(1, len(_devs))]) or 0.0
            if max(_offset, _rough) >= _floor:
                timing_conf_measures.add(_m)

    wrongnote_conf_measures: set[int] = set()
    for cand in wrong_note_candidates:
        mm = re.search(r'measure (\d+)', cand)
        if mm:
            wrongnote_conf_measures.add(int(mm.group(1)))
    # Dynamics was Tier A (Gemini believed unconditionally) purely because there
    # was nothing to check it against. Now there is.
    dynamics_conf_measures: set[int] = set()
    if isinstance(dynamics_report, dict) and dynamics_report.get("ok"):
        if dynamics_report.get("contrast"):
            dynamics_conf_measures.update(dynamics_report["contrast"]["measures"])
        for inv in dynamics_report.get("inverted") or []:
            dynamics_conf_measures.update(inv["measures"])

    crack_conf_measures: set[int] = set()
    for cand in crack_candidates:
        mm = re.search(r'measure (\d+)', cand)
        if mm:
            crack_conf_measures.add(int(mm.group(1)))

    canonical: list[dict] = []

    _ORD_NAMES = {1: "first", 2: "second", 3: "third", 4: "fourth", 5: "fifth",
                  6: "sixth", 7: "seventh", 8: "eighth", 9: "ninth", 10: "tenth"}

    def _note_index_in_measure(measure: int | None, tsec: float | None) -> int | None:
        """Which note of the measure sounds at `tsec`, 1-based, from the DTW match."""
        if measure is None or tsec is None:
            return None
        seen: set = set()
        ordered: list[tuple[float, int]] = []
        for ev in sorted((e for e in aligned
                          if e.get("measure") == measure
                          and e.get("time_sec") is not None
                          and e.get("score_idx") is not None),
                         key=lambda e: e["time_sec"]):
            si = ev["score_idx"]
            if si in seen:
                continue          # DTW is many-to-one; one entry per score note
            seen.add(si)
            ordered.append((float(ev["time_sec"]), si))
        if not ordered:
            return None
        best = min(range(len(ordered)), key=lambda i: abs(ordered[i][0] - tsec))
        if abs(ordered[best][0] - tsec) > 1.0:
            return None           # nothing close enough to be sure
        return best + 1

    def _canonicalize_note_ordinals(text: str, measure: int | None,
                                    tsec: float | None) -> str:
        """
        Correct "on the first note" when the timestamp says it was the third.

        Gemini counts notes by eye and gets it wrong; the DTW match plus the
        verified timestamp know which note actually sounded there. Reported as
        "a reed crack on the first note" when it happened on the third or
        fourth. Only rewrites when a note can be identified confidently.
        """
        idx = _note_index_in_measure(measure, tsec)
        name = _ORD_NAMES.get(idx or 0)
        if not name:
            return text
        return re.sub(
            r'\b(first|second|third|fourth|fifth|sixth|seventh|eighth|ninth|tenth)'
            r'(\s+(?:\w+\s+){0,2}?(?:note|entry|attack|pitch))\b',
            lambda m: name + m.group(2), text, flags=re.I)

    def _canonicalize_measure_refs(text: str, m0: int, m1: int | None) -> str:
        """
        Gemini's free-text description sometimes cites ITS OWN (unreliable) measure
        number — which can differ from the corrected canonical measure derived from
        the timestamp. Left alone, Claude's coaching text picks up Gemini's wrong
        number from the "observed" text it's shown, so a flag could be labeled
        "m.25" while its own body talks about "measure 28". Rewrite every measure
        reference in the text to the canonical measure(s) so the label and the
        coaching text can never disagree — this is a no-op for text that already
        cites the right number (e.g. our own CREPE-generated strings).
        """
        range_label  = f"measures {m0}-{m1}" if m1 else f"measure {m0}"
        single_label = f"measure {m0}"
        text = re.sub(
            r'\b(?:measures|mm\.?)\s*\d+\s*(?:-|–|—|to|through)\s*\d+\b',
            range_label, text, flags=re.IGNORECASE,
        )
        text = re.sub(
            r'\b(?:measure|m\.)\s*\d+\b',
            single_label, text, flags=re.IGNORECASE,
        )
        return text

    def _add(measure, ftype, observed, time_sec, confirmed,
             cents=None, timing=None, is_global=False,
             measure_end=None, time_end_sec=None, direction=None, priority=0,
             rule=None, measured=None):
        observed = str(observed or "").strip()
        if not observed or "not visible" in observed.lower():
            return
        m0 = int(measure)
        m1 = int(measure_end) if isinstance(measure_end, (int, float)) and measure_end > m0 else None
        observed = _canonicalize_measure_refs(observed, m0, m1)
        observed = _canonicalize_note_ordinals(observed, m0, time_sec)
        canonical.append({
            "measure":      m0,
            "measure_end":  m1,
            "type":         ftype,
            "observed":     observed,
            "time_sec":     time_sec,
            "time_end_sec": time_end_sec,
            "confirmed":    bool(confirmed),
            "cents":        cents,
            "timing":       timing,
            "global":       is_global,
            "direction":    direction,   # "sharp"/"flat" for intonation; else None
            # Which sub-detector actually produced this issue and the number it
            # measured, stamped here at the source rather than reconstructed
            # later — several timing sub-types share type="timing" and only one
            # survives (measure, type) dedup, so reconstruction from the report
            # dict alone cannot tell which one won. Evidence-only: not shown to
            # the student, read by evidence.py.
            "rule":         rule,
            "measured":     measured,
            # Dedup tie-break only (see the sort below); not part of the output.
            "_priority":    priority,
        })

    # 1. Gemini-authored issues (note errors, timing, dynamics, tone) — one flag each.
    GEMINI_DIRECT = [
        ("wrong_notes_cracks", "error"),
        ("rhythm_issues",      "timing"),
        ("dynamics_issues",    "dynamics"),
        ("tone_issues",        "tone"),
    ]
    # First pass: collect Gemini's direct issues so we can detect + repair a
    # degenerate response (every issue stamped with the same measure/timestamp).
    gemini_items: list = []   # (ftype, gm_measure, tsec, desc, gm_measure_end, tsec_end)
    for cat, ftype in GEMINI_DIRECT:
        for item in gemini_assessment.get(cat, []):
            if not isinstance(item, dict):
                continue
            desc = str(item.get("description") or "").strip()
            if not desc or "not visible" in desc.lower():
                continue
            gemini_items.append((
                ftype,
                _safe_measure_int(item.get("measure")),
                parse_mmss_to_seconds(item.get("time")),
                desc,
                _safe_measure_int(item.get("measure_end")),
                parse_mmss_to_seconds(item.get("time_end")),
            ))

    # Safety net for the recording start offset. The student began at measure
    # start_measure, so no issue can be below it. If Gemini ignored that (it read the
    # measure numbers off the top of the page instead of where the recording begins),
    # its measures come out uniformly too low. Detect that (min reported measure below
    # start) and shift ALL Gemini measures up by the offset so they anchor to the real
    # start — Gemini's relative spacing is usually right, only its base is wrong.
    if start_measure > 1:
        gm_nums = [it[1] for it in gemini_items if it[1] is not None and it[1] > 0]
        if gm_nums:
            gm_min = min(gm_nums)
            if gm_min < start_measure:
                offset = start_measure - gm_min
                print(f"[compare_and_coach_claude] Gemini measures start at {gm_min} but "
                      f"recording starts at {start_measure} — shifting all by +{offset}")
                gemini_items = [
                    (ft,
                     (gm + offset if gm is not None else None),
                     ts, d,
                     (gme + offset if gme is not None else None),
                     te)
                    for (ft, gm, ts, d, gme, te) in gemini_items
                ]

    # Rescale Gemini timestamps if its clock overran the real recording. Gemini
    # sometimes reports times past the actual end (its internal sense of tempo drifts),
    # which would push late issues + passages past the end of the video where they get
    # clamped to a broken 2s sliver. If the max timestamp exceeds the true duration,
    # map Gemini's whole timeline proportionally back onto the real recording.
    if piece_len and piece_len > 0:
        all_ts = [t for it in gemini_items for t in (it[2], it[5]) if t is not None]
        max_ts = max(all_ts) if all_ts else 0.0
        if max_ts > piece_len * 1.05:
            scale = piece_len / max_ts
            print(f"[compare_and_coach_claude] Gemini timeline overran ({max_ts:.0f}s > "
                  f"{piece_len:.0f}s) — rescaling timestamps by {scale:.3f}")
            gemini_items = [
                (ft, gm,
                 (ts * scale if ts is not None else None), d, gme,
                 (te * scale if te is not None else None))
                for (ft, gm, ts, d, gme, te) in gemini_items
            ]

    distinct_ts = {it[2] for it in gemini_items if it[2] is not None}
    distinct_gm = {it[1] for it in gemini_items if it[1]}
    print(f"[compare_and_coach_claude] Gemini raw: {len(gemini_items)} issues, "
          f"{len(distinct_gm)} distinct measures {sorted(distinct_gm)}, "
          f"{len(distinct_ts)} distinct timestamps")

    # Set the end-measure anchor used by time_to_measure for exact two-point mapping.
    # We compute TWO independent estimates of the last played measure and reconcile them
    # with the user's stated end_measure so a small typing slip (e.g. 23 instead of 24)
    # can be caught and corrected:
    #   • grid_end   — from the beat grid at the last playing moment (reliable over a
    #                  short span; drifts over long ones).
    #   • gemini_end — from Gemini's RELATIVE span. Its absolute numbers may be offset,
    #                  but the gap between its first and last reported measure matches
    #                  the true number of measures played.
    _bpm_grid = beats_per_measure if (beats_per_measure and beats_per_measure >= 1) else bpm
    _last_play_t = 0.0
    for _it in gemini_items:
        for _t in (_it[2], _it[5]):
            if _t is not None:
                _last_play_t = max(_last_play_t, _t)
    if aligned:
        _last_play_t = max([_last_play_t] + [(_e.get("time_sec") or 0.0) for _e in aligned])
    # Anchor the end of the two-point map to the last playing moment so the final note
    # lands exactly on anchor_end (trailing silence in the recording is ignored).
    if _last_play_t > 0:
        anchor_time = _last_play_t
    grid_end_est = None
    if beat_times and len(beat_times) >= 2 and _bpm_grid >= 1 and _last_play_t > 0:
        _idx = _bisect.bisect_right(beat_times, _last_play_t) - 1
        if _idx < 0:
            _idx = 0
        grid_end_est = start_measure + _idx // _bpm_grid
    _gm_vals = [it[1] for it in gemini_items if it[1]] + [it[4] for it in gemini_items if it[4]]
    gemini_end_est = None
    if _gm_vals and (max(_gm_vals) - min(_gm_vals)) >= 2:
        gemini_end_est = start_measure + (max(_gm_vals) - min(_gm_vals))

    # The score itself is the most reliable end estimate available: it literally
    # lists the measures. It was never consulted here, so the end of the piece was
    # inferred purely from the beat grid and Gemini's issue span — and BOTH only
    # ever reach as far as the last thing they happened to notice. Any measures
    # after that fell outside the two-point map and could not be flagged at all,
    # which is why reports stopped short of the end of the piece.
    score_end_est = None
    _score_measures = [m.get("number") for m in score.get("measures", []) if m.get("number")]
    if len(_score_measures) >= 2:
        score_end_est = int(max(_score_measures))

    if end_measure and end_measure > start_measure:
        anchor_end = int(end_measure)
        # Reactive correction: only override the user's value when BOTH independent
        # estimates agree with each other (within 1) and differ from the user's value by
        # a small amount (1-2 measures) — a genuine slip. Never override on a big
        # disagreement (that means an estimate is unreliable, e.g. beat-grid drift).
        _ests = [e for e in (grid_end_est, gemini_end_est) if e and e > start_measure]
        if len(_ests) == 2 and abs(_ests[0] - _ests[1]) <= 1:
            _agreed = int(round(sum(_ests) / 2))
            if 1 <= abs(_agreed - anchor_end) <= 2:
                print(f"[compare_and_coach_claude] user end_measure={anchor_end} looks off — "
                      f"beat grid ({grid_end_est}) and Gemini span ({gemini_end_est}) agree on "
                      f"~{_agreed}; correcting to {_agreed}")
                anchor_end = _agreed
        if anchor_end == int(end_measure):
            print(f"[compare_and_coach_claude] using user end_measure={anchor_end} — "
                  f"two-point map m.{start_measure}..m.{anchor_end}")
    else:
        # No user end — take the LARGEST estimate. Every one of these is really a
        # lower bound ("as far as I read / noticed / tracked"), so they all
        # under-shoot independently, and under-shooting is the failure that
        # silently drops the end of the piece. Over-shooting only adds empty
        # measures nobody flags, which is harmless. In particular the score's own
        # count can under-shoot when a truncated score read was salvaged, so it
        # must not be trusted on its own.
        _ests = [e for e in (score_end_est, gemini_end_est, grid_end_est)
                 if e and e > start_measure]
        if _ests:
            anchor_end = int(max(_ests))
            print(f"[compare_and_coach_claude] estimated end_measure={anchor_end} "
                  f"(score={score_end_est}, beat grid={grid_end_est}, Gemini span={gemini_end_est})")

    # Build scaled_beat_times: the real detected beat onsets, rescaled so the beat at
    # anchor_end lands exactly on anchor_time. A raw beat count alone drifts over a long
    # span (spurious beats in fast passages accumulate error), which is why earlier
    # tiers exist — but a raw count also THROWS AWAY the real tempo shape captured by
    # actual beat detection, which is what a uniform tempo/two-point model can never
    # capture (a march is not played by metronome). Anchoring the real beats removes
    # the drift while keeping that real shape, so mid-piece measure boundaries track
    # the performer's actual tempo instead of an idealized constant one.
    if beat_times and len(beat_times) >= 2 and _bpm_grid >= 1 and anchor_end and anchor_time and anchor_time > 0:
        _n = len(beat_times)
        _avg_beat = (beat_times[-1] - beat_times[0]) / max(1, _n - 1)
        _idx_end = (anchor_end - start_measure) * _bpm_grid
        _raw_end_t = beat_times[_idx_end] if 0 <= _idx_end < _n else beat_times[-1] + _avg_beat * (_idx_end - (_n - 1))
        if _raw_end_t and _raw_end_t > 0:
            _scale = anchor_time / _raw_end_t
            scaled_beat_times = [t * _scale for t in beat_times]
            print(f"[compare_and_coach_claude] using anchor-corrected real beat times "
                  f"(rescale factor {_scale:.3f}) as the primary measure-boundary source")

    # Measure numbers come from the BEAT GRID (time_to_measure), not Gemini's photo
    # reading — Gemini watches the video so its TIMESTAMP is reliable, but reading the
    # printed measure number off a phone photo is not (it drifts, offsets, misreads).
    # The beat grid is deterministic, monotonic, and anchored at the student's real
    # start_measure, so measures stay in sync with what was actually played.
    # We can map time->measure if we have either a tempo or detected beats.
    have_beat_grid = time_to_measure(0.0) is not None
    if have_beat_grid:
        print("[compare_and_coach_claude] deriving measure numbers from the tempo/beat "
              f"grid (anchored at m.{start_measure})")

    # Degenerate-response repair: if Gemini collapsed everything onto ~one location
    # (one measure AND no timestamp spread) AND we have no beat grid, distribute the
    # issues evenly across the recording by their order.
    need_spread = (not have_beat_grid) and len(gemini_items) >= 3 \
        and len(distinct_ts) <= 1 and len(distinct_gm) <= 1
    if need_spread:
        print("[compare_and_coach_claude] degenerate Gemini measures/timestamps — "
              "spreading issues across the recording by order")

    for idx, (ftype, gm_measure, tsec, desc, gm_measure_end, tsec_end) in enumerate(gemini_items):
        if need_spread and piece_len > 0:
            tsec = piece_len * (idx + 0.5) / len(gemini_items)
            gm_measure_end, tsec_end = None, None   # ranges are meaningless when spreading
        # Beat-grid measure from the timestamp is primary; Gemini's own number is only a
        # fallback when there is no timestamp to place the issue.
        # Prefer the note-content match over elapsed time — see measure_from_notes.
        m = measure_from_notes(tsec) or time_to_measure(tsec)
        if m is None:
            m = gm_measure
        if m is None or m <= 0:
            continue
        # Passage end: derive from the end timestamp via the beat grid; fall back to
        # Gemini's measure_end only if there is no end timestamp.
        m_end = None
        if tsec_end is not None:
            derived = time_to_measure(tsec_end)
            if derived and derived > m:
                m_end = derived
        elif gm_measure_end and gm_measure_end > (gm_measure or 0) and m is not None:
            # keep Gemini's relative span length when we only have its measures
            span = gm_measure_end - gm_measure
            if span > 0:
                m_end = m + span
        if ftype == "error":
            # "wrong_notes_cracks" is two different phenomena sharing one bucket,
            # and they need different corroboration. A squeak is short, unstable
            # and violently high — precisely what the wrong-note detector is
            # built to reject — so gating cracks on it silently deleted them.
            #
            # Which detector to ask used to be decided by substring-matching
            # Gemini's prose for nine keywords. That made a true finding's
            # survival depend on the LLM's word choice: "the tone splinters on
            # the high F" missed every keyword, went to the wrong-note detector,
            # failed there, and was deleted — while "breaks the phrase" matched
            # "break" and sent a genuine wrong note to the crack detector.
            #
            # Confirming against EITHER detector (the previous attempt at this)
            # was too loose in a way that produced false positives: crack
            # evidence says a note was noisy or broke, and says nothing at all
            # about whether the right pitch was played. So "any brief airy note
            # in measure N" confirmed "you played F instead of E in measure N",
            # and the student then read Gemini's unverified prose as fact at
            # confidence 92.
            #
            # A pitch claim needs pitch evidence. Cracks are not lost by this:
            # `find_crack_candidates` emits its own CONFIRMED flag for the same
            # measure further down (section 3b), carrying CREPE's evidence
            # rather than Gemini's guess, and it wins the (measure, type) dedup
            # precisely because it is confirmed.
            conf = m in wrongnote_conf_measures
        elif ftype == "timing":
            conf = m in timing_conf_measures
        elif ftype == "dynamics":
            # Only gate when the score actually carries markings to check
            # against. With no markings we cannot contradict Gemini, so
            # demanding corroboration would delete real observations.
            if isinstance(dynamics_report, dict) and dynamics_report.get("ok"):
                conf = m in dynamics_conf_measures
            else:
                conf = True
        else:
            conf = True                          # Tier A — Gemini authoritative
        _add(m, ftype, desc, tsec, conf, timing=timing_gap_ms.get(m),
             measure_end=m_end, time_end_sec=tsec_end)

    # 2. Intonation — CREPE owns it. One flag per measure with a real deviation.
    # Number these measures with the SAME time->measure mapping used for Gemini flags
    # (from the event's timestamp), so intonation and everything else stay consistent
    # and don't drift apart. The loop is anchored on the event timestamp too.
    # First: is the WHOLE performance sitting off A=440? Per-note cents are now
    # measured relative to the take's own tuning centre, so a uniformly sharp
    # instrument no longer lights up every bar. That offset is still real and
    # worth saying — once, as a tuning matter, not as an embouchure problem in
    # thirty separate measures.
    tuning_center = next((ev["tuning_center"] for ev in aligned
                          if ev.get("tuning_center")), 0.0)
    if abs(tuning_center) >= 10:
        _dir = "sharp" if tuning_center > 0 else "flat"
        _add(measure_lo, "intonation",
             f"the whole take sits about {abs(round(tuning_center))}¢ {_dir} of A=440 — "
             f"the playing is consistent with itself, so this is the instrument's "
             f"tuning rather than your embouchure. Retune to a drone or tuner before "
             f"the next run",
             min((ev.get("time_sec") for ev in aligned
                  if ev.get("time_sec") is not None), default=0.0),
             confirmed=True, is_global=True,
             measure_end=measure_hi, direction=_dir, priority=2)

    # Requiring a DTW match is right when there IS one — it means the note can be
    # named and we know which note was out of tune. But the score read fails
    # often enough to matter, and when it does no event has a match, so that
    # requirement silently deleted intonation entirely: a take that was 34c flat
    # throughout reported nothing. Fall back to judging tuning without naming the
    # note, which is still true and still useful.
    _have_matches = any(ev.get("score_idx") is not None for ev in aligned)

    inton: dict[int, dict] = {}   # measure -> {cents, time, sharp}
    for ev in aligned:
        c = ev.get("cents_offset")
        # Judge intonation only on notes we can actually name and that lasted
        # long enough to HAVE a pitch. A passing sixteenth gives CREPE a handful
        # of frames dominated by the attack transient, and an unmatched event is
        # one we cannot tie to a written note at all — neither is evidence that
        # a specific note was out of tune.
        _held = ev.get("held_sec")
        if _have_matches and ev.get("score_idx") is None:
            continue
        if _held is not None and _held < 0.12:
            continue
        if c is not None and abs(c) >= cents_flag_threshold and ev.get("confidence", 100) >= 50 and ev.get("cents_spread", 0) <= 35:
            t  = ev.get("time_sec")
            # This event IS a note DTW matched to the score, so its own measure
            # is the note-content answer. Preferring the time lookup over it (as
            # this did) threw away the better signal.
            mm = ev.get("measure") or time_to_measure(t)
            if mm is None:
                mm = ev.get("measure")
            if mm is None:
                continue
            d = inton.setdefault(mm, {"cents": 0.0, "time": None, "sharp": False,
                                      "pitch": ""})
            if abs(c) > d["cents"]:
                d["cents"] = abs(c)
                d["sharp"] = c > 0
                d["pitch"] = ev.get("score_pitch") or ""
            if t is not None and (d["time"] is None or t < d["time"]):
                d["time"] = t
    for m, d in inton.items():
        direction = "sharp" if d["sharp"] else "flat"
        _note = d.get("pitch") or ""
        fix_hint = (
            "loosen the embouchure slightly and drop jaw pressure, or open the throat"
            if direction == "sharp" else
            "tighten the embouchure slightly and increase air support"
        )
        _add(m, "intonation",
             (f"the {_note} " if _note else "pitch ")
             + f"sits {round(d['cents'])}¢ {direction} of the rest of your playing "
             f"here — {fix_hint}",
             d["time"], confirmed=True, cents=round(d["cents"], 1), direction=direction,
             rule="cents_vs_tuning_centre", measured=round(d["cents"], 1))

    # _t_of has no dependency on timing_report (only range_map) but is also
    # called from the dynamics block (3d, below) -- defined here,
    # unconditionally, so a take with dynamics findings but no usable
    # timing_report doesn't hit "cannot access local variable '_t_of'"
    # (confirmed live in production: timing_report falsy, dynamics_report ok).
    def _t_of(measure):
        r = range_map.get(measure)
        return r["start"] if r else None

    # 2b. Timing — CREPE+DTW owns it, exactly as CREPE owns intonation above.
    # Previously timing had NO objective author: flags came only from Gemini's
    # subjective rhythm_issues, and survived only if a crude heuristic (a >0.8 s
    # gap) happened to corroborate them, so anything short of a long hesitation
    # was detected by nobody and then culled as unconfirmed. These carry measured
    # millisecond/percentage numbers, so they are confirmed=True by construction.
    if timing_report and timing_report.get("ok"):

        for m, p in timing_report["placement"].items():
            ms = abs(p["median_ms"])
            _add(m, "timing",
                 f"notes land about {int(round(ms))} ms {p['direction']} against the beat here — "
                 f"count the pulse aloud and place the downbeat exactly with it",
                 _t_of(m), confirmed=True, timing=round(ms, 1), priority=2,
                 direction=p["direction"], rule="placement", measured=round(ms, 1))

        for m, d in timing_report["drift"].items():
            _add(m, "timing",
                 f"this measure runs at about {d['local_bpm']:.0f} BPM against your "
                 f"{d['piece_bpm']:.0f} BPM — {d['pct']}% {d['direction']}; "
                 f"practise it with a metronome at {d['piece_bpm']:.0f}",
                 _t_of(m), confirmed=True, priority=2, direction=d["direction"],
                 rule="drift", measured=d["pct"])

        for m, du in timing_report["durations"].items():
            held  = du["direction"] == "long"
            # Name the value and its beat count. "the half note got 2.6 beats
            # instead of 2" is checkable against the page; "held 1.3x its
            # written length" is not.
            _val  = du.get("value") or "note"
            _bw   = du.get("beats_written")
            _bp   = du.get("beats_played")
            # No rest claim. The old text said "plus the N-beat rest after it",
            # derived from `gap_after_beats` — which is only "distance to the
            # next note we could read", and is equally produced by a note the
            # score reader dropped. In a passage containing no rests at all it
            # asserted one, which is exactly the kind of unfounded specific this
            # product cannot afford. The note's own written value is checkable
            # against the page and needs no such qualifier.
            if _bw and _bp:
                _detail = (f"the {_val} ({du['pitch']}) on beat {du['beat']:g} is written "
                           f"for {_bw:g} beat{'s' if _bw != 1 else ''} but got "
                           f"{_bp:g} — {abs(int(round(du['delta_ms'])))} ms "
                           f"{'too long' if held else 'too short'}")
            else:
                _detail = (f"the {du['pitch']} on beat {du['beat']:g} is "
                           f"{abs(int(round(du['delta_ms'])))} ms "
                           f"{'too long' if held else 'too short'}")
            _add(m, "timing",
                 f"{_detail} — "
                 f"{'release it on the following beat' if held else 'sustain it to its full value'}",
                 du.get("time_sec") or _t_of(m), confirmed=True,
                 timing=round(abs(du["delta_ms"]), 1), priority=2,
                 direction=f"held-{du['direction']}",
                 rule="durations", measured=round(abs(du["delta_ms"]), 1))

        ov = timing_report.get("overall")
        if ov:
            _add(ov["measure_lo"], "timing",
                 f"tempo {ov['direction']} across the passage — you start around "
                 f"{ov['start_bpm']:.0f} BPM and finish around {ov['end_bpm']:.0f} BPM "
                 f"({ov['pct']}%); play it through with a metronome to hold one tempo",
                 _t_of(ov["measure_lo"]), confirmed=True, is_global=True, priority=2,
                 measure_end=ov["measure_hi"] if ov["measure_hi"] > ov["measure_lo"] else None,
                 rule="overall", measured=ov["pct"])

        # Tempo against the marked tempo. Deliberately reported as fact, not
        # fault — see check_tempo_vs_marking's docstring.
        _marked = parse_marked_bpm(score.get("tempo_bpm") or score.get("tempo_marking"))
        _tm = check_tempo_vs_marking(timing_report.get("bpm"), _marked)
        if _tm:
            _add(measure_lo, "timing",
                 f"you played this at about {_tm['fitted']:.0f} BPM against a marked "
                 f"{_tm['marked']:.0f} BPM ({_tm['pct']}% {_tm['direction']}). If that "
                 f"was deliberate practice tempo, ignore this",
                 None, confirmed=True, is_global=True, priority=2,
                 measure_end=measure_hi if measure_hi > measure_lo else None,
                 rule="tempo_vs_marking", measured=_tm["pct"])

        # Tempo against what the student declared they'd play. Independent of the
        # marked-tempo check above — see check_tempo_vs_declared's docstring for
        # why both can fire on the same take.
        _td = check_tempo_vs_declared(timing_report.get("bpm"), declared_bpm)
        if _td:
            _add(measure_lo, "timing",
                 f"you said you'd practice this at {_td['declared']:.0f} BPM but "
                 f"played it at about {_td['fitted']:.0f} BPM ({_td['pct']}% "
                 f"{_td['direction']}) — worth practicing with a metronome if you "
                 f"want to lock in your stated tempo",
                 None, confirmed=True, is_global=True, priority=2,
                 measure_end=measure_hi if measure_hi > measure_lo else None,
                 rule="tempo_vs_declared", measured=_td["pct"])

    # 3. CREPE-detected wrong notes not already flagged by Gemini.
    for cand in wrong_note_candidates:
        mm = re.search(r'measure (\d+)', cand)
        if mm:
            # The candidate string is our own fixed format (see
            # find_wrong_note_candidates) — pull the semitone distance back out
            # for evidence rather than leaving this "measured" category with no
            # measurement. A non-matching string (format drift upstream) yields
            # None rather than a guess.
            _sd = re.search(r'(\d+) semitones away', cand)
            _add(int(mm.group(1)), "error", cand, None, confirmed=True,
                 rule="wrong_note", measured=(float(_sd.group(1)) if _sd else None))

    # 3b. CREPE-detected cracks/squeaks, same treatment.
    for cand in crack_candidates:
        mm = re.search(r'measure (\d+)', cand)
        if mm:
            _t = re.search(r't=([\d.]+)s', cand)
            _cj = re.search(r'jumped (\d+) semitones', cand)
            _add(int(mm.group(1)), "error", cand,
                 float(_t.group(1)) if _t else None, confirmed=True,
                 rule="crack", measured=(float(_cj.group(1)) if _cj else None))

    # 3c. Playing through a written rest. Confirmed by construction: the gates in
    # find_rest_violations are the wrong-note detector's, and nothing else in the
    # pipeline measures silence, so there is no second opinion to wait for.
    #
    # priority=3 — above the timing-fit findings (placement/drift/durations, all
    # priority=2), which share type "timing" and therefore compete with this for
    # the one (measure, type) slot. Playing where the score is silent is the more
    # fundamental error AND the rarer, more specific one: "you played through the
    # rest in bar 22" is worth more to a student than "bar 22 sits 120 ms behind
    # the beat", and if one of the two must be dropped it must not be this.
    for cand in rest_candidates:
        mm = re.search(r'measure (\d+)', cand)
        if mm:
            _t = re.search(r't=([\d.]+)s', cand)
            _add(int(mm.group(1)), "timing", cand,
                 float(_t.group(1)) if _t else None, confirmed=True,
                 priority=3, rule="rest_violation", measured=None)

    # 3d. Measured dynamics: the score's markings vs what was actually played.
    if isinstance(dynamics_report, dict) and dynamics_report.get("ok"):
        _con = dynamics_report.get("contrast")
        if _con:
            _ms = _con["measures"]
            _add(min(_ms), "dynamics",
                 f"the {_con['softest']} and {_con['loudest']} passages come out at "
                 f"almost the same volume ({_con['spread_db']} dB apart) — the markings "
                 f"are there but the contrast is not. Play the {_con['softest']} "
                 f"markedly softer and let the {_con['loudest']} open up",
                 _t_of(min(_ms)), confirmed=True, is_global=True,
                 measure_end=max(_ms) if max(_ms) > min(_ms) else None, priority=2,
                 rule="contrast", measured=_con["spread_db"])
        for _inv in (dynamics_report.get("inverted") or [])[:2]:
            _ms = _inv["measures"]
            if not _ms:
                continue
            _add(min(_ms), "dynamics",
                 f"the {_inv['quieter_marking']} passage is played "
                 f"{_inv['delta_db']} dB SOFTER than the {_inv['louder_marking']} "
                 f"passage — the two are the wrong way round",
                 _t_of(min(_ms)), confirmed=True,
                 measure_end=max(_ms) if max(_ms) > min(_ms) else None, priority=2,
                 rule="inverted", measured=_inv["delta_db"])

    for _wd in analyze_wedges(aligned, score.get("wedges") or []):
        _word = "crescendo" if _wd["kind"] == "cresc" else "diminuendo"
        _dirn = "louder" if _wd["kind"] == "cresc" else "softer"
        _add(_wd["start_measure"], "dynamics",
             f"the {_word} here does not arrive — the passage ends "
             f"{abs(_wd['delta_db']):.1f} dB "
             f"{'louder' if _wd['delta_db'] > 0 else 'softer'} than it began, where "
             f"it should get noticeably {_dirn}",
             None, confirmed=True, priority=2,
             measure_end=_wd["end_measure"] if _wd["end_measure"] > _wd["start_measure"] else None,
             rule="wedge", measured=_wd["delta_db"])

    # 4. Posture & technique — global visual observations from Gemini.
    # Derive a measure from any timestamp in the text so the flag lands somewhere
    # sensible; posture/technique are whole-performance notes so the exact spot is
    # not critical, but we avoid dumping them all on one measure.
    def _first_ts(text: str) -> float | None:
        mt = re.search(r'(\d+:\d{2})', text)
        return parse_mmss_to_seconds(mt.group(1)) if mt else None

    # Enforced in code, not merely requested in the prompt: general posture
    # (head/neck/body) has no instrument anchor the way hand identification
    # does (see "NAMING A HAND" above), so we cannot verify Gemini actually
    # inverted screen position for it. Neutralize the common directional
    # phrasings; if an unanticipated phrasing still contains a bare
    # left/right after that, drop the observation rather than risk shipping
    # an unverifiable side. technique_issues is NOT run through this -- its
    # left/right is instrument-anchored (hands, bow arm) and stays as-is.
    _DIRECTION_VERB_RE = re.compile(
        r'\b(tilt(?:ed|ing|s)?|lean(?:ed|ing|s)?|turn(?:ed|ing|s)?|point(?:ed|ing|s)?|'
        r'drift(?:ed|ing|s)?|sway(?:ed|ing|s)?|shift(?:ed|ing|s)?)'
        r'\s+(?:to(?:ward)?\s+(?:the\s+)?)?(left|right)\b', re.IGNORECASE)
    _DIRECTION_PREP_RE = re.compile(r'\b(?:to|on)\s+the\s+(left|right)\b', re.IGNORECASE)
    # "right shoulder raised", "left arm tense" -- an adjective directly on a
    # body-part noun is at least as common a posture phrasing as "tilted to
    # the right", and is just as mirror-dependent (there is no instrument
    # anchor for a shoulder the way there is for a fretting hand).
    _DIRECTION_BODYPART_RE = re.compile(
        r'\b(left|right)\s+(side|shoulder|shoulders|arm|arms|elbow|elbows|'
        r'knee|knees|hip|hips|foot|feet|leg|legs)\b', re.IGNORECASE)
    _BARE_DIRECTION_RE = re.compile(r'\b(left|right)\b', re.IGNORECASE)

    def _neutralize_posture_direction(text: str) -> str | None:
        neutral = _DIRECTION_VERB_RE.sub(r'\1 to one side', text)
        neutral = _DIRECTION_PREP_RE.sub('to one side', neutral)
        neutral = _DIRECTION_BODYPART_RE.sub(r'one \2', neutral)
        if _BARE_DIRECTION_RE.search(neutral):
            return None  # unanticipated phrasing -- omit rather than guess
        return neutral

    # Posture and technique are BODY observations, not events: you do not slouch
    # for one measure. Pinning them to a single measure (whatever measure happened
    # to contain a timestamp Gemini mentioned, or measure_lo when it mentioned
    # none) put them on an essentially arbitrary bar — reported as "posture flags
    # are at the wrong measure". They now span the passage they were observed
    # over: an explicit range if Gemini gave one, otherwise the whole take, which
    # is the honest scope for a continuous physical observation.
    _played_lo = _timeline()[0]["measure"] if _timeline() else measure_lo
    _played_hi = _timeline()[-1]["measure"] if _timeline() else measure_hi
    for _cat, _ftype in (("posture_issues", "posture"), ("technique_issues", "technique")):
        for obs in gemini_assessment.get(_cat, []):
            text = str(obs)
            if _ftype == "posture":
                _neutralized = _neutralize_posture_direction(text)
                if _neutralized is None:
                    continue  # unverifiable left/right claim -- omit, don't guess
                text = _neutralized
            ts_all = [parse_mmss_to_seconds(x) for x in re.findall(r'(\d+:\d{2})', text)]
            ts_all = [t for t in ts_all if t is not None]
            if len(ts_all) >= 2:
                m_lo = time_to_measure(min(ts_all)) or _played_lo
                m_hi = time_to_measure(max(ts_all)) or _played_hi
                t0 = min(ts_all)
            elif len(ts_all) == 1:
                # A single timestamp marks where it was most visible, not its extent.
                m_lo, m_hi, t0 = _played_lo, _played_hi, ts_all[0]
            else:
                m_lo, m_hi, t0 = _played_lo, _played_hi, None
            _add(m_lo, _ftype, text, t0, confirmed=True, is_global=True,
                 measure_end=m_hi if m_hi > m_lo else None)

    if not canonical:
        print("[compare_and_coach_claude] no canonical issues from Gemini or CREPE")
        return []

    # Dedup: one issue per (measure, type); posture/technique collapse to one each.
    # tempo_vs_marking and tempo_vs_declared are independent claims that can be
    # simultaneously true of the same take (marked tempo vs. declared practice
    # tempo are different baselines), so both must be able to survive together
    # at the same measure. tempo_vs_marking predates this branch and keeps its
    # original (measure, type) key untouched — it still collapses with any
    # other is_global "timing" fact at that measure exactly as it always did
    # (e.g. the pre-existing "overall" tempo-drift flag). tempo_vs_declared is
    # the new rule this branch introduced, and it alone gets a widened
    # (measure, type, rule) key so it no longer collides with tempo_vs_marking.
    # A single equality-based key can't make tempo_vs_marking collide with
    # "overall" AND not collide with tempo_vs_declared while ALSO having
    # tempo_vs_declared collide with "overall" (that would violate transitivity
    # of key equality) — so tempo_vs_declared, being the newcomer, is the one
    # that moves. Every other flag — other is_global facts like "overall",
    # global intonation, global dynamics, and all local per-measure
    # measurements — keeps the original (measure, type) key; those are still
    # competing explanations of the SAME event and must collapse to one.
    seen_keys: set = set()
    deduped_issues: list[dict] = []
    # Prefer confirmed, then larger deviation, so the strongest survives a dedup.
    # _priority breaks ties within a (measure, type): a measured timing finding
    # must beat Gemini's unquantified one for the same measure, which would
    # otherwise win purely by being appended first.
    for iss in sorted(canonical, key=lambda x: (not x["confirmed"], -x.get("_priority", 0), -(x["cents"] or 0))):
        if iss["type"] in ("posture", "technique"):
            key = iss["type"]
        elif iss.get("rule") == "tempo_vs_declared":
            key = (iss["measure"], iss["type"], iss["rule"])
        else:
            key = (iss["measure"], iss["type"])
        if key in seen_keys:
            continue
        seen_keys.add(key)
        deduped_issues.append(iss)
    deduped_issues.sort(key=lambda x: (x["measure"], x["type"]))

    # D1: suppress score-dependent findings for measures the score reader
    # could not read reliably. Filtered HERE — immediately after dedup and
    # BEFORE the continuous-issue merge below — not after it. Every entry is
    # still single-measure at this point (aside from findings that were
    # already given an explicit multi-measure range at the source, e.g. a
    # dynamics wedge or the tempo facts carved out below), so dropping the
    # unresolved measure's own entry breaks a would-be merge chain right
    # there: the merge step's adjacency rule (`iss["measure"] ==
    # (prev.get("measure_end") or prev["measure"]) + 1`) then naturally
    # re-forms the trusted measures on either side into their own smaller
    # spans, instead of one unresolved bar inside a run taking the ENTIRE
    # merged span down with it. This also still runs strictly before the
    # coaching call further down, so Claude is never shown prose about an
    # unresolved measure and never asked to write about it.
    #
    # Three rules are carved out by `rule`, not by `type`: "overall",
    # "tempo_vs_marking", and "tempo_vs_declared" are all stamped
    # type="timing" (rhythm/timing's usual bucket), but none of them compares
    # against the note transcription — they compare CREPE-fitted tempo
    # against the score's tempo MARKING TEXT or the student's DECLARED
    # practice tempo. D1 says tempo stability is audio-only and must stay
    # unaffected by an unresolved measure; keying suppression on `type` alone
    # would conflate these piece-wide tempo facts with per-measure
    # rhythm/timing findings that genuinely do depend on the transcription,
    # and one unrelated unresolved bar would kill all tempo coaching for the
    # entire take (these are emitted with a `measure_end` spanning the whole
    # played range from the start, not from merging, so reordering around
    # the merge step above does not fix this on its own — both fixes are
    # needed).
    TEMPO_RULES_NEVER_SUPPRESSED = {"overall", "tempo_vs_marking", "tempo_vs_declared"}
    if unresolved_measures and deduped_issues:
        _kept, _score_dep_skipped = [], []
        for iss in deduped_issues:
            if iss.get("rule") in TEMPO_RULES_NEVER_SUPPRESSED:
                _kept.append(iss)
                continue
            m_lo = iss["measure"]
            m_hi = iss.get("measure_end") or m_lo
            touches_unresolved = any(
                m in unresolved_measures for m in range(m_lo, m_hi + 1)
            )
            if touches_unresolved and iss["type"] not in NON_SCORE_DEPENDENT_TYPES:
                _score_dep_skipped.append(iss)
            else:
                _kept.append(iss)
        if _score_dep_skipped:
            print(f"[compare_and_coach_claude] suppressed {len(_score_dep_skipped)} "
                  f"score-dependent issue(s) touching unresolved measure(s) "
                  f"{sorted(unresolved_measures)}: "
                  f"{[(s['measure'], s['type']) for s in _score_dep_skipped]}")
        deduped_issues = _kept

    # ── Merge genuinely CONTINUOUS issues into one multi-measure flag ──────────
    # An issue running through m.24-27 is one problem, not four; reporting it four
    # times buries the fact that it is sustained and makes the student fix it
    # measure by measure. Merge only a strictly consecutive run (m, m+1, m+2...)
    # of the SAME type AND same direction — that is what "continuous" means. An
    # isolated measure, or the same fault recurring with gaps, stays separate:
    # those are genuinely distinct events and collapsing them would hide where
    # they are. Posture/technique are already whole-passage spans and skip this.
    def _merge_key(iss: dict):
        if iss["type"] in ("posture", "technique"):
            return None                      # already spans; never merge further
        if not iss.get("direction"):
            # No direction means we cannot tell whether two adjacent flags are the
            # same continuous fault (Gemini's free-text findings). Never merge
            # those — a wrong merge invents a span that was never observed.
            return None
        return (iss["type"], iss["direction"])

    merged: list[dict] = []
    for iss in deduped_issues:
        k = _merge_key(iss)
        prev = merged[-1] if merged else None
        if (
            k is not None and prev is not None and _merge_key(prev) == k
            and iss["measure"] == (prev.get("measure_end") or prev["measure"]) + 1
        ):
            prev["measure_end"] = iss["measure"]
            prev["_span_n"] = prev.get("_span_n", 1) + 1
            # Keep the strongest magnitude in the run so severity reflects the worst
            # bar, and extend the window so Loop plays the whole passage.
            for fld in ("cents", "timing"):
                if iss.get(fld) is not None and (prev.get(fld) is None or abs(iss[fld]) > abs(prev[fld])):
                    prev[fld] = iss[fld]
            if iss.get("time_end_sec") or iss.get("time_sec"):
                prev["time_end_sec"] = iss.get("time_end_sec") or iss.get("time_sec")
            continue
        merged.append(dict(iss))
    _n_spans = sum(1 for m in merged if m.get("_span_n", 1) > 1)
    if _n_spans:
        print(f"[compare_and_coach_claude] merged {len(deduped_issues) - len(merged)} "
              f"issue(s) into {_n_spans} continuous multi-measure span(s)")
    deduped_issues = merged

    # Cover the whole piece: coach up to 40 distinct issues (was 16). The user wants
    # every played measure examined, so we do not throttle coverage here.
    deduped_issues = deduped_issues[:40]

    # Drop unconfirmed (Tier B, not corroborated by CREPE) issues entirely rather than
    # showing them hedged ("possible hesitation", "may have rushed") — the user doesn't
    # want low-confidence guesses in the report at all, only things we can state as fact.
    #
    # They are recorded before being dropped. The standing plan is to tune the
    # corroboration thresholds once enough takes have accumulated, by querying
    # how often a Tier B finding goes unconfirmed — but that query could never
    # return anything, because this filter deletes every confirmed=False row
    # before it is written anywhere. The rate was unmeasurable by construction.
    # These go to `pipeline_debug`, not to the student.
    _dropped = [iss for iss in deduped_issues if not iss["confirmed"]]
    deduped_issues = [iss for iss in deduped_issues if iss["confirmed"]]
    if _dropped:
        global _LAST_DROPPED_UNCONFIRMED
        _LAST_DROPPED_UNCONFIRMED = [
            {"measure": d.get("measure"), "type": d.get("type"),
             "observed": str(d.get("observed") or "")[:160]}
            for d in _dropped[:12]
        ]
        print(f"[compare_and_coach_claude] dropped {len(_dropped)} unconfirmed "
              f"(hedged) issue(s) — only reporting confirmed findings: "
              f"{[(d.get('measure'), d.get('type')) for d in _dropped[:8]]}")

    if not deduped_issues:
        return []

    # ── Claude writes coaching text for EACH canonical issue (no selection) ──
    coaching_by_index: dict[int, dict] = {}
    issue_lines = []
    for i, iss in enumerate(deduped_issues):
        m_end = iss.get("measure_end")
        loc = f"m.{iss['measure']}-{m_end}" if m_end else f"m.{iss['measure']}"
        if iss["time_sec"] is not None:
            loc += f" ({int(iss['time_sec']) // 60}:{int(iss['time_sec']) % 60:02d})"
        issue_lines.append(f"[{i}] type={iss['type']} | {loc} | observed: {iss['observed']}")
    coach_prompt = f"""You are a master {instrument} teacher writing feedback on a student's performance of "{piece_title}" by {composer}.

Below is the VERIFIED list of issues found in the performance. Write specific coaching for EACH issue. Do NOT add, remove, merge, reorder, or skip any — return exactly one coaching entry per issue, matched by its index "i".

The location given for each issue (e.g. "m.25" or "m.25-27") is the VERIFIED, authoritative measure — it was computed from the recording's timing, not read off the page, so trust it completely. If the "observed" text for an issue mentions a different measure number, that is a stale/incorrect reference — ignore it and use ONLY the given location in your title and body. Never cite a measure number in your response other than the one given for that issue.

Every issue below is CONFIRMED — state it as fact. Never use hedging language like "possible", "may have", "appears to", or "worth checking".
Use ONLY the musical facts given in "observed". Never introduce notation that is not stated there — in particular never mention a rest, a repeat, a key change, a dynamic marking, an articulation or a tempo marking unless that exact word appears in "observed". You are not shown the score and cannot see what is on the page; asserting notation you were not given is the single fastest way to lose a musician's trust.

For "intonation" issues, the title MUST begin with the word "Sharp" or "Flat" (whichever the "observed" text says), followed by 2-5 words naming WHERE it happened — the note, register, or gesture. Examples of the right shape: "Flat on the sustained high notes", "Sharp entering the descending run", "Flat across the slurred leap". NEVER put a number, a cents value, or the words "slightly"/"very" in an intonation title — how far off it is belongs in the body, not the headline. Do not name the measure in the title.
{f'Student note about this take (context only, do not excuse issues): "{user_note}"' if user_note else ''}

ISSUES:
{chr(10).join(issue_lines)}

WRITE TIGHT. The body is 2 sentences, 40 words maximum:
  1. What went wrong, concretely — the note, beat, interval, or cents value from "observed". Name the specific thing, not the category.
  2. What to do about it — one practice instruction the student can act on today.

Cut everything else. Do NOT write "this matters because...", "in a piece like this...", "as a musician you...", or any sentence explaining why the issue is worth caring about — the student already knows. Do not restate the issue type. Do not open with praise or a transition. Every clause must carry information the student did not already have from the title.

Keep all specifics: note names, beats, cents, hand, direction. Concise means fewer words, NOT vaguer — "the F♯ on beat 3 lands early" is right, "some notes are rushed" is wrong.

Return JSON only (no markdown):
{{"coaching": [{{"i": <index>, "title": "<4-8 word title naming the exact issue>", "body": "<2 sentences, 40 words max: what went wrong specifically, then the fix>"}}]}}"""
    _coach_reserved_usd = 0.0
    _coach_budget_ok = False
    try:
        _coach_client = ac.Anthropic(api_key=anthropic_api_key)
        _coach_messages = [{"role": "user", "content": coach_prompt}]
        # Ceiling originally right-sized from real Sonnet usage (P0
        # economic-usability pass, 2026-11-26): the densest real coaching
        # call on file (40 flags) used 8,351 and 4,884 output tokens, so
        # 12,000 keeps ~44% headroom over the largest ever observed. Left
        # unchanged after the 2026-11-29 Sonnet->Haiku switch -- real Haiku
        # output on the same 40-flag shape (bounded validation run) was
        # only 5,340 tokens, well inside this ceiling, and at Haiku's
        # $0.50/1M-output rate the worst-case reservation at 12,000 is
        # ~$0.006, not the $0.18 it was at Sonnet rates -- no further
        # tightening is needed for cost, this margin is now nearly free.
        # If a real response is ever actually cut off at this ceiling,
        # stop_reason=="max_tokens" below catches it and the existing
        # repair_truncated_json path (shared with the score-read call)
        # salvages only fully-closed coaching entries, never a truncated
        # one -- same safety net, not new code.
        _COACH_MAX_TOKENS = 12_000
        _coach_reserved_usd, _coach_budget_ok = reserve_claude_call_budget(
            _coach_client, CLAUDE_MODEL, _coach_messages, max_output_tokens=_COACH_MAX_TOKENS, budget=budget)
        if not _coach_budget_ok:
            print("[compare_and_coach_claude] budget exhausted or uncountable "
                  "— using templates instead of the coaching call")
            raise RuntimeError("paid-call budget exhausted before the coaching call")
        msg = _coach_client.messages.create(
            model=CLAUDE_MODEL, max_tokens=_COACH_MAX_TOKENS,
            messages=_coach_messages,
        )
        usage = getattr(msg, "usage", None)
        if usage is not None:
            print(f"[cost] compare_and_coach_claude model={CLAUDE_MODEL} "
                  f"input_tokens={usage.input_tokens} output_tokens={usage.output_tokens}")
            if budget is not None:
                budget.settle(_coach_reserved_usd, actual_claude_call_cost_usd(
                    usage.input_tokens, usage.output_tokens, model=CLAUDE_MODEL))
        # See _call_claude_score_batch: adaptive thinking can put a thinking
        # block before the text block, so filter by type rather than index.
        coach_raw = "".join(block.text for block in msg.content if block.type == "text")
        if getattr(msg, "stop_reason", None) == "max_tokens":
            # Detected, not silently accepted: extract_json_object's
            # repair_truncated_json (shared with the score-read call) only
            # ever salvages fully-closed coaching entries, so a truncated
            # LAST entry is dropped, never kept half-written -- the indices
            # it drops simply fall through to this function's existing
            # per-flag template fallback below, the same safe default an
            # outright API failure already gets.
            print(f"[compare_and_coach_claude] coaching response hit max_tokens "
                  f"({len(coach_raw):,} chars) — salvaging complete entries only")
        parsed = extract_json_object(coach_raw)
        for c in (parsed or {}).get("coaching", []):
            if isinstance(c, dict) and isinstance(c.get("i"), (int, float)):
                coaching_by_index[int(c["i"])] = {
                    "title": str(c.get("title", "")).strip(),
                    "body":  str(c.get("body", "")).strip(),
                }
    except Exception as e:
        print(f"[compare_and_coach_claude] coaching call failed, using templates: {e}")
        if budget is not None and _coach_budget_ok:
            budget.settle(_coach_reserved_usd, 0.0)  # reserved but never billed (incl. our own raise above)

    # ── Assemble final flags (Gemini/CREPE issue set is the floor) ──────────
    TYPE_LABEL = {
        "error": "Note accuracy", "intonation": "Intonation", "timing": "Timing",
        "rhythm": "Rhythm", "dynamics": "Dynamics", "tone": "Tone quality",
        "posture": "Posture", "technique": "Technique", "articulation": "Articulation",
        "phrasing": "Phrasing", "voicing": "Voicing",
    }
    flags: list[dict] = []
    for i, iss in enumerate(deduped_issues):
        coach = coaching_by_index.get(i) or {}
        if iss["type"] == "intonation" and iss.get("direction"):
            # Intonation titles say the direction AND what was out of tune, but
            # never how far out — the cents value belongs in the body, not the
            # headline. Take Claude's title only if it obeys both rules, since a
            # title that leads with the wrong direction word is worse than a
            # plain one.
            direction = iss["direction"]
            cand = re.sub(r"\s+", " ", str(coach.get("title") or "")).strip(" .")
            ok = (
                cand.lower().startswith(direction)
                and not re.search(r"\d|¢|cent", cand, re.I)
                and 2 <= len(cand.split()) <= 8
            )
            title = (cand[0].upper() + cand[1:]) if ok else direction.capitalize()
        else:
            title = coach.get("title") or f"{TYPE_LABEL.get(iss['type'], iss['type'].title())} — m.{iss['measure']}"
        body  = coach.get("body") or (
            f"{iss['observed']}. Play it slowly a few times, listening closely, "
            f"before taking it back up to tempo."
        )
        # Second gate, at the actual output boundary: Claude's own coaching pass
        # (coach.get(...) above) writes its own prose from the already-neutralized
        # observation, and could in principle reintroduce "left"/"right" on its
        # own. Catch that here too, not only at the Gemini-observation stage --
        # "enforced", not merely requested of either model.
        if iss["type"] == "posture":
            _fallback_body = (f"{iss['observed']}. Play it slowly a few times, "
                               f"listening closely, before taking it back up to tempo.")
            _clean_title = _neutralize_posture_direction(title)
            title = _clean_title if _clean_title is not None else TYPE_LABEL.get(iss["type"], "Posture")
            _clean_body = _neutralize_posture_direction(body)
            body = _clean_body if _clean_body is not None else _fallback_body
        # Build the loop window from the SAME mapping that produced the measure label
        # (measure_to_time_range is the exact inverse of time_to_measure). This is what
        # guarantees the Loop button always plays the measure(s) shown on the flag —
        # previously the window was built from the raw Gemini timestamp plus a fixed
        # 3.5s pad, which routinely overran (or, when padding backward, preceded) the
        # labeled measure's real boundaries, so what played didn't match what was shown.
        m_end = iss.get("measure_end")
        ts_start, ts_end = measure_to_time_range(iss["measure"], m_end)
        # measure_to_time_range already gives the EXACT duration of the labeled
        # measure(s) — do NOT pad it up to est_measure_sec (a coarse GLOBAL average
        # across the whole piece). That was the bug: whenever the global average was
        # longer than this specific measure's real duration, the loop got stretched
        # past the measure's true end into neighboring measures never mentioned in the
        # flag. Only guard against a pathologically short (near-inaudible) window.
        MIN_AUDIBLE = 1.0
        if ts_end - ts_start < MIN_AUDIBLE:
            ts_end = ts_start + MIN_AUDIBLE
        if piece_len > 0:
            ts_end = min(ts_end, piece_len)
        ts_start, ts_end = round(max(0.0, ts_start), 3), round(max(ts_start, ts_end), 3)
        # A flag whose own measure (or any measure in its range) was already
        # named by assess_quality's alignment-anomaly check: its location,
        # not necessarily its observation, is the uncertain part.
        _flag_measures = range(iss["measure"], (m_end or iss["measure"]) + 1)
        _location_uncertain = any(mm in _unreliable_measure_set for mm in _flag_measures)
        _body = body
        if _location_uncertain:
            _body = (f"{body} (this measure's exact location in the recording could not be "
                     f"reliably placed, so treat the measure number as approximate)")
        flags.append({
            "measure":              iss["measure"],
            "measure_end":          m_end,
            "beat":                 None,
            "type":                 iss["type"],
            "title":                title,
            "raw_detail":           iss["observed"],
            "detail":               _body,
            "body":                 _body,
            "confidence":           (60 if _location_uncertain else
                                      92 if iss["confirmed"] else 74),
            # Explicit signal for callers (frontend flag card, Ask Coach context)
            # to stop presenting `measure` as an exact verified location, rather
            # than relying on them to infer it from the confidence number alone.
            # The raw measure/measure_end fields above are left untouched for
            # internal/diagnostic use (evidence.py, Loop button windowing).
            "location_uncertain":   _location_uncertain,
            "timestamp_start":      ts_start,
            "timestamp_end":        ts_end,
            "cents_deviation":      iss["cents"],
            "timing_deviation_ms":  iss["timing"],
            "confirmed":            iss["confirmed"],
            # Evidence-only fields, not rendered to the student — see _add()
            # above and evidence.py's _provenance_for, which reads these
            # directly instead of reconstructing (and sometimes misattributing)
            # them from the timing/dynamics report dicts.
            "rule":                 iss.get("rule"),
            "measured":             iss.get("measured"),
        })

    # ── HARD INVARIANT: the Loop must play the measure printed on the flag ────
    # Everything above is *supposed* to keep these in step, and has been rewritten
    # several times to do so. This pass makes it impossible to ship a flag that
    # does not, regardless of which upstream path produced the measure number.
    #
    # The Loop window is authoritative, because it is what the user actually
    # hears. So we ask the canonical timeline which measure the window really
    # plays, and if the label disagrees, the LABEL is corrected — never the other
    # way round. Silently relabelling is the right trade: a flag pointing at the
    # bar you can hear is useful, a flag pointing at a bar that never plays is
    # not.
    _relabelled = 0
    for f in flags:
        ts, te = f.get("timestamp_start"), f.get("timestamp_end")
        if ts is None:
            continue
        # Probe just inside the window so a boundary does not resolve to the
        # neighbouring measure.
        probe = ts + min(0.05, max(0.0, (te - ts) * 0.1)) if te and te > ts else ts
        actual = time_to_measure(probe)
        if actual is None:
            continue
        labelled, labelled_end = f["measure"], f.get("measure_end")
        span_ok = (labelled <= actual <= labelled_end) if labelled_end else (actual == labelled)
        if not span_ok:
            print(f"[compare_and_coach_claude] flag labelled m.{labelled}"
                  f"{'-' + str(labelled_end) if labelled_end else ''} but its loop "
                  f"({ts:.2f}-{te:.2f}s) plays m.{actual} — relabelling to match the audio")
            if labelled_end and labelled_end > labelled:
                shift = actual - labelled
                f["measure"], f["measure_end"] = actual, labelled_end + shift
            else:
                f["measure"] = actual
            _relabelled += 1
    if _relabelled:
        print(f"[compare_and_coach_claude] corrected {_relabelled} flag label(s) to "
              f"match what the Loop plays")

    # Keys are assigned AFTER the relabel pass, so a key always names the
    # measure the Loop actually plays — the same measure the teacher saw.
    assign_flag_keys(flags)

    try:
        from evidence import build_evidence_bundle
        _LAST_EVIDENCE = build_evidence_bundle(
            flags=flags, timing_report=timing_report,
            dynamics_report=dynamics_report,
            wrong_note_candidates=wrong_note_candidates,
            crack_candidates=crack_candidates,
            aligned=aligned, beats={"tempo_bpm": (tempo or {}).get("bpm"),
                                    "beat_times": beat_times or []},
            score=score, alignment_method="score_dtw" if dtw_verified else "beat_grid",
        )
    except Exception as e:                       # never fail an analysis over telemetry
        print(f"[compare_and_coach_claude] evidence bundle failed: {e}")
        _LAST_EVIDENCE = {"version": 0, "error": str(e)}

    flags.sort(key=lambda x: x["measure"])
    # Do NOT group: the user wants to see EVERY played measure with an issue as its own
    # row, not collapsed into "Recurring intonation — N passages" headers. Each issue
    # stays a distinct flag. Cap at 40 to cover the whole piece without runaway.
    grouped = flags[:40]
    print(f"[compare_and_coach_claude] {len(deduped_issues)} canonical issues → "
          f"{len(flags)} flags → {len(grouped)} individual (ungrouped): "
          f"{[(g.get('measure'), g.get('type'), g.get('grouped')) for g in grouped]}")
    return grouped


def _pages_covered(score_dict: dict) -> int:
    """
    How many distinct score pages actually produced measures.

    NOT "how many files we downloaded": those differ, and the coverage caveat
    speaks about what was analysed. This also catches three pages sent but only
    two yielding measures. Cache entries written before pages existed carry no
    `page` and default to 1, which is correct — those parses really did only
    cover page one.
    """
    measures = (score_dict or {}).get("measures") or []
    return len({int(m.get("page") or 1) for m in measures}) if measures else 0


# How much longer than "normal" a single measure's aligned span may be before
# it is treated as an alignment failure rather than real music (a fermata, a
# slow passage, a pickup). Matches the ratio build_measure_timeline's own
# "lopsided timeline" gate (worker.py, the compare_and_coach_claude closure)
# already uses in production for the same failure shape -- re-used here
# rather than inventing a second number, since that gate is already
# confirmed to not false-positive on real takes.
_ALIGNMENT_ANOMALY_RATIO = 4.0


def _find_alignment_anomalies(
    alignment_ranges: list[dict], tempo_bpm: float | None, beats_per_measure: int | None,
) -> list[int]:
    """
    Robust outlier check: which measures' aligned span is implausibly long
    against the rest of THIS alignment, using score/tempo context as a floor
    so a globally-degraded alignment (most measures already wrong) can't hide
    behind its own bad median.

    Deliberately NOT a fixed-duration rule -- the reference is the piece's own
    measured pace, so a genuinely slow passage or a fermata (a measure running
    a legitimate 2-3x longer than its neighbours) is never penalized; only a
    span many times that is treated as implausible. Returns [] whenever there
    isn't enough data for "neighbouring measures" to mean anything.
    """
    durs = {int(r["measure"]): max(0.0, r["end"] - r["start"])
            for r in (alignment_ranges or [])
            if r.get("measure") is not None and r.get("start") is not None and r.get("end") is not None}
    if len(durs) < 4:
        return []
    sorted_durs = sorted(durs.values())
    median = sorted_durs[len(sorted_durs) // 2]
    nominal = 0.0
    try:
        if tempo_bpm and float(tempo_bpm) > 20 and beats_per_measure:
            nominal = (60.0 / float(tempo_bpm)) * max(1, int(beats_per_measure))
    except (TypeError, ValueError):
        nominal = 0.0
    reference = max(median, nominal)
    if reference <= 0:
        return []
    threshold = reference * _ALIGNMENT_ANOMALY_RATIO
    return sorted(m for m, d in durs.items() if d > threshold)


# Below this fraction of playable measures having ANY independent alignment
# data, no location in the window is trustworthy -- there are too few (or no)
# well-aligned neighbours for _find_alignment_anomalies's own outlier check to
# compare against, which is exactly why that check stays silent on a
# catastrophic case like "1 of 24 measures covered": with only one data
# point, nothing is a statistical outlier relative to anything. This is a
# different question -- not "is this one measure's span implausible" but "is
# there enough independent data in this window to trust ANY span in it" --
# and needs its own check rather than a lower threshold on the same one.
_MIN_COVERAGE_RATIO = 0.5


def _find_coverage_gaps(
    score: dict, alignment_ranges: list[dict],
    start_measure: int | None, end_measure: int | None,
) -> list[int]:
    """
    Every playable measure in [start_measure, end_measure] when too few of
    them have any independent alignment data at all to trust a location
    anywhere in the window -- as opposed to _find_alignment_anomalies, which
    flags ONE measure's span as implausible relative to good neighbours.

    Denominator is measures with at least one PITCHED note in the window,
    not every measure in it: alignment_ranges only ever contains measures
    DTW matched a pitch to (rests have none), so counting rest-only measures
    against coverage would make a genuinely well-aligned take with real
    rests look artificially sparse. Declines (returns []) with fewer than 4
    playable measures in the window -- a ratio computed over 1-3 measures
    isn't a meaningful signal either way.
    """
    if start_measure is None or end_measure is None or end_measure < start_measure:
        return []
    playable = {
        int(m["number"]) for m in score.get("measures", [])
        if isinstance(m.get("number"), int) and start_measure <= m["number"] <= end_measure
        and any(n.get("pitch") for n in m.get("notes", []))
    }
    if len(playable) < 4:
        return []
    covered = {
        int(r["measure"]) for r in (alignment_ranges or [])
        if r.get("measure") is not None and start_measure <= r["measure"] <= end_measure
    } & playable
    if len(covered) / len(playable) >= _MIN_COVERAGE_RATIO:
        return []
    return sorted(playable)


def assess_quality(
    score: dict, events: list[dict], aligned: list[dict],
    alignment_ranges: list[dict],
    pages_read: int | None = None, pages_total: int | None = None,
    has_repeats: bool = False, first_repeat_measure: int | None = None,
    listening_pages_read: int | None = None,
    tempo_bpm: float | None = None, beats_per_measure: int | None = None,
    start_measure: int | None = None, end_measure: int | None = None,
) -> dict:
    """
    Trust plus an explicit statement of what was NOT analysed.

    `reasons` already described why confidence might be low. `coverage` answers a
    different and blunter question the student actually needs: which measures and
    pages were examined at all. Presenting a page-1 analysis of a three-page piece
    as if it were the whole thing is the failure this exists to prevent.
    """
    # Gemini is always present (required upstream) — quality depends on CREPE + score
    reasons: list[str] = []
    if len(score.get("measures", [])) < 2:
        reasons.append("Score could not be parsed — measure timestamps are approximate.")
    if len(events) < 8:
        reasons.append("Few audio events detected — recording may be very short or quiet.")
    if len(aligned) < 4:
        reasons.append("Few events aligned to score measures — timestamp accuracy limited.")

    # Catches the DTW-corridor-collapse failure mode (see _dtw_path's band
    # comment): a bad alignment can still produce a plausible-looking flag
    # count while dumping most of one measure's audio onto the wrong place.
    # Unlike compare_and_coach_claude's own internal timeline gate (which
    # silently swaps in an even-distribution fallback for flag placement),
    # this does not touch alignment_ranges/audioAlignment itself — it only
    # reports honestly that specific measures' localization is unreliable,
    # since audioAlignment is sent to the student-facing coaching chat
    # (ask-coach) exactly as produced here.
    anomalous_measures = _find_alignment_anomalies(alignment_ranges, tempo_bpm, beats_per_measure)
    if anomalous_measures:
        where = f"measure {anomalous_measures[0]}" if len(anomalous_measures) == 1 else (
            "measures " + ", ".join(str(m) for m in anomalous_measures))
        reasons.append(
            f"The audio-to-score alignment produced an implausible duration for "
            f"{where} — performance localization there may be unreliable.")

    # A different gap from the one above: not one measure's span looking
    # implausible relative to good neighbours, but too little of the window
    # having any independent alignment data for "good neighbours" to mean
    # anything (e.g. 1 of 24 measures covered). _find_alignment_anomalies
    # stays silent there -- a single data point is never a statistical
    # outlier -- so this is computed separately and OR'd into the same
    # unreliable-measures list rather than folded into that check's own
    # threshold.
    coverage_gap_measures = _find_coverage_gaps(score, alignment_ranges, start_measure, end_measure)
    unreliable_measures = sorted(set(anomalous_measures) | set(coverage_gap_measures))
    if coverage_gap_measures:
        where = (f"measure {coverage_gap_measures[0]}" if len(coverage_gap_measures) == 1 else
                 f"measures {coverage_gap_measures[0]}-{coverage_gap_measures[-1]}")
        reasons.append(
            f"The audio-to-score alignment independently confirmed too few measures in "
            f"{where} to localize feedback there with confidence.")

    measures = sorted({int(r["measure"]) for r in (alignment_ranges or [])
                       if r.get("measure") is not None})
    caveats: list[str] = []
    if anomalous_measures:
        where = f"measure {anomalous_measures[0]}" if len(anomalous_measures) == 1 else (
            "measures " + ", ".join(str(m) for m in anomalous_measures))
        caveats.append(
            f"Timing for {where} could not be reliably placed in the recording "
            f"(the aligned span was far longer than the rest of the piece). "
            f"Measure-specific feedback there should be treated with caution; "
            f"score-based practice suggestions are unaffected.")
    if coverage_gap_measures:
        where = (f"measure {coverage_gap_measures[0]}" if len(coverage_gap_measures) == 1 else
                 f"measures {coverage_gap_measures[0]}-{coverage_gap_measures[-1]}")
        caveats.append(
            f"Too few measures in {where} could be independently confirmed against the "
            f"recording (the audio-to-score alignment covered less than half of them). "
            f"Measure-specific feedback there should be treated with caution; "
            f"score-based practice suggestions are unaffected.")
    # `is not None`, NOT a truthiness test. pages_read is an int, so a plain
    # `and pages_read` treats ZERO pages read as "unknown" and skips the caveat —
    # meaning the WORST coverage produced the quietest output. That is the exact
    # shape of failure this function exists to prevent: a score read that failed
    # outright (oversized multi-image request, 429, unparseable JSON) returns no
    # measures, _pages_covered() returns 0, the run continues on synthesized
    # skeleton measures, and the student was told nothing.
    if pages_total and pages_read is not None and pages_read < pages_total:
        caveats.append(
            f"This analysis covers {pages_read} of {pages_total} uploaded score "
            f"pages. Anything on the remaining pages was not examined.")
    # A second, separate coverage question: the READER (Claude) and the LISTENER
    # (Gemini) see the score independently, and Gemini is the one that authors the
    # flags. Pages the reader parsed but the listener never saw still bound what
    # the flags can possibly cover, so a full `pages_read` must not be allowed to
    # speak for it. None means "no visual score was inlined at all by design"
    # (MusicXML, or no score) — that is not partial coverage and gets no caveat.
    if pages_total and listening_pages_read is not None and listening_pages_read < pages_total:
        caveats.append(
            f"The recording itself was compared against only {listening_pages_read} of "
            f"{pages_total} uploaded score pages, so problems on the remaining pages "
            f"may have been missed entirely or attributed to the wrong measure.")
    if has_repeats:
        where = f"measure {first_repeat_measure}" if first_repeat_measure else "a repeat"
        caveats.append(
            f"This score contains a repeat at {where}. Repeats are not expanded yet, "
            f"so if you played it, measure numbers after that point may be offset.")

    # D1: the score reader marks a measure `unresolved` when it could not read it
    # reliably (independent reads disagreed, or it failed deterministic music
    # validation, and a targeted re-read still couldn't settle it). Derived
    # independently from `score` here — NOT read from compare_and_coach_claude's
    # module-level channel — so this caveat is correct even on a call path that
    # never reaches compare_and_coach_claude at all. The main pipeline does not
    # refuse on this (reference audio does; that is separate and unchanged): the
    # student still gets every trustworthy measure's feedback, but is told
    # explicitly which measures were skipped and why, rather than silently
    # receiving thinner feedback.
    unresolved_measures = sorted({
        int(m["number"]) for m in score.get("measures", [])
        if m.get("unresolved") and m.get("number") is not None
    })
    if unresolved_measures:
        if len(unresolved_measures) == 1:
            where, subj, obj = f"measure {unresolved_measures[0]}", "it", "it"
        else:
            where = "measures " + ", ".join(str(n) for n in unresolved_measures)
            subj, obj = "they", "them"
        caveats.append(
            f"The score reader could not reliably read {where} — independent reads "
            f"of the page disagreed, or {subj} failed a music-notation check, and a "
            f"closer look still couldn't settle {obj}. Feedback that depends on the "
            f"notes being read correctly was skipped for {where}, rather than risk "
            f"telling you something wrong about notes we never actually read.")

    quality = {
        "trust": "high" if not reasons else "medium",
        "canProceed": True,
        "reasons": reasons,
        "coverage": {
            "measures_analysed": [measures[0], measures[-1]] if measures else None,
            "pages_analysed": pages_read,
            "pages_total": pages_total,
            "listening_pages_analysed": listening_pages_read,
            "unresolved_measures": unresolved_measures,
            "unreliable_measures": unreliable_measures,
            "caveats": caveats,
        },
    }
    return quality


def post_webhook(webhook_url: str, webhook_secret: str | None, payload: dict, anon_key: str | None = None) -> None:
    import httpx
    try:
        headers = {"Content-Type": "application/json"}
        if webhook_secret:
            headers["x-webhook-secret"] = webhook_secret
        if anon_key:
            headers["Authorization"] = f"Bearer {anon_key}"
            headers["apikey"] = anon_key
        with httpx.Client(timeout=30) as client:
            resp = client.post(webhook_url, json=payload, headers=headers)
            print(f"[post_webhook] status={resp.status_code}")
            if resp.status_code >= 400:
                print(f"[post_webhook] body={resp.text[:200]}")
    except Exception as e:
        print(f"[post_webhook] failed: {e}")


# ── Analysis v2 (staging-only, feature-flagged) ────────────────────────────
#
# MEDIANT_ANALYSIS_V2_ENABLED (default unset/off): a runtime env flag,
# read fresh (not module-level) for the same reason MEDIANT_SCORE_ENGINE is —
# a redeploy with a new env value must take effect without relying on
# cold-start timing. When off, run_full_analysis is byte-for-byte what it
# was before this flag existed. When on, run_full_analysis delegates to
# _run_analysis_v2 below and returns immediately after — none of the
# existing CREPE/DTW/Claude-coaching logic runs, so there is no interleaving
# risk between the two paths.
#
# This is the integration target of "MEDIANT — Integrate page-omr + Deskew
# Into Staging" (2026-10-31) and this week's local_e2e_integration_harness.py
# work: page-omr -> Basic Pitch -> Parangonar, with the per-piece tempo
# bound and the Basic-Pitch onset-evidence gate carried over unchanged from
# the harness — now via alignment_helpers.py (max_bp_for_piece/
# bp_onset_support extracted there, 2026-11-09, after a live staging
# request found local_e2e_integration_harness.py itself unmountable: its own
# module-level imports pull in score_conditioned_error_classifier ->
# harpset_evaluation, same class of gap BP_PY/BP_SCRIPT had). Still imported,
# not reimplemented — see MEDIANT — EXECUTE LIMITED STAGING CANARY, Task 1
# ("reuse existing functions... do not duplicate").
#
# Deployment gap found directly while writing this (2026-11-08), closed
# directly while fixing it (2026-11-09, see MEDIANT_BUILD_ANALYSIS_V2 above
# the image definition): BP_PY used to be a hardcoded path into a LOCAL dev
# machine's isolated venv, and this image's .pip_install list did not
# install partitura/parangonar/Basic Pitch at all. Fixed by: (1) the
# MEDIANT_BUILD_ANALYSIS_V2 image block above, which adds partitura +
# parangonar to the main image and a dedicated /opt/mediant-bp/ venv with
# basic-pitch[onnx] (see that block's comment for why ONNX, not the
# CoreML/TF backend basic-pitch picks on other platforms); (2) BP_PY/
# BP_SCRIPT moved out of score_conditioned_error_classifier.py into
# basic_pitch_runner.py, a small module with no import-time dependency on
# harpset_evaluation/partitura/parangonar/sklearn, env-configurable via
# MEDIANT_BP_PYTHON (set by that same image block). Every boundary below
# that touches one of these is still wrapped in try/except, so a container
# built WITHOUT MEDIANT_BUILD_ANALYSIS_V2 set still degrades to an honest
# "unavailable" rather than crashing — this flag remains safe to turn on in
# any staging deploy regardless of which image variant is behind it.
def _run_analysis_v2(payload: dict) -> None:
    """
    Staging-only alternate analysis path. Never sets performanceErrorAssessment
    to anything but "unavailable" — this path has no validated wrong-note /
    missing-note / timing-error detector (see AUDIO_PIPELINE_AUDIT.md: the
    score-conditioned classifier is STOP, and the bare adapter's false-positive
    rate is far too high). It never calls compare_and_coach_claude — there is
    no issue data to feed it that wouldn't be synthesized, and synthesizing
    issue strings to produce non-empty coaching is explicitly disallowed —
    so `flags` is always []. Score-reading and alignment results ARE real and
    are retained, with their own explicit status fields, never folded into a
    pass/fail performance grade.

    Processes every uploaded page (payload["score_urls"], falling back to the
    single score_url), not just the first — see "MEDIANT — Engineering
    Directive: Multi-Page Score Recognition". Each page is read once by
    score_pages_with_page_omr; its already-computed per-page kern output is
    then combined into one continuous note_array for alignment, rather than
    re-running inference a second time on page 1 alone.

    Also computes scorePracticeInsights — deterministic, score-only practice
    targets (large melodic leaps, dense passages, chord/multi-voice
    complexity) via score_practice_analysis.analyze_score_for_practice. This
    is never performance evidence and never feeds flags/parsedScoreNotes —
    see "MEDIANT — Build Score-Grounded Practice Recommendations".
    """
    import httpx
    import os as _os
    import tempfile as _tf

    take_id          = payload["take_id"]
    webhook_url      = payload["webhook_url"]
    webhook_secret   = payload.get("webhook_secret")
    webhook_anon_key = payload.get("webhook_anon_key")
    video_url        = payload.get("video_url")
    score_url        = payload.get("score_url")
    score_mime       = payload.get("score_mime_type", "")
    score_path       = payload.get("score_path")

    debug_steps: list[str] = ["analysis_v2: enabled"]
    score_dict: dict = {"key_signature": None, "time_signature": None, "tempo_marking": None, "measures": []}
    alignment_ranges: list[dict] = []
    completeness_result: dict = {
        "pages_total": None, "pages_processed": 0, "partial_error": None,
        "coverage_fraction": None,
        "coverage_source": "unavailable - no verified reference for a real upload",
        "status": "unknown - score reading did not complete",
    }
    alignment_status = "unavailable - alignment not attempted"
    assessment = {"status": "unavailable", "reason": "analysis_v2: starting"}
    score_practice_insights: dict = {
        "status": "unavailable", "reason": "analysis_v2: starting", "targets": [],
    }

    def _finish() -> None:
        time_signature_known = score_dict.get("time_signature") is not None
        post_webhook(webhook_url, webhook_secret, {
            "takeId":                        take_id,
            "score":                         None,
            "flags":                         [],
            "measureLayout":                 score_dict if score_dict.get("measures") else None,
            "audioAlignment":                alignment_ranges or None,
            "analysisQuality":               {"trust": "experimental_v2", "canProceed": False},
            "analysisBackend":               "modal+page_omr+basic_pitch+parangonar (v2, experimental)",
            "pipelineDebug":                 debug_steps,
            "parsedScoreNotes":              None,
            "scorePath":                     score_path,
            "analysisEvidence":              None,
            "performanceErrorAssessment":    assessment,
            "scoreCompleteness":             completeness_result,
            "alignmentStatus":               alignment_status,
            "meterDependentClaimsAvailable": time_signature_known,
            "scorePracticeInsights":         score_practice_insights,
        }, anon_key=webhook_anon_key)

    try:
        if not score_url or not video_url:
            assessment["reason"] = "analysis_v2 requires both video_url and score_url"
            return _finish()

        # Every uploaded page, in order — not just the first. score_urls is
        # the full signed set (same contract the V1/page_omr path at
        # _score_pipeline uses, see worker.py ~10639); a legacy payload with
        # no score_urls falls back to the single score_url, same as V1.
        score_urls = [u for u in (payload.get("score_urls") or [score_url]) if u]
        pages_total = len(score_urls)
        completeness_result["pages_total"] = pages_total

        with httpx.Client(timeout=120) as client:
            vresp = client.get(video_url, follow_redirects=True)
            vresp.raise_for_status()
            video_bytes = vresp.content

            pages: list[tuple[bytes, str]] = []
            for u in score_urls:
                sresp = client.get(u, follow_redirects=True)
                sresp.raise_for_status()
                pages.append((
                    _normalize_page_orientation(sresp.content),
                    page_mime_from_response(sresp.headers.get("content-type"), score_mime or "image/png"),
                ))
        debug_steps.append(f"v2_download: video={len(video_bytes):,}B "
                            f"score pages={[len(b) for b, _ in pages]}")

        if not pages:
            assessment["reason"] = "analysis_v2: no score page could be downloaded"
            return _finish()

        kind = sniff_score_kind(pages[0][0], score_mime, score_url)
        if kind != "visual":
            assessment["reason"] = f"analysis_v2 only supports visual (image/PDF) scores, got kind={kind}"
            return _finish()

        from page_omr_adapter import score_pages_with_page_omr
        score_dict = score_pages_with_page_omr(pages, 1)
        debug_steps.append(f"v2_page_omr: measures={len(score_dict.get('measures', []))} "
                            f"time_signature={score_dict.get('time_signature')!r} error={score_dict.get('error')}")

        from score_practice_analysis import analyze_score_for_practice
        score_practice_insights = analyze_score_for_practice(score_dict)
        debug_steps.append(
            f"v2_score_practice: status={score_practice_insights['status']} "
            f"targets={len(score_practice_insights.get('targets', []))}"
        )

        completeness_result["pages_processed"] = _pages_covered(score_dict)
        completeness_result["partial_error"] = score_dict.get("partial_error")
        failed_pages = score_dict.get("failed_pages") or []
        if score_dict.get("duplicate_page_warning"):
            debug_steps.append(f"v2_page_omr: {score_dict['duplicate_page_warning']}")
        if score_dict.get("error") or not score_dict.get("measures"):
            assessment["reason"] = f"page-omr score reading failed: {score_dict.get('error')}"
            return _finish()
        if completeness_result["pages_processed"] < pages_total or failed_pages:
            completeness_result["status"] = (
                f"incomplete - page-omr failed to read page(s) {failed_pages} of {pages_total} uploaded"
                if failed_pages else
                f"incomplete - only {completeness_result['pages_processed']} of {pages_total} pages were processed"
            )
        else:
            completeness_result["status"] = (
                f"complete (all {pages_total} page(s) processed, no partial-read signal) - not independently verified"
            )

        try:
            import music21
            # Combine every successfully-read page's ALREADY-COMPUTED kern
            # (score_dict["page_kern"], from the single score_pages_with_
            # page_omr call above) into one continuous Part, instead of
            # re-running deskew/inference a second time on page 1 alone —
            # that would double the model cost and risk the note_array
            # silently disagreeing with the measureLayout actually reported.
            # Verified empirically (scratchpad/verify_combine.py) that
            # appending each page's parsed Measures onto one combined Part
            # and renumbering produces a continuous, monotonic onset_beat
            # across page boundaries.
            combined_part = music21.stream.Part()
            for page_idx in sorted(score_dict.get("page_kern", {})):
                page_m21 = music21.converter.parse(score_dict["page_kern"][page_idx], format="humdrum")
                page_part = page_m21.parts[0] if len(page_m21.parts) else page_m21
                for measure in list(page_part.getElementsByClass("Measure")):
                    combined_part.append(measure)
            for i, m in enumerate(combined_part.getElementsByClass("Measure"), start=1):
                m.number = i
            combined_score = music21.stream.Score()
            combined_score.insert(0, combined_part)

            fd, tmp_path = _tf.mkstemp(suffix=".musicxml")
            _os.close(fd)
            try:
                combined_score.write("musicxml", fp=tmp_path)
                import partitura as pt
                note_array = pt.load_musicxml(tmp_path).note_array()
            finally:
                _os.remove(tmp_path)
            debug_steps.append(f"v2_note_array: {len(note_array)} notes across "
                                f"{len(score_dict.get('page_kern', {}))} page(s)")
            # The canonical score (measureLayout, above) preserves every part
            # and voice page-omr recognized -- see "MEDIANT -- Implement
            # Multi-Voice Score Preservation". Alignment's note_array, by
            # design, still only sees part 0: Parangonar's AudioToScoreMatcher
            # has never been validated against genuinely polyphonic multi-part
            # input, and performanceErrorAssessment already stays "unavailable"
            # regardless of alignment's outcome -- extending alignment's own
            # scope is explicitly out of that directive's Task 4. This note
            # exists so a part/voice the canonical score reports is never
            # silently unaccounted for here.
            distinct_parts = {n.get("part", 0) for meas in score_dict.get("measures", [])
                               for n in meas.get("notes", [])}
            if len(distinct_parts) > 1:
                debug_steps.append(
                    f"v2_note_array: canonical score has {len(distinct_parts)} parts; "
                    f"alignment uses part 0 only (unvalidated for polyphonic multi-part input)")
        except Exception as bridge_err:
            assessment["reason"] = f"score/alignment bridge unavailable in this environment: {bridge_err}"
            debug_steps.append(f"v2_note_array: FAILED {bridge_err}")
            return _finish()

        try:
            from basic_pitch_runner import BP_PY, BP_SCRIPT
        except Exception as imp_err:
            assessment["reason"] = f"Basic Pitch runner unavailable in this environment: {imp_err}"
            return _finish()
        if not _os.path.exists(BP_PY):
            assessment["reason"] = "Basic Pitch execution environment not present in this container"
            debug_steps.append(f"v2_basic_pitch: SKIPPED -- {BP_PY} not found")
            return _finish()

        wav_bytes, _duration = extract_audio_from_video(video_bytes)
        work_dir = _tf.mkdtemp(prefix="mediant_v2_")
        wav_path = _os.path.join(work_dir, "audio.wav")
        with open(wav_path, "wb") as f:
            f.write(wav_bytes)
        import subprocess
        bp_out = _os.path.join(work_dir, "bp.npz")
        bp_proc = subprocess.run([BP_PY, "-c", BP_SCRIPT, wav_path, bp_out],
                                  capture_output=True, text=True, timeout=600)
        if "OK" not in bp_proc.stdout:
            assessment["reason"] = f"Basic Pitch failed: {bp_proc.stderr[-300:]}"
            return _finish()
        import numpy as np
        d = np.load(bp_out)
        bp = {"onset": d["onset"], "times": d["times"]}
        debug_steps.append(f"v2_basic_pitch: onset matrix={bp['onset'].shape}")

        import parangonar as pa
        from alignment_helpers import max_bp_for_piece, bp_onset_support
        import soundfile as sf
        audio, sr = sf.read(wav_path)
        if audio.ndim > 1:
            audio = audio.mean(axis=1)
        audio = audio.astype(np.float32)
        audio_sec = len(audio) / sr
        max_bp = max_bp_for_piece(audio_sec, note_array)
        matcher = pa.AudioToScoreMatcher(max_bp=max_bp)
        alignment = matcher(audio, note_array, sample_rate=sr)
        times = np.array([float(a["performance_time"]) for a in alignment], dtype=float)
        onset_support = bp_onset_support(note_array["pitch"].tolist(), times, bp)
        d_times = np.diff(times)
        unique_frac = len(np.unique(np.round(times, 3))) / max(1, len(times))
        span_frac = ((times.max() - times.min()) / audio_sec) if audio_sec else 0.0
        nonmono = int((d_times < -1e-9).sum())
        degenerate = unique_frac < 0.5 or span_frac < 0.5 or nonmono > 0
        if degenerate:
            alignment_status = "rejected - degenerate alignment"
        elif not onset_support["has_audio_evidence"]:
            alignment_status = "unavailable - insufficient onset evidence"
        else:
            alignment_status = "accepted"
        debug_steps.append(f"v2_alignment: status={alignment_status} "
                            f"aligned_rate={onset_support['aligned_rate']:.2f} "
                            f"null_rate={onset_support['null_rate']:.2f}")
        if len(times):
            alignment_ranges = [{"measure": 1, "start": float(times.min()), "end": float(times.max())}]

        if alignment_status != "accepted":
            assessment["reason"] = (
                f"alignment not accepted ({alignment_status}); performance-error "
                f"detection requires accepted alignment"
            )
            return _finish()

        # Alignment accepted is still not performance-error evidence: no
        # validated wrong-note / missing-note / timing-error detector exists
        # for this pipeline (see docstring). Never upgrade past "unavailable".
        assessment["reason"] = (
            "no validated performance-error detector exists for this pipeline; "
            "alignment succeeded but that is evidence of alignment quality, not of correct playing"
        )

    except Exception as exc:
        debug_steps.append(f"v2_FATAL: {type(exc).__name__}: {exc}")
        assessment = {"status": "unavailable", "reason": f"analysis_v2 error: {exc}"}

    _finish()


# ── Background analysis task ───────────────────────────────────────────────

@app.function(
    image=image,
    # (C1) timeout=890, was 300. This function calls read_score_notes_claude
    # for the score-parsing step — the SAME multi-read + targeted-resolution
    # pipeline generate_reference_audio_background uses (see that function's
    # own comment for the full sizing rationale: 2-3 reads, each over a
    # minute on a dense real page, plus now up to 25 sequential resolution
    # calls capped by _RESOLUTION_CALL_CAP). 300s was sized for the old
    # single-read behaviour; under a misread time signature that pushes
    # every measure to needs_resolution, this path was getting SIGKILLed by
    # Modal mid-run with no webhook ever posted — the take hangs in
    # "analyzing" until nothing rescues it. Matching the reference-audio
    # path's timeout closes that gap.
    timeout=890,
    memory=4096,
    # cpu=2.0: matches the resource profile copista (now the default
    # visual-score engine) was actually benchmarked under on real Modal
    # infrastructure (staging_score_copista/staging_score_page_omr, both
    # cpu=2.0/memory=4096 — see agent_workspace/PAGE_OMR_STAGING_DEPLOYED.md's
    # real $/page figure, which this round's cost report for copista reuses
    # the same rate basis from). Without an explicit cpu= here, this
    # function previously ran under Modal's default allocation, which the
    # benchmark was never measured against — this keeps the real cost
    # claim grounded in a profile that was actually measured, not assumed.
    cpu=2.0,
)
def run_full_analysis(payload: dict) -> None:
    """
    Full async pipeline: CREPE → score parsing → Gemini eval → Claude coaching → webhook.
    Called via .spawn() so it runs detached from the dispatcher.
    """
    import httpx
    from collections import defaultdict

    take_id             = payload["take_id"]
    webhook_url         = payload["webhook_url"]
    webhook_secret      = payload.get("webhook_secret")
    webhook_anon_key    = payload.get("webhook_anon_key")
    video_url           = payload.get("video_url")
    video_mime          = payload.get("video_mime_type", "video/mp4")
    score_url           = payload.get("score_url")
    score_mime          = payload.get("score_mime_type", "")
    score_path          = payload.get("score_path")          # stable storage path for cache key
    cached_score_notes  = payload.get("cached_score_notes")  # pre-parsed notes from Supabase cache
    reference_midi_url  = payload.get("reference_midi_url")  # optional signed URL
    instrument          = payload.get("instrument", "instrument")
    piece_title         = payload.get("piece_title", "this piece")
    composer            = payload.get("composer", "the composer")
    time_sig            = payload.get("time_sig", "4/4")
    declared_bpm        = parse_marked_bpm(payload.get("declared_bpm"))
    start_measure       = int(payload.get("start_measure", 1))
    end_measure         = payload.get("end_measure")
    gemini_key          = payload.get("gemini_api_key")
    anthropic_key       = payload.get("anthropic_api_key")
    user_note           = (payload.get("user_note") or "").strip()[:800]
    debug_steps: list[str] = []  # pipeline step log for diagnostics
    parsed_score_notes: dict | None = None  # freshly parsed notes to cache via webhook

    # P0 cost-control fix, 2026-11-26: one budget per analysis, shared across
    # every paid Claude/Gemini call this take makes (Gemini video eval, the
    # score-reading reads + their disagreement-resolution calls, and the
    # final coaching call). See PaidCallBudget's own docstring for why this
    # is thread-safe against the real parallelism in this pipeline (3
    # concurrent score reads, up to MEDIANT_MAX_RESOLUTION_CALLS concurrent
    # resolution calls).
    paid_call_budget = PaidCallBudget(MEDIANT_MAX_ANALYSIS_SPEND_USD)

    # MEDIANT_ANALYSIS_V2_ENABLED (default off): see _run_analysis_v2 above.
    # Read fresh, same reasoning as MEDIANT_SCORE_ENGINE just above it in this
    # file — a redeploy with a new env value must take effect without
    # relying on cold-start timing. When unset/false, nothing below this
    # check changes: this IS the existing production behavior, unmodified.
    if (os.environ.get("MEDIANT_ANALYSIS_V2_ENABLED", "").strip().lower() in ("1", "true", "on")):
        _run_analysis_v2(payload)
        return

    try:
        num, denom = map(int, time_sig.split("/"))
        is_compound = num % 3 == 0 and num // 3 >= 2 and denom >= 8
        bpm_int = num // 3 if is_compound else num
    except Exception:
        bpm_int = 4

    try:
        from concurrent.futures import ThreadPoolExecutor
        # Force numpy's full import chain to finish HERE, in the main
        # thread, before the pool below starts _crepe_pipeline and
        # _score_pipeline concurrently — both do their own lazy
        # `import numpy as np` internally (run_beat_tracking,
        # dewarp_row, compute_row_readability, ...). numpy's submodule
        # imports (numpy.lib -> numpy.matrixlib -> numpy.linalg ->
        # numpy._typing) are not guaranteed thread-safe: on a cold
        # container where numpy has never been imported yet in this
        # process, two threads racing to import it for the first time
        # at nearly the same instant can have one thread observe
        # another's partially-initialized submodule and crash with
        # "cannot import name 'NDArray' from partially initialized
        # module 'numpy._typing' (most likely due to a circular
        # import)" — confirmed live in production on take
        # 24294c2c-e0cd-40e0-aff5-6da5287b10f4, which lost its entire
        # analysis to this exact traceback. A single eager import here
        # makes every later `import numpy` in either pool thread a
        # cache hit against sys.modules — no import machinery runs
        # again, so there is nothing left to race on.
        import numpy  # noqa: F401

        # ── Step 1: Download video ─────────────────────────────────────────
        print(f"[run_full_analysis] downloading video for take {take_id}")
        with httpx.Client(timeout=120) as client:
            vresp = client.get(video_url, follow_redirects=True)
            vresp.raise_for_status()
            video_bytes = vresp.content
        print(f"[run_full_analysis] video: {len(video_bytes):,} bytes")

        if not gemini_key:
            raise RuntimeError("GOOGLE_AI_API_KEY not provided — Gemini audio analysis is required")

        # ── Steps 2-4 in parallel: CREPE + Gemini upload + score download ─
        # These three pipelines are fully independent after the video download.
        # Running them concurrently cuts total time by ~50% (Gemini upload/poll
        # used to block CREPE for 30-60s on a warm file).

        def _crepe_pipeline():
            wav_b, dur = extract_audio_from_video(video_bytes)
            bts = run_beat_tracking(wav_b, estimated_bpm=declared_bpm)
            evts = run_pitch_tracking(wav_b, guide_times=bts["beat_times"], instrument=instrument)
            return wav_b, dur, bts, evts

        # How many score pages the LISTENING pass actually saw. Gemini authors the
        # flags, so this — not the reader's page count — bounds what the flags can
        # cover. None means "no visual score was inlined by design" (MusicXML, or no
        # score at all), which is not partial coverage; an int is a real count and is
        # allowed to raise a caveat. Written by the pipeline thread, read only after
        # the pool has joined.
        listening_pages_read: int | None = None

        def _gemini_pipeline():
            nonlocal listening_pages_read
            print("[run_full_analysis] uploading video to Gemini Files API")
            uri = upload_video_to_gemini(video_bytes, video_mime, gemini_key)
            # Download EVERY uploaded score page for simultaneous comparison, in
            # order (visual formats only). Same fallback rules as the reader:
            # score_urls when the dispatch signed the whole set, otherwise the
            # single score_url. Gemini used to get page 1 alone, which meant the
            # flag author saw one page while the coverage banner — derived from the
            # reader — happily reported 3 of 3.
            sc_pages: list[tuple[bytes, str]] = []
            urls = payload.get("score_urls") or ([score_url] if score_url else [])
            if urls:
                try:
                    with httpx.Client(timeout=90) as cl:
                        for u in urls:
                            if not u:
                                continue
                            sr = cl.get(u, follow_redirects=True)
                            sr.raise_for_status()
                            sc_pages.append((sr.content, page_mime_from_response(
                                sr.headers.get("content-type"), score_mime or "image/png")))
                    kind = sniff_score_kind(sc_pages[0][0], score_mime, score_url) if sc_pages else "unknown"
                    if kind == "visual":
                        # "visual" covers PNG, JPEG, TIFF, and PDF (sniff_score_kind returns
                        # "visual" for PDFs). Gemini inlineData accepts application/pdf natively.
                        sc_pages, dropped = cap_inlined_pages(sc_pages)
                        if dropped:
                            print(f"[_gemini_pipeline] inline byte cap hit — {dropped} page(s) NOT sent")
                        listening_pages_read = len(sc_pages)
                        print(f"[_gemini_pipeline] score included: {len(sc_pages)} page(s), "
                              f"{sum(len(b) for b, _ in sc_pages):,}B, "
                              f"mimes={[m for _, m in sc_pages]}")
                    else:
                        # A MusicXML/MXL score is still never inlined.
                        sc_pages = []
                        print(f"[_gemini_pipeline] score kind={kind} — not visual, skipping inline")
                except Exception as e:
                    print(f"[_gemini_pipeline] score download failed (continuing without): {e}")
                    sc_pages = []
                    # Only claim partial LISTENING coverage when a visual score was
                    # expected — a failed MusicXML fetch was never going to be inlined.
                    if is_visual_score(score_mime, score_url):
                        listening_pages_read = 0
            return evaluate_with_gemini(
                uri, video_mime, instrument,
                piece_title, composer, start_measure, end_measure, gemini_key,
                user_note=user_note,
                score_pages=sc_pages or None,
                budget=paid_call_budget,
            )

        def _score_pipeline():
            s: dict = {"key_signature": None, "time_signature": None, "tempo_marking": None, "measures": []}
            ps_notes = None
            if not score_url:
                return s, ps_notes, _pages_covered(s)

            # Score-reading engine: defaults to copista, not Claude vision, as
            # of "MEDIANT — P0: Make First-Time Sheet-Music Analysis
            # Affordable" (2026-11-29) — a real production probe measured a
            # from-scratch Claude-vision read of a dense, never-before-seen
            # photo at $0.6-1.5+ for ONE piece, which alone exceeds the
            # $0.25/take ceiling, while copista costs Modal CPU time only (no
            # paid API call). MEDIANT_SCORE_ENGINE=page_omr is a staging-only
            # Modal deployment setting (not a request/payload field — the
            # frontend API contract is unchanged) that switches to the
            # page-omr+deskew adapter instead; MEDIANT_SCORE_ENGINE=
            # claude_vision is the explicit escape hatch back to the old
            # default (manual A/B check or emergency rollback) — any other
            # unrecognized value also falls through to Claude vision below,
            # same fail-safe posture as before this change. See
            # agent_workspace/PAGE_OMR_DESKEW_FULL_VALIDATION.md and this
            # round's validation report (Home Alone/cello/trumpet fixtures)
            # for what each engine's accuracy is built on. Read fresh (not
            # module-level) so a redeploy with a new env value takes effect
            # without relying on cold-start timing.
            import os
            score_engine = (os.environ.get("MEDIANT_SCORE_ENGINE") or "copista").strip().lower()
            using_page_omr = score_engine == "page_omr"
            using_copista = score_engine == "copista"

            # Cache short-circuit BEFORE any download. cached_score_notes is only ever
            # populated for visual (pdf/image) scores — see the analyze-performance edge
            # function's cache lookup, gated on scoreMimeType matching pdf|image — and it
            # already carries whatever x_pct/y_pct measure positions were computed the
            # first time this score was read (they were merged into the same dict that
            # got cached). A cache hit therefore needs neither the page images nor a
            # fresh Gemini position call: it must not download or read anything. Coverage
            # is still derived from the cached measures' `page` values, not from "0 files
            # downloaded" — a cache hit that covers every page must not read as a miss.
            #
            # Model-version-aware cache identity: score_cache is keyed only by the
            # photo's content hash (score_path), shared across whichever engine
            # last wrote it — toggling MEDIANT_SCORE_ENGINE does not change that key.
            # A cache row is only trusted here when its own "source" field agrees
            # with the engine currently selected (page-omr's adapter always sets
            # "source": "page_omr", copista's always sets "source": "copista";
            # every existing source value — "claude_vision", "claude_vision_partial",
            # "music21" — is what "not using either experimental engine" means). A
            # mismatch re-downloads and re-reads fresh with the CURRENT engine
            # rather than silently serving a different engine's cached result.
            if cached_score_notes and cached_score_notes.get("measures"):
                if score_cache_matches_engine(cached_score_notes, score_engine):
                    return cached_score_notes, ps_notes, _pages_covered(cached_score_notes)
                print(f"[run_full_analysis] score_cache hit ignored — cached source="
                      f"{cached_score_notes.get('source')!r} does not match selected "
                      f"engine ({score_engine!r}); re-reading fresh")

            # Download every uploaded page, in order. Task 1 signs the full ordered set
            # as score_urls; a legacy client (or a run where signing some pages failed)
            # sends score_urls: null, in which case we fall back to the single score_url.
            urls = payload.get("score_urls") or [score_url]
            pages: list[tuple[bytes, str]] = []
            print(f"[run_full_analysis] downloading {len(urls)} score page(s)")
            with httpx.Client(timeout=90) as client:
                for u in urls:
                    if not u:
                        continue
                    try:
                        sresp = client.get(u, follow_redirects=True)
                        sresp.raise_for_status()
                        # Each page declares its OWN type — see page_mime_from_response.
                        # score_mime is only the first uploaded file's type and a mixed
                        # upload would otherwise mislabel every later page.
                        #
                        # Orientation is normalized HERE, once, before these bytes go
                        # anywhere — see _normalize_page_orientation's docstring for why
                        # every downstream consumer depends on this running first.
                        pages.append((_normalize_page_orientation(sresp.content), page_mime_from_response(
                            sresp.headers.get("content-type"), score_mime)))
                    except Exception as e:
                        print(f"[run_full_analysis] failed to download score page: {e}")
            if not pages:
                return s, ps_notes, _pages_covered(s)
            print(f"[run_full_analysis] score: {sum(len(b) for b, _ in pages):,} bytes "
                  f"across {len(pages)} page(s), mimes={[m for _, m in pages]}")
            kind = sniff_score_kind(pages[0][0], score_mime, score_url)
            print(f"[run_full_analysis] score kind: {kind}")
            if kind in ("xml", "mxl"):
                # A MusicXML/MXL document is one file, not one-page-per-photo — only
                # the first downloaded page applies here.
                res = parse_score_document(pages[0][0], start_measure, instrument)
                if not res.get("error") and res.get("measures"):
                    s = res
            elif kind == "visual" and using_page_omr:
                # Staging engine — no Claude fallback chained on failure: this
                # path exists to measure page-omr+deskew on its own, not to
                # blend with the existing path (that would make Task 3's
                # staging comparison unreadable and silently double cost on
                # every page-omr failure). A failure here surfaces as a
                # structured error on `s`, same contract as the music21/
                # claude_vision branches above/below.
                from page_omr_adapter import score_pages_with_page_omr
                res = score_pages_with_page_omr(pages, start_measure)
                if res.get("measures"):
                    s = res
                    ps_notes = res
                elif res.get("error"):
                    s = {**s, "error": res["error"]}
            elif kind == "visual" and using_copista:
                # Experimental engine — same posture as the page-omr branch above:
                # no Claude fallback chained on failure, so a copista failure
                # surfaces as a structured error rather than silently blending
                # with the default path. See copista_adapter.py's docstring for
                # what this engine is and the comparison it's built on.
                res = score_pages_with_copista(pages, start_measure, instrument)
                if res.get("measures"):
                    s = res
                    ps_notes = res
                elif res.get("error"):
                    s = {**s, "error": res["error"]}
            elif kind == "visual" and anthropic_key:
                res = read_score_notes_claude(pages, start_measure, instrument, time_sig, anthropic_key,
                                               end_measure=end_measure, budget=paid_call_budget)
                if res.get("measures"):
                    s = res
                    ps_notes = res
                elif res.get("error"):
                    s = {**s, "error": res["error"]}
            # For any visual score, get exact measure positions from Gemini.
            #
            # The count of FILES decides how to merge them, NOT the count of pages.
            # One file can still contain many pages: a single multi-page PDF gives
            # Claude every page (it stamps pg=1,2,3…) but gives the position call one
            # document, which comes back as one flat map with no page dimension.
            # Keying that flat map by page would match only the measures Claude marked
            # pg=1 and leave every later measure with no x_pct/y_pct at all — after
            # which Analysis.jsx takes its exact-positions branch and snaps those
            # flags onto page 1. So: one file → apply the single map to every measure
            # (the behaviour that was already correct before this branch); several
            # files → each file IS one page image, and its coordinates are only
            # meaningful inside its own page's frame.
            if kind == "visual" and gemini_key and s.get("measures"):
                if len(pages) == 1:
                    positions = get_measure_positions_gemini(pages[0][0], pages[0][1], gemini_key, budget=paid_call_budget)
                    for m in s["measures"]:
                        pos = positions.get(m["number"])
                        if pos:
                            m["x_pct"], m["y_pct"] = pos
                else:
                    positions_by_page: dict[int, dict[int, tuple[float, float]]] = {}
                    for idx, (pg_bytes, pg_mime) in enumerate(pages, start=1):
                        positions = get_measure_positions_gemini(pg_bytes, pg_mime, gemini_key, budget=paid_call_budget)
                        if positions:
                            positions_by_page[idx] = positions
                    for m in s["measures"]:
                        pos = positions_by_page.get(m.get("page", 1), {}).get(m["number"])
                        if pos:
                            m["x_pct"], m["y_pct"] = pos
            return s, ps_notes, _pages_covered(s)

        with ThreadPoolExecutor(max_workers=3) as pool:
            crepe_fut  = pool.submit(_crepe_pipeline)
            gemini_fut = pool.submit(_gemini_pipeline)
            score_fut  = pool.submit(_score_pipeline)

            wav_bytes, video_duration, beats, raw_events = crepe_fut.result()
            debug_steps.append(f"audio_extracted: {len(wav_bytes):,}B duration={video_duration:.1f}s")
            debug_steps.append(f"beat_tracking: tempo={beats['tempo_bpm']:.1f}bpm beats={len(beats['beat_times'])}")
            debug_steps.append(f"pitch_tracking: {len(raw_events)} events (CREPE)")

            try:
                gemini_assessment = gemini_fut.result()
                debug_steps.append(
                    f"gemini: intonation={len(gemini_assessment.get('intonation_issues',[]))} "
                    f"rhythm={len(gemini_assessment.get('rhythm_issues',[]))} "
                    f"wrong_notes={len(gemini_assessment.get('wrong_notes_cracks',[]))}"
                )
                print(f"[run_full_analysis] Gemini assessment complete: "
                      f"{len(gemini_assessment.get('intonation_issues', []))} intonation, "
                      f"{len(gemini_assessment.get('rhythm_issues', []))} rhythm")
            except Exception as gemini_err:
                debug_steps.append(f"gemini: FAILED {gemini_err}")
                raise

            score, parsed_score_notes_inner, pages_read = score_fut.result()
            if parsed_score_notes_inner:
                parsed_score_notes = parsed_score_notes_inner
            total_m = len(score.get("measures", []))
            _score_err = score.get("error")
            debug_steps.append(
                f"score_parse: {total_m} measures, {pages_read} page(s) read"
                + (f" — FAILED: {_score_err}" if _score_err else "")
            )

        # Change 4: cross-validate Gemini measure numbers against parsed score range
        gemini_assessment, n_discarded = validate_gemini_measures(gemini_assessment, score)
        if n_discarded:
            debug_steps.append(f"gemini_validate: discarded {n_discarded} out-of-range measure refs")

        # Score-based practice suggestions (large leaps, dense passages, chord/
        # multi-voice complexity) — deterministic, score-only, never performance
        # evidence. Reuses the `score` dict this pipeline already parsed above
        # (read_score_notes_claude/page_omr/parse_score_document all return the
        # same canonical shape analyze_score_for_practice expects — see its
        # docstring in score_practice_analysis.py); no second score read, no
        # extra model call. Added alongside V1's real flags/performanceErrorAssessment,
        # never replacing them. See "MEDIANT — Build Score-Grounded Practice
        # Recommendations" and _run_analysis_v2 above, which computes the same
        # thing on the experimental path.
        # Isolated: a failure in this score-only add-on must never interrupt
        # V1's real flags, coaching, or webhook delivery below. On any
        # exception, fall back to an honest "unavailable" result and record
        # the error in the same debug_steps log already used for every other
        # pipeline stage, instead of letting it propagate into the outer
        # try/except (which would post an error-only webhook and drop V1's
        # already-computed flags/score entirely).
        try:
            from score_practice_analysis import analyze_score_for_practice
            score_practice_insights = analyze_score_for_practice(score)
            debug_steps.append(
                f"score_practice: status={score_practice_insights['status']} "
                f"targets={len(score_practice_insights.get('targets', []))}"
            )
        except Exception as practice_err:
            score_practice_insights = {
                "status": "unavailable",
                "reason": f"score_practice_analysis raised: {practice_err}",
                "targets": [],
            }
            debug_steps.append(f"score_practice: FAILED {practice_err}")

        # Time signature: the value the student typed WINS over the vision read.
        # The reader is a probabilistic look at a photo — it returned 2/4 for a
        # page that plainly reads 3/4, and a wrong beats-per-measure corrupts the
        # beat axis, the timeline and every derived measure number. The student is
        # looking at the actual sheet music, so their answer is the better prior.
        # The read is only consulted when no usable value was supplied.
        _user_ts = (time_sig or "").strip()
        detected_ts = score.get("time_signature")
        chosen_ts, ts_source = (None, None)
        _ts_parts = _user_ts.split("/")
        _ts_valid = (len(_ts_parts) == 2
                     and _ts_parts[0].strip().isdigit() and _ts_parts[1].strip().isdigit()
                     and int(_ts_parts[0].strip()) > 0 and int(_ts_parts[1].strip()) > 0)
        if _ts_valid:
            chosen_ts, ts_source = _user_ts, "form"
            if detected_ts and str(detected_ts).replace(" ", "") != _user_ts.replace(" ", ""):
                print(f"[run_full_analysis] score read said time_sig={detected_ts!r} but the "
                      f"form says {_user_ts!r} — using the form")
                debug_steps.append(f"time_sig: form={_user_ts} overrode score read={detected_ts}")
            score["time_signature"] = _user_ts
        elif detected_ts:
            chosen_ts, ts_source = str(detected_ts), "score"
        if chosen_ts:
            try:
                ts_num, ts_denom = map(int, chosen_ts.split("/"))
                is_cpd = ts_num % 3 == 0 and ts_num // 3 >= 2 and ts_denom >= 8
                bpm_int = ts_num // 3 if is_cpd else ts_num
                debug_steps.append(f"bpm_int: {chosen_ts} (from {ts_source}) → bpm_int={bpm_int}")
                print(f"[run_full_analysis] bpm_int={bpm_int} from {ts_source} time_sig={chosen_ts}")
            except Exception:
                pass

        # Measure range: the form bounds the score, not the other way round. A
        # read that hallucinates measures outside what the student says they
        # played must not widen the window DTW aligns against.
        if score.get("measures"):
            _before = len(score["measures"])
            _lo, _hi = start_measure, (end_measure or None)
            score["measures"] = [
                m for m in score["measures"]
                if isinstance(m.get("number"), int)
                and m["number"] >= _lo and (_hi is None or m["number"] <= _hi)
            ] or score["measures"]
            if len(score["measures"]) != _before:
                debug_steps.append(
                    f"score_window: kept {len(score['measures'])}/{_before} measures "
                    f"inside m.{_lo}-{_hi if _hi else 'end'}")
                print(f"[run_full_analysis] score windowed to the form's range "
                      f"m.{_lo}-{_hi}: {len(score['measures'])}/{_before} measures")

        events_with_measures = assign_events_to_measures(raw_events, beats["beat_times"], bpm_int, start_measure)

        # ── Reference MIDI (optional, fast) ───────────────────────────────
        ref_notes: list[dict] = []
        if reference_midi_url:
            try:
                print("[run_full_analysis] downloading reference MIDI")
                with httpx.Client(timeout=60) as client:
                    rresp = client.get(reference_midi_url, follow_redirects=True)
                    rresp.raise_for_status()
                    ref_midi_bytes = rresp.content
                ref_notes = parse_reference_midi(ref_midi_bytes, start_measure)
                debug_steps.append(f"reference_midi: {len(ref_notes)} notes")
            except Exception as ref_err:
                print(f"[run_full_analysis] reference MIDI error (non-fatal): {ref_err}")
                debug_steps.append(f"reference_midi: error={ref_err}")

        # ── Step 4: Assign events to measures ─────────────────────────────
        # Priority order for alignment (most → least accurate):
        #   1. Reference MIDI DTW  — pitch + real timing from a canonical recording
        #   2. Score DTW           — pitch sequences from MusicXML (no timing reference)
        #   3. Beat-grid           — tempo-based linear mapping
        #   4. Tempo anchor        — last-resort estimation

        aligned: list[dict] = []
        alignment_ranges: list[dict] = []
        alignment_method_used = "beat_grid"   # overwritten below on success; used for the backend label

        if ref_notes and len(ref_notes) >= 4:
            print(f"[run_full_analysis] using reference MIDI alignment ({len(ref_notes)} reference notes)")
            aligned, alignment_ranges = dtw_align_to_reference(raw_events, ref_notes, start_measure, bpm_int)
            alignment_method_used = "reference_midi_dtw"
            debug_steps.append(f"alignment: reference_midi_dtw aligned={len(aligned)} ranges={len(alignment_ranges)}")
        else:
            total_score_notes = sum(len(m.get("notes", [])) for m in score.get("measures", []))
            score_source      = (score.get("source") or "")
            # DTW matches the ACTUAL PITCH SEQUENCE played against the score's note
            # sequence, so a flag's measure/timestamp is anchored to where that specific
            # pattern of notes was really heard — not a beat-count estimate that drifts
            # if a beat tracker ever misses/adds one beat somewhere earlier in the piece.
            # Previously restricted to MusicXML ("music21" source) scores; most takes
            # here use a photo of the sheet music instead (Claude-vision-read), which
            # was always falling back to the far less accurate beat-grid method even
            # though the score dict has the same {measures: [{notes: [...]}]} shape DTW
            # needs. Photo-read note data is less precise per-note than MusicXML, so
            # require a larger sample (12 vs 4) before trusting it for alignment.
            is_musicxml = "music21" in score_source
            is_vision   = is_vision_sourced_score(score_source)
            min_notes   = 4 if is_musicxml else 12
            if total_score_notes >= min_notes and (is_musicxml or is_vision):
                print(f"[run_full_analysis] using score DTW ({total_score_notes} score notes, "
                      f"source={score_source}, window=m.{start_measure}..{end_measure or 'open'})")
                aligned = dtw_align_to_score(raw_events, score, start_measure, bpm_int,
                                             end_measure=end_measure)
                if aligned:
                    alignment_method_used = "score_dtw"
                debug_steps.append(f"alignment: score_dtw notes={total_score_notes} aligned={len(aligned)}")
            if not aligned:
                if total_score_notes >= min_notes and (is_musicxml or is_vision):
                    print("[run_full_analysis] score DTW declined/empty — falling back to beat-grid")
                print(f"[run_full_analysis] using beat-grid alignment (score_notes={total_score_notes}, source={score_source})")
                aligned = [ev for ev in events_with_measures if "measure" in ev]
                alignment_method_used = "beat_grid"
                debug_steps.append(f"alignment: beat_grid aligned={len(aligned)}")

            # Build alignment_ranges from aligned events when not using reference
            ranges_acc: dict = defaultdict(lambda: {"start": float("inf"), "end": float("-inf")})
            for ev in aligned:
                m = ev["measure"]
                ranges_acc[m]["start"] = min(ranges_acc[m]["start"], ev["time_sec"])
                ranges_acc[m]["end"]   = max(ranges_acc[m]["end"],   ev["time_sec"])
            avg_beat = (
                (beats["beat_times"][-1] - beats["beat_times"][0]) / (len(beats["beat_times"]) - 1)
                if len(beats["beat_times"]) >= 2 else 1.0
            )
            sec_per_measure = max(1.0, min(30.0, avg_beat * bpm_int))
            # Chain each measure's end to the NEXT measure's first onset, so the
            # ranges are contiguous and non-overlapping.
            #
            # These onset spans are the single source of truth for both the flag's
            # measure number (time_to_measure) and its Loop window
            # (measure_to_time_range), so their shape has to be right twice over:
            #   * the old `start + 0.9 * nominal measure` padding could OVERLAP the
            #     next measure, and time_to_measure returns the FIRST range that
            #     contains the timestamp — so notes belonging to m+1 were labelled
            #     m, i.e. the number disagreed with the clip that played.
            #   * min/max of onsets alone ends a measure on its LAST NOTE'S ONSET,
            #     which both truncates that note from the loop and leaves a gap
            #     before the next measure; timestamps landing in the gap fell
            #     through to the beat grid and disagreed with the DTW ranges again.
            _items = [(m, r) for m, r in sorted(ranges_acc.items()) if r["start"] != float("inf")]
            alignment_ranges = []
            for _i, (_m, _r) in enumerate(_items):
                _start = _r["start"]
                _nxt = _items[_i + 1] if _i + 1 < len(_items) else None
                if _nxt is not None:
                    _end = _nxt[1]["start"]
                    # A gap in measure numbers means measures we detected nothing
                    # in; don't let one measure swallow all of them.
                    if _nxt[0] != _m + 1:
                        _end = min(_end, _start + sec_per_measure)
                else:
                    # Last measure: no following onset to chain to, so give it a
                    # full nominal measure past its final detected note.
                    _end = max(_r["end"] + sec_per_measure / max(1, bpm_int), _start + sec_per_measure)
                alignment_ranges.append({
                    "measure": _m,
                    "start":   _start,
                    "end":     max(_end, _start + 0.25),
                })

        if end_measure:
            aligned          = [ev for ev in aligned if ev["measure"] <= end_measure]
            alignment_ranges = [r for r in alignment_ranges if r["measure"] <= end_measure]

        # Fallback: tempo-based alignment
        if not aligned and raw_events:
            print("[run_full_analysis] falling back to tempo-based alignment")
            aligned, sec_per_measure, alignment_ranges = anchor_and_align_py(
                score, raw_events, beats["tempo_bpm"], beats["duration_sec"] or video_duration, start_measure,
            )
            debug_steps.append(f"alignment: tempo_anchor (fallback) aligned={len(aligned)}")
            if end_measure:
                aligned          = [ev for ev in aligned if ev["measure"] <= end_measure]
                alignment_ranges = [r for r in alignment_ranges if r["measure"] <= end_measure]

        print(f"[run_full_analysis] aligned={len(aligned)}, ranges={len(alignment_ranges)}")

        # ── Step 5: Synthesize skeleton when score parsing failed ──────────
        if not score.get("measures") and raw_events:
            bpm_val  = beats["tempo_bpm"] or 60.0
            synth_s  = max(1.0, min(15.0, bpm_int * (60.0 / bpm_val)))
            last_m   = end_measure or (start_measure + min(40, int(video_duration / synth_s)))
            count    = last_m - start_measure + 1
            score    = {**score, "measures": [{"number": start_measure + i, "notes": []} for i in range(count)]}
            print(f"[run_full_analysis] synthesized {count} skeleton measures")

        # ── Step 6: Quality assessment ─────────────────────────────────────
        # How many pages the STUDENT uploaded, as its own dispatch field. It must NOT
        # be derived from score_urls: when signing one page fails, the edge function
        # deliberately empties score_urls (an ordered set with a hole is worse than
        # none) and we fall back to score_url — page 1. len(score_urls) would then say
        # "1 of 1", the caveat would stay silent, and a page-1 analysis of a three-page
        # piece would be presented as complete on exactly the run that most needs the
        # warning. Older dispatches carry no field, hence the fallback.
        _pages_total_field = payload.get("score_pages_total")
        pages_total = (int(_pages_total_field) if _pages_total_field is not None
                       else len(payload.get("score_urls") or ([score_url] if score_url else [])))
        quality = assess_quality(
            score, raw_events, aligned, alignment_ranges,
            pages_read=pages_read, pages_total=pages_total,
            has_repeats=score.get("has_repeats", False),
            first_repeat_measure=score.get("first_repeat_measure"),
            listening_pages_read=listening_pages_read,
            tempo_bpm=beats["tempo_bpm"], beats_per_measure=bpm_int,
            start_measure=start_measure, end_measure=end_measure,
        )
        if ref_notes:
            quality["alignment_source"] = "reference_midi"
        print(f"[run_full_analysis] quality trust={quality['trust']}, canProceed={quality['canProceed']}")
        debug_steps.append(f"quality: trust={quality['trust']}")

        # ── Step 7: Claude coaching (Gemini audio data is always present) ──
        flags: list[dict] = []
        if anthropic_key:
            flags = compare_and_coach_claude(
                score=score, aligned=aligned, alignment_ranges=alignment_ranges,
                tempo={"bpm": beats["tempo_bpm"], "steadiness": "steady"},
                piece_title=piece_title, composer=composer, instrument=instrument,
                gemini_assessment=gemini_assessment, anthropic_api_key=anthropic_key,
                user_note=user_note,
                video_duration=beats.get("duration_sec") or video_duration,
                start_measure=start_measure,
                beat_times=beats.get("beat_times"),
                beats_per_measure=bpm_int,
                end_measure=end_measure,
                dtw_verified=(alignment_method_used in ("score_dtw", "reference_midi_dtw")),
                declared_bpm=declared_bpm,
                unreliable_measures=quality["coverage"]["unreliable_measures"],
                budget=paid_call_budget,
            )
            debug_steps.append(f"claude_coaching: {len(flags)} flags")
            debug_steps.append(f"paid_call_budget: spent=${paid_call_budget.spent_usd():.4f} "
                                f"of ${paid_call_budget.max_usd:.2f}")
            # Make the transposition decision readable off the take. Without it,
            # diagnosing "wrong note flags on correct playing" means guessing at
            # whether the B-flat offset was applied.
            if _LAST_TRANSPOSE_DEBUG:
                debug_steps.append(f"transposition: {_LAST_TRANSPOSE_DEBUG}")
            if _LAST_DROPPED_UNCONFIRMED:
                debug_steps.append(
                    "dropped_unconfirmed: " + "; ".join(
                        f"m.{d['measure']} {d['type']}" for d in _LAST_DROPPED_UNCONFIRMED))
        else:
            raise RuntimeError("ANTHROPIC_API_KEY not provided")

        alignment_method = alignment_method_used
        base_score = compute_weighted_score(flags)
        backend    = f"modal+gemini+claude ({alignment_method})"
        print(f"[run_full_analysis] done | score={base_score} | flags={len(flags)} | backend={backend}")

        # Do NOT cache a parse that came from a degraded run. This looks like a missed
        # optimisation; it is not. The cache key is the joined multi-page key, but on a
        # signing failure we only read page 1 — writing that under the multi-page key
        # poisons it permanently: every later re-analysis short-circuits on the cache
        # and returns the page-1 parse even once signing works again, and only a manual
        # row delete clears it. A cache miss costs one re-read; a poisoned row costs
        # every future take on this score.
        _degraded = bool(pages_total and pages_read is not None and pages_read < pages_total)
        if _degraded and parsed_score_notes:
            print(f"[run_full_analysis] not caching score parse: read {pages_read} of "
                  f"{pages_total} pages — a partial parse must not be written under the "
                  f"full-score cache key")
            debug_steps.append(f"score_cache: suppressed ({pages_read}/{pages_total} pages)")

        post_webhook(webhook_url, webhook_secret, {
            "takeId":            take_id,
            "score":             base_score,
            "flags":             flags,
            "measureLayout":     score if score.get("measures") else None,
            "audioAlignment":    alignment_ranges if alignment_ranges else None,
            "analysisQuality":   quality,
            "analysisBackend":   backend,
            "pipelineDebug":     debug_steps,
            "parsedScoreNotes":  None if _degraded else parsed_score_notes,
            "scorePath":         score_path,
            "analysisEvidence":  _LAST_EVIDENCE or None,
            "scorePracticeInsights": score_practice_insights,
        }, anon_key=webhook_anon_key)

    except Exception as e:
        import traceback
        tb = traceback.format_exc()
        print(f"[run_full_analysis] FATAL ERROR for take {take_id}: {e}\n{tb}")
        debug_steps.append(f"FATAL: {e}")
        post_webhook(webhook_url, webhook_secret, {
            "takeId":        take_id,
            "error":         str(e),
            "pipelineDebug": debug_steps,
        }, anon_key=webhook_anon_key)


# ── Fire-and-forget dispatcher endpoint ───────────────────────────────────

@app.function(image=image, timeout=30, min_containers=1)
@modal.fastapi_endpoint(method="POST", docs=True, requires_proxy_auth=True)
def analyze_async(body: dict) -> dict:
    """
    Validates payload, spawns run_full_analysis in the background, returns immediately.
    The Edge Function only needs to wait ~2s for this acknowledgement.
    """
    take_id   = body.get("take_id")
    video_url = body.get("video_url")
    if not take_id or not video_url:
        return {"error": "take_id and video_url are required"}
    run_full_analysis.spawn(body)
    print(f"[analyze_async] spawned analysis for take {take_id}")
    return {"queued": True, "take_id": take_id}


# ── Reference-audio endpoints ───────────────────────────────────────────────
# Async — spawn + webhook, same pattern as run_full_analysis/analyze_async
# above. Row-splitting for dense score pages (see split_page_into_rows)
# made the underlying Claude vision call too slow for the old synchronous
# request/response this section used to describe. Gets its OWN Modal URL
# (see Gotchas: "Modal URL has no path — root only"), separate from
# MODAL_WORKER_URL.

def _generate_reference_audio(body: dict) -> dict:
    """
    Plain, undecorated implementation — Modal's decorators (@app.function,
    @modal.fastapi_endpoint) are blanket-mocked in the local test harness,
    which turns a decorated function into an unrelated MagicMock and makes
    it untestable directly. generate_reference_audio_background below is a
    thin wrapper so this real logic stays testable; deployment behavior is
    unchanged (same body in, same dict out).

    Accepts: instrument (declared instrument string), bpm (target tempo),
    and EITHER:
      - score_urls (preferred): signed URL(s) for the take's own score
        page(s). Triggers a fresh, unbiased vision read (see
        read_score_notes_for_reference_audio) rather than trusting the
        shared, possibly-partial score_cache. Needs anthropic_api_key for
        image/PDF scores.
      - score (fallback / legacy): a pre-parsed score dict, same shape as
        score_cache.parsed_notes. Used directly if score_urls is absent,
        or as a fallback if the fresh read from score_urls fails/returns
        nothing (better a possibly-partial result than a hard failure).
    Returns: { audio_base64, timeline } or { error }.
    """
    instrument = body.get("instrument", "")
    bpm = body.get("bpm")

    score = None
    score_urls = body.get("score_urls")
    if isinstance(score_urls, list) and score_urls:
        # No take-level PaidCallBudget exists here (this isn't inside
        # run_full_analysis) -- a dedicated one, same conservative default,
        # so the fresh vision read it's about to attempt can't run uncapped.
        ref_audio_budget = PaidCallBudget(MEDIANT_MAX_REFERENCE_AUDIO_SPEND_USD)
        score = read_score_notes_for_reference_audio(
            score_urls, instrument, body.get("anthropic_api_key"), budget=ref_audio_budget)
        if not score.get("measures"):
            print(f"[_generate_reference_audio] fresh read empty/failed "
                  f"({score.get('error')}), trying fallback score")
        elif score["measures"]:
            for m in score["measures"][:6]:
                pitches = [n.get("pitch") for n in m.get("notes", [])]
                print(f"[_generate_reference_audio] measure={m.get('number')} pitches={pitches}")

    if not (isinstance(score, dict) and score.get("measures")):
        fallback = body.get("score")
        if isinstance(fallback, dict) and fallback.get("measures"):
            score = fallback

    if not isinstance(score, dict) or not score.get("measures"):
        return {"error": "score with at least one measure is required"}
    if len(score.get("measures", [])) > 500:
        return {"error": "score has too many measures for reference-audio generation (max 500)"}

    # Provenance gap (found in a full-pipeline audit, 2026-09-30): the
    # `fallback = body.get("score")` path above takes whatever shape of
    # dict the caller hands in — for generate_reference_audio_background,
    # that's score_cache.parsed_notes, which could be a row written before
    # read_score_notes_claude's validation pipeline existed at all. Such a
    # row carries NO "unresolved"/"unresolved_measure_count" markers
    # whatsoever, so the gate below reads it as fully trustworthy by
    # ABSENCE of a red flag rather than by confirmation — exactly backwards
    # for a gate whose entire purpose is never trusting unvalidated vision
    # content. Only vision-sourced scores are the actual risk here:
    # "music21" (deterministic MusicXML/MXL parsing) has no hallucination
    # risk to begin with, never goes through read_score_notes_claude, and
    # legitimately never carries these markers — refusing it would be a
    # regression, not a fix. So this only fires for a vision-sourced score
    # missing its validation markers, not for every marker-less score.
    #
    # "page_omr" (staging-only, see page_omr_adapter.py) is included here too:
    # unlike music21, it has a real, measured error rate (not deterministic
    # parsing) and — by design, matching music21's own convention — never sets
    # unresolved_measure_count either. Without this, a page-omr-sourced cache
    # row would read as fully trustworthy by the same absent-red-flag gap this
    # comment already documents for Claude, just via a path nobody wrote a
    # markers field for yet.
    if (is_vision_sourced_score(score.get("source") or "")
            and "unresolved_measure_count" not in score):
        print("[_generate_reference_audio] refusing to synthesize — vision-sourced "
              "score carries no validation markers at all (provenance gap: likely a "
              "score_cache row written before the current validation pipeline existed)")
        return {
            "error": "score_read_uncertain",
            "message": ("This score's cached data predates the current accuracy "
                        "checks, so reference audio was not generated from it. "
                        "Please try again — a fresh read of the page will be "
                        "attempted."),
            "unresolved_measures": [],
        }

    # Refuse to synthesize anything from a read the pipeline itself does
    # not trust. read_score_notes_claude marks a measure "unresolved" when
    # fuse_measure_confidence flagged it needs_resolution — from Claude's
    # two independent reads disagreeing, and/or deterministic validation
    # (validate_measure) calling it invalid, and/or (now that OMR
    # corroboration is live via Audiveris — see docs/superpowers/specs/
    # 2026-09-23-audiveris-cross-validation-design.md) Claude agreeing
    # with itself but an independent Audiveris reading contradicting it
    # (see fuse_measure_confidence's own docstring/verdict table for that
    # exact branch) — AND the targeted closed-ended re-read
    # (resolve_measure_disagreement) could not settle it either (no crop
    # was available to even attempt one, the call failed, or the
    # resolved answer still didn't revalidate).
    # (This means "an independent OMR read contradicted them" is no
    # longer a condition that cannot occur — it is now the primary new
    # failure mode this whole feature exists to catch, routed through
    # the same resolution attempt as any other disagreement above.)
    #
    # Playing those notes anyway is the exact product failure this whole
    # pipeline exists to end: a student hears confident, fluent, WRONG
    # music and has no way to know which bars to distrust. An error they
    # can act on ("take a clearer photo") is worse-feeling and far better
    # than authoritative-sounding wrong notes. Whole-generation refusal
    # rather than partial audio is deliberate — see this task's design
    # note in the plan.
    # Fall back to the measure's POSITION (1-based) when it has no printed
    # "number" — a caller filtering on m.get("number") alone would surface
    # a bare `null` in unresolved_measures for that entry, which is not
    # actionable for anyone reading the error (Minor finding, branch review).
    unresolved = [m.get("number") if m.get("number") is not None else i + 1
                  for i, m in enumerate(score.get("measures", [])) if m.get("unresolved")]
    unresolved_measure_count = score.get("unresolved_measure_count") or 0
    if unresolved or unresolved_measure_count:
        # Log the count FIELD even when the per-measure list is empty —
        # the gate also fires on unresolved_measure_count alone (a
        # row-level OMR corroboration path that doesn't populate individual
        # measure numbers), and logging only len(unresolved) there printed
        # "0 unresolved measure(s): []", which reads as a bug during triage
        # (Minor finding, branch review).
        print(f"[_generate_reference_audio] refusing to synthesize — "
              f"{len(unresolved)} unresolved measure(s): {unresolved[:20]} "
              f"(unresolved_measure_count={unresolved_measure_count})")
        return {
            "error": "score_read_uncertain",
            "message": ("Some measures on this page could not be read reliably, so "
                        "reference audio was not generated — it would likely play the "
                        "wrong notes. Try a clearer, flatter photo of the page."),
            "unresolved_measures": unresolved,
        }

    try:
        bpm_f = float(bpm)
    except (TypeError, ValueError):
        return {"error": "bpm must be a number"}
    if not (20 <= bpm_f <= 300):
        return {"error": "bpm must be between 20 and 300"}

    try:
        audio_bytes, timeline = generate_reference_audio(score, instrument, bpm_f)
    except Exception as e:
        print(f"[_generate_reference_audio] FAILED: {e}")
        return {"error": f"Reference audio generation failed: {e}"}

    import base64
    return {
        "audio_base64": base64.b64encode(audio_bytes).decode("ascii"),
        "timeline": timeline,
    }


def _generate_reference_audio_background(payload: dict) -> None:
    """
    Does the real reference-audio generation work, then POSTs the result to
    a webhook instead of returning it. Plain, undecorated — same reason
    _generate_reference_audio is plain: Modal's decorators (@app.function,
    @modal.fastapi_endpoint) are blanket-mocked in the local test harness,
    which turns a decorated function into an unrelated MagicMock and makes
    it untestable directly. generate_reference_audio_background below is a
    thin decorated wrapper that calls this.

    Needed because a real accuracy fix (splitting a dense score page into
    per-system row crops before vision reading, see split_page_into_rows)
    made the underlying Claude call slow enough (multiple images instead
    of one) to exceed Supabase Edge Functions' 150s wall-clock limit if
    done synchronously.

    payload needs everything _generate_reference_audio already needs
    (instrument, bpm, score_urls or score, anthropic_api_key), plus
    take_id and webhook_url (webhook_secret is optional but should always
    be sent in practice, same as run_full_analysis's payload).
    """
    take_id     = payload.get("take_id")
    webhook_url = payload.get("webhook_url")
    if not take_id or not webhook_url:
        print(f"[_generate_reference_audio_background] missing take_id or webhook_url, cannot report result: {payload.keys()}")
        return

    webhook_secret   = payload.get("webhook_secret")
    webhook_anon_key = payload.get("webhook_anon_key")
    job_token        = payload.get("job_token")

    try:
        result = _generate_reference_audio(payload)
    except Exception as e:
        print(f"[_generate_reference_audio_background] FAILED for take {take_id}: {e}")
        post_webhook(webhook_url, webhook_secret, {"takeId": take_id, "error": str(e), "jobToken": job_token}, anon_key=webhook_anon_key)
        return

    if result.get("error"):
        # Some error paths (e.g. the score_read_uncertain refusal gate in
        # _generate_reference_audio) carry a machine-readable "error" code
        # alongside a human-readable "message" meant for the end user. The
        # webhook -> takes.reference_audio_job_error -> polling response ->
        # useReferenceAudio chain surfaces this "error" field verbatim in
        # the UI, so prefer the human-readable message when one exists —
        # otherwise a user would be shown a raw code like
        # "score_read_uncertain" instead of an explanation. Paths without a
        # "message" (e.g. "bpm must be a number") are already human-readable
        # and fall through unchanged.
        post_webhook(webhook_url, webhook_secret, {"takeId": take_id, "error": result.get("message") or result["error"], "jobToken": job_token}, anon_key=webhook_anon_key)
        return

    post_webhook(webhook_url, webhook_secret, {
        "takeId":       take_id,
        "audio_base64": result["audio_base64"],
        "timeline":     result["timeline"],
        "bpm":          payload.get("bpm"),
        "jobToken":     job_token,
    }, anon_key=webhook_anon_key)


@app.function(image=image, timeout=890, memory=2048)
def generate_reference_audio_background(payload: dict) -> None:
    """
    Modal-deployable wrapper, invoked via .spawn(). See
    _generate_reference_audio_background.

    timeout=890 (was 280): read_score_notes_claude now reads the score 2-3x
    (see that function's docstring) instead of once, to cross-validate
    against vision hallucination. 280s was sized for one read; a live run
    with the old value was killed mid-read by Modal's own timeout at 280s,
    which orphans the job in 'processing' until the 5-minute self-heal
    fires — silent to the caller, visible only in Modal's own logs. Sized
    generously (3 reads worst case, each of which has itself taken over a
    minute on a real dense multi-strip page, plus FluidSynth rendering)
    rather than re-guessing a tighter number that risks the same failure
    on a larger/denser score. Still comfortably under the frontend's
    120-attempt/5s (600s) poll budget's remaining headroom after the fast
    initial dispatch.
    """
    _generate_reference_audio_background(payload)


@app.function(image=image, timeout=30)
@modal.fastapi_endpoint(method="POST", docs=True, requires_proxy_auth=True)
def generate_reference_audio_async(body: dict) -> dict:
    """
    Validates the request, spawns generate_reference_audio_background in
    the background, returns immediately — mirrors analyze_async exactly.
    Gets its OWN Modal URL (see Gotchas: "Modal URL has no path — root
    only"), separate from every other endpoint in this app.
    """
    take_id     = body.get("take_id")
    webhook_url = body.get("webhook_url")
    if not take_id or not webhook_url:
        return {"error": "take_id and webhook_url are required"}
    generate_reference_audio_background.spawn(body)
    print(f"[generate_reference_audio_async] spawned reference-audio generation for take {take_id}")
    return {"queued": True, "take_id": take_id}


def _preview_score(body: dict) -> dict:
    """
    Plain, undecorated implementation of the score-review checkpoint's
    score read (see "MEDIANT — Implement Score Verification Before
    Grading"). Same split as _generate_reference_audio: Modal's decorators
    are blanket-mocked in the local test harness, so the real logic lives
    here and preview_score below is a thin decorated wrapper.

    Reads the take's score page(s) fresh via read_score_notes_for_review
    (same engine selection run_full_analysis's grading path uses) and
    renders the result as MusicXML via score_dict_to_musicxml, so the
    caller (supabase/functions/preview-score) can show the RECOGNIZED
    notation next to the student's original upload and record their
    review decision before any take is graded against this score.

    Does no grading, no audio, no Gemini measure-position call — only the
    score read itself, synchronous and fast enough to answer within one
    HTTP request (unlike run_full_analysis's audio+coaching pipeline).

    Accepts: score_urls (signed URL(s) for the score page(s)), instrument,
    start_measure (default 1), anthropic_api_key (needed only for an
    image/PDF score that isn't using the page-omr engine).

    Returns: {
      "review_status": "approved" | "pending" | "rejected",
      "musicxml": str | None,
      "renderable": bool,
      "engine_source": str | None,   # score["source"], e.g. "page_omr"/"claude_vision"/"music21"
      "measure_count": int,
      "bypass_reason": "musicxml_mxl" | None,
      "error": str | None,
    }
    `review_status` is only ever "approved" or "rejected" here WITHOUT a
    human decision for the two cases Task 2 explicitly calls out: a
    deterministic MusicXML/MXL parse (bypasses OMR review, but is not
    labeled error-free — the frontend must show that disclaimer, this
    endpoint only supplies bypass_reason so it can), and a read that
    could not be rendered faithfully at all (fail safe, never show a
    misleading preview for the student to rubber-stamp).
    """
    import httpx

    score_urls = body.get("score_urls")
    if not isinstance(score_urls, list) or not score_urls:
        return {"error": "score_urls is required", "review_status": "rejected", "renderable": False}

    instrument    = body.get("instrument") or ""
    start_measure = int(body.get("start_measure") or 1)

    pages: list[tuple[bytes, str]] = []
    with httpx.Client(timeout=90) as client:
        for u in score_urls:
            if not u:
                continue
            try:
                resp = client.get(u, follow_redirects=True)
                resp.raise_for_status()
                pages.append((_normalize_page_orientation(resp.content),
                              page_mime_from_response(resp.headers.get("content-type"), body.get("score_mime_type") or "")))
            except Exception as e:
                print(f"[_preview_score] failed to download score page: {e}")
    if not pages:
        return {"error": "could not download any score pages", "review_status": "rejected", "renderable": False}

    # No take-level PaidCallBudget exists here (this isn't inside
    # run_full_analysis) -- reuses the SAME conservative default every
    # other standalone score read in this file uses, so this call can't
    # run uncapped. The default engine (unset MEDIANT_SCORE_ENGINE) is
    # copista as of 2026-11-29 -- Modal CPU time only, no paid API call,
    # so this budget effectively never binds on the common path. A real
    # Claude-vision score-batch read (MEDIANT_SCORE_ENGINE=claude_vision,
    # or any unrecognized value) can still legitimately fail closed
    # against this same $0.25 budget on a large/dense first-time read even
    # after _call_claude_score_batch's max_tokens right-sizing (2000 floor,
    # 4000/unit, 64000 ceiling -- no longer a flat 64000 regardless of
    # size, but a genuinely large batch can still hit the ceiling). No
    # automatic retry and no paid fallback on any failure path below --
    # one attempt, one answer.
    budget = PaidCallBudget(MEDIANT_MAX_ANALYSIS_SPEND_USD)
    try:
        score = read_score_notes_for_review(pages, start_measure, instrument,
                                             body.get("anthropic_api_key"), budget=budget)
    except Exception as e:
        # Fail safe on any unexpected error (timeout, malformed response,
        # a future engine that doesn't honor "never raises") -- never let
        # an exception here surface as an opaque 500 the caller could
        # mistake for anything other than "nothing to review yet".
        print(f"[_preview_score] read_score_notes_for_review raised — failing safe: {e}")
        return {"error": f"score read failed: {e}", "review_status": "rejected", "renderable": False}

    measures = score.get("measures") or []
    musicxml = score_dict_to_musicxml(score) if measures else None
    engine_source = score.get("source")
    is_musicxml_bypass = engine_source == "music21"

    if score.get("error") or not measures or musicxml is None:
        review_status = "rejected"
        bypass_reason = None
    elif is_musicxml_bypass:
        review_status = "approved"
        bypass_reason = "musicxml_mxl"
    else:
        review_status = "pending"
        bypass_reason = None

    return {
        "review_status":  review_status,
        "musicxml":       musicxml,
        "renderable":     musicxml is not None,
        "engine_source":  engine_source,
        "measure_count":  len(measures),
        "bypass_reason":  bypass_reason,
        "score":          score,
        "error":          score.get("error"),
    }


@app.function(
    image=image,
    # timeout=300 (was 120): copista (the default visual-score engine as
    # of 2026-11-29) was measured at up to ~57s/page in its own validation
    # round (copista_adapter.py's _TIMEOUT_SECONDS comment) — a multi-page
    # score at the slow end plus page-download time could exceed the old
    # 120s HTTP timeout well before hitting any real failure.
    timeout=300,
    # memory=4096, cpu=2.0: matches the resource profile copista was
    # actually benchmarked under on real Modal infrastructure (see
    # run_full_analysis's own comment on this same pair of settings) —
    # this function had neither set before, which the benchmark this
    # round's cost report relies on was never measured against.
    memory=4096,
    cpu=2.0,
)
@modal.fastapi_endpoint(method="POST", docs=True, requires_proxy_auth=True)
def preview_score(body: dict) -> dict:
    """Deployable wrapper. See _preview_score. Synchronous (no webhook) —
    a single score read, not a full analysis, so it comfortably fits one
    HTTP request/response cycle. requires_proxy_auth=True: this can
    trigger a real paid Claude vision call (MEDIANT_SCORE_ENGINE=
    claude_vision, or any unrecognized value), same posture as analyze/
    analyze_async/generate_reference_audio_async (see the P0 production
    security directive this project already completed) — though the
    default engine as of 2026-11-29 is copista, which makes no paid call
    at all."""
    return _preview_score(body)


_MAX_CORRECTION_MEASURES = 400
_MAX_NOTES_PER_MEASURE = 64
_MAX_NOTE_DURATION_BEATS = 64.0


def _validate_correction_measures(measures: object) -> str | None:
    """Structural-only validation for a user-submitted correction (see
    "MEDIANT — Make Sheet-Music Corrections Possible"). Checks shape and
    sane bounds, nothing musical — never rewrites, fills in, or guesses a
    value; a measure/note the user left wrong or incomplete is rejected
    back to them, not corrected on their behalf. Pitch spelling itself is
    validated by music21 inside score_dict_to_musicxml (which already
    fails safe to None on bad input) rather than duplicated here, so a
    pitch this function accepts can still be refused at render time.
    Returns an error string, or None when the shape is acceptable."""
    if not isinstance(measures, list) or not measures:
        return "measures must be a non-empty list"
    if len(measures) > _MAX_CORRECTION_MEASURES:
        return f"too many measures (max {_MAX_CORRECTION_MEASURES})"
    for m in measures:
        if not isinstance(m, dict):
            return "each measure must be an object"
        if not isinstance(m.get("number"), int) or m["number"] < 1:
            return "each measure needs a positive integer 'number'"
        notes = m.get("notes")
        if not isinstance(notes, list):
            return f"measure {m.get('number')}: 'notes' must be a list"
        if len(notes) > _MAX_NOTES_PER_MEASURE:
            return f"measure {m.get('number')}: too many notes (max {_MAX_NOTES_PER_MEASURE})"
        for n in notes:
            if not isinstance(n, dict):
                return f"measure {m.get('number')}: each note must be an object"
            dur = n.get("duration_beats")
            if not isinstance(dur, (int, float)) or not (0 < dur <= _MAX_NOTE_DURATION_BEATS):
                return (f"measure {m.get('number')}: duration_beats must be a number "
                        f"between 0 and {_MAX_NOTE_DURATION_BEATS}")
            if not n.get("is_rest") and not n.get("pitch"):
                return (f"measure {m.get('number')}: a note needs either a pitch or "
                        f"is_rest: true")
    return None


def _render_score_correction(body: dict) -> dict:
    """Re-renders a user-submitted correction (either a direct measure
    edit, or the re-parse of a replacement MusicXML/MXL file) back out as
    MusicXML for re-preview, reusing score_dict_to_musicxml verbatim — no
    new rendering logic, same faithful-rendering/fail-safe contract that
    function already documents. Pure, offline, no network or paid
    inference: structural validation + a music21 Stream build only.

    Accepts: {"measures": [...]} in the same shape parse_musicxml/
    page_omr_adapter/read_score_notes_claude all already produce.
    Returns: {"musicxml": str, "measure_count": int} on success, or
    {"error": str} — never raises.
    """
    measures = body.get("measures")
    err = _validate_correction_measures(measures)
    if err:
        return {"error": err}

    musicxml = score_dict_to_musicxml({"measures": measures})
    if musicxml is None:
        return {"error": "Could not render this correction — check the note values "
                          "(pitch names like C4, F#5, or Bb3; durations in beats)."}
    return {"musicxml": musicxml, "measure_count": len(measures)}


@app.function(image=image, timeout=30)
@modal.fastapi_endpoint(method="POST", docs=True, requires_proxy_auth=True)
def render_score_correction(body: dict) -> dict:
    """Deployable wrapper. See _render_score_correction. requires_proxy_auth=True:
    not public — called only by supabase/functions/correct-score, same
    posture as preview_score, though this endpoint itself never spends
    anything (no paid inference, no network fetch)."""
    return _render_score_correction(body)


def _detect_screenshot(image_bytes: bytes) -> bool:
    """
    Heuristic screenshot detector, run against an uploaded score image
    before/alongside the readability check. Exists because a screenshot of
    a photo (a screen capture of the image being displayed somewhere) is
    permanently capped to whatever resolution it occupied on screen at
    that moment, no matter how high-resolution the original photo was —
    and it looks perfectly sharp to the uploader, since that IS their
    screen's native resolution, which is exactly why the low-quality
    warning's normal "retake it flatter/closer" advice doesn't help: the
    fix is "upload the original", not "take a better photo".

    Checks for an explicit OS-embedded marker — confirmed present as
    macOS's EXIF UserComment ("...ASCII\\x00\\x00\\x00Screenshot") on the
    real screenshot that triggered this whole investigation. Checked via
    a raw substring search on the container's exif bytes rather than
    structured IFD parsing — robust to which sub-IFD a given OS happens to
    file it under.

    Deliberately does NOT use "PNG with no camera EXIF" as a signal, even
    though screenshots are typically that shape — a real photo that's
    been cropped, rotated, or exported through an app that strips
    metadata (all ordinary things to do before uploading) is ALSO that
    shape, and confirmed false-positive on this project's own committed
    real-photo test fixture (testdata/real_photo_row.png: plain PNG, zero
    EXIF, definitely not a screenshot). A missed screenshot (false
    negative — e.g. iOS/Android screenshots, which typically carry no
    identifying metadata at all) is a minor gap; wrongly telling a user
    their real photo isn't one is the worse failure mode, so this stays
    conservative and only fires on positive proof.

    Returns False (never raises) on any decode failure — this is an
    advisory heuristic layered onto the readability check, not a gate of
    its own; a photo that fails this check for an unrelated reason must
    not be blocked here.
    """
    try:
        from PIL import Image
        import io

        img = Image.open(io.BytesIO(image_bytes))
        raw_exif = img.info.get("exif") or b""
        return b"screenshot" in raw_exif.lower()
    except Exception:
        return False


def _check_score_quality(body: dict) -> dict:
    """Downloads one score image and reports its readability. Plain,
    undecorated for the same test-harness-mocking reason every other
    _prefixed function in this file is — see generate_reference_audio_endpoint's
    original docstring for the full explanation."""
    import httpx
    from urllib.parse import urlparse

    score_url = body.get("score_url")
    if not score_url:
        return {"error": "score_url is required"}

    # This endpoint is a PUBLIC, unauthenticated Modal URL that fetches a
    # caller-supplied URL, which makes it a server-side request forgery
    # primitive unless the destination is constrained: anyone who finds
    # the URL could otherwise point it at cloud-metadata services
    # (169.254.169.254), internal hosts, or arbitrary third parties and
    # learn from the response whether they resolved. Unlike this app's
    # other Modal endpoints, it needs no API key to do real work, so
    # "useless without your own credentials" does not protect it.
    #
    # The constraint MUST be server-controlled. An earlier draft of this
    # plan took the expected host from the request body, which is
    # self-defeating — an attacker simply sends a matching pair of
    # score_url and expected-host values and the check passes. The
    # allowlist below lives in this deployed function instead, where a
    # caller cannot influence it.
    parsed_url = urlparse(score_url)
    host = (parsed_url.hostname or "").lower()
    if (parsed_url.scheme != "https"
            or not (host == "supabase.co" or host.endswith(".supabase.co"))
            or not parsed_url.path.startswith("/storage/v1/object/")):
        print(f"[_check_score_quality] rejected non-storage URL host={host!r}")
        return {"error": "score_url must be an https Supabase storage object URL"}

    # (M2) Size cap, checked BEFORE PIL decode (via split_page_into_rows /
    # compute_row_readability below). This endpoint is public and
    # unauthenticated (see the SSRF allowlist above, same rationale
    # applies here): with no cap, a caller-supplied URL could point at a
    # multi-gigabyte or decompression-bomb image and either exhaust this
    # container's memory in PIL or just tie it up for the full 30s
    # timeout, repeatedly, for free. A few MB comfortably covers any real
    # phone photo of a score page.
    MAX_QUALITY_IMAGE_BYTES = 8 * 1024 * 1024  # 8 MB

    try:
        # follow_redirects=False matters as much as the allowlist: without
        # it, an allowed host that 302s elsewhere would walk the fetch
        # straight past the check above.
        with httpx.Client(timeout=30) as client:
            resp = client.get(score_url, follow_redirects=False)
            resp.raise_for_status()
            image_bytes = resp.content
    except Exception as e:
        return {"error": f"could not download image: {e}"}

    if len(image_bytes) > MAX_QUALITY_IMAGE_BYTES:
        print(f"[_check_score_quality] rejected oversized image: "
              f"{len(image_bytes)} bytes > {MAX_QUALITY_IMAGE_BYTES} cap")
        return {"error": "image exceeds size limit"}

    # Checked independently of readability below — a screenshot can measure
    # as "good" quality by interline/sharpness alone (the display it was
    # captured from may have been plenty sharp) while still being a
    # fraction of the original photo's actual resolution.
    is_screenshot = _detect_screenshot(image_bytes)

    rows = split_page_into_rows(image_bytes)
    if not rows:
        return {"quality": "poor", "interline_px": None, "is_screenshot": is_screenshot}

    try:
        # This endpoint is public and unauthenticated — nothing downstream of
        # the allowlist check above is allowed to take it down. A malformed
        # or adversarial image that makes compute_row_readability raise
        # (rather than return its own "poor" verdict, which it already does
        # for undecodable bytes) must degrade the same way a bad fetch does,
        # not escape as an unhandled 500 with a stack trace.
        results = [compute_row_readability(r) for r in rows]
    except Exception as e:
        print(f"[_check_score_quality] row readability raised, degrading to poor: {e}")
        return {"quality": "poor", "interline_px": None, "is_screenshot": is_screenshot}

    # Aggregate by the WORST row, not the best. Reference audio is
    # generated from the WHOLE page — one unreadable system means wrong
    # notes for that whole section, and picking the best row would let a
    # single sharp system vouch for a page whose other eleven are mush.
    # The user needs to know the page has a problem, not that some of it
    # happens to be fine.
    qualities = [r["quality"] for r in results]
    overall = ("poor" if "poor" in qualities
               else "marginal" if "marginal" in qualities
               else "good")
    worst = min(results, key=lambda r: r["interline_px"] or 0)
    return {"quality": overall, "interline_px": worst["interline_px"],
            "rows_checked": len(results),
            "poor_rows": sum(1 for q in qualities if q == "poor"),
            "is_screenshot": is_screenshot}


@app.function(image=image, timeout=30, max_containers=10)
@modal.fastapi_endpoint(method="POST", docs=False)
def check_score_quality(body: dict) -> dict:
    """Fast, synchronous quality check for the upload-flow UI. No vision
    model call — pure image processing, sized to run well within a
    normal HTTP request/response cycle.

    (M2) max_containers=10 and docs=False: this endpoint is public and
    unauthenticated (see the SSRF allowlist comment in
    _check_score_quality — the "useless without your own credentials"
    argument that protects this app's other endpoints does not apply
    here), so it has no natural rate limit of its own. max_containers
    bounds how much it can scale under abuse instead of autoscaling
    without limit; docs=False stops it publishing an OpenAPI page that
    makes the endpoint (and the allowlist it's guarding against) trivial
    to discover.
    """
    return _check_score_quality(body)


@app.function(image=image, timeout=300, memory=4096, cpu=2.0, max_containers=2, min_containers=0)
def staging_score_page_omr(page_b64: str, mime: str, start_measure: int = 1) -> dict:
    """
    STAGING-ONLY verification utility for the page-omr+deskew engine
    (agent_workspace/PAGE_OMR_STAGING_DEPLOYMENT_PLAN.md). NOT a web
    endpoint — no `@modal.fastapi_endpoint` — so it has no public URL in
    any environment and is reachable only via `modal.Function.from_name(
    ..., environment_name=...).remote(...)` by someone with an
    authenticated Modal CLI session. Requires no Anthropic/Gemini/
    Supabase credential of any kind: it calls page_omr_adapter directly,
    the same way _score_pipeline does, bypassing run_full_analysis's
    audio/coaching/webhook machinery entirely so this can be exercised
    in isolation. Exists to verify a real Modal deployment (cold start,
    warm inference, memory, output correctness) without needing or
    risking anything production-only.
    """
    import base64
    import resource
    import time

    from page_omr_adapter import score_pages_with_page_omr

    page_bytes = base64.b64decode(page_b64)
    t0 = time.time()
    result = score_pages_with_page_omr([(page_bytes, mime)], start_measure)
    elapsed = time.time() - t0
    peak_rss_kb = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return {
        "result": result,
        "elapsed_sec": round(elapsed, 2),
        "peak_rss_mb": round(peak_rss_kb / 1024.0, 1),  # Linux: ru_maxrss is KB
    }


@app.function(image=image, timeout=600, memory=4096, cpu=2.0, max_containers=2, min_containers=0)
def staging_score_copista(pages_b64: list[dict], start_measure: int = 1) -> dict:
    """
    STAGING-ONLY verification utility for the copista-28m/copisteria
    engine, mirroring staging_score_page_omr exactly (same no-endpoint,
    no-credential, bypass-run_full_analysis posture — see that function's
    docstring for the full reasoning). Calls score_pages_with_copista
    directly, the same way _score_pipeline/read_score_notes_for_review do.

    Takes a LIST of independent single-page test cases (each
    {"label": str, "page_b64": str, "mime": str}), each scored as its own
    isolated one-page call (not concatenated as a multi-page piece), so
    several real fixtures can be verified in one container invocation —
    one cold start/build, not one per fixture — per the "avoid repeated
    build cycles" constraint this utility was built under.
    """
    import base64
    import resource
    import time

    results = {}
    for case in pages_b64:
        label = case["label"]
        page_bytes = base64.b64decode(case["page_b64"])
        t0 = time.time()
        result = score_pages_with_copista([(page_bytes, case["mime"])], start_measure)
        elapsed = time.time() - t0
        results[label] = {"result": result, "elapsed_sec": round(elapsed, 2)}

    peak_rss_kb = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return {"cases": results, "peak_rss_mb": round(peak_rss_kb / 1024.0, 1)}


@app.local_entrypoint()
def test_local():
    print("Mediant worker app loaded OK.")
    print("App name:", app.name)
