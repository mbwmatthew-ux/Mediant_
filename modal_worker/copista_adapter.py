"""
copista-28m / copisteria adapter — the DEFAULT score-reading engine for
visual (photo/PDF) scores as of "MEDIANT -- P0: Make First-Time
Sheet-Music Analysis Affordable" (2026-11-29). An unset MEDIANT_SCORE_ENGINE
now selects this engine; MEDIANT_SCORE_ENGINE=page_omr still selects the
staging-only page-omr adapter instead, and MEDIANT_SCORE_ENGINE=
claude_vision (or any other unrecognized value) is the explicit escape
hatch back to the original Claude-vision path. Promoted from its original
gated-OFF, staging-only status (see the "Net result" paragraph below, kept
for history) once the real cost gap it closes -- a from-scratch
Claude-vision read of a dense, never-before-seen photo measured at
$0.6-1.5+ for one piece, against a $0.25/take ceiling -- outweighed its
known, bounded, review-caught failure modes.

Scope of this module: run the external `copisteria` CLI (KobiMusic,
Apache-2.0: https://github.com/kobimusic/copisteria, checkpoint
https://huggingface.co/kobimusic/copista-28m) against one page image and
hand back its raw MusicXML bytes. Nothing in this module touches music21,
canonical measure shapes, or cross-page renumbering — that reuses the
EXISTING parse_musicxml in worker.py directly (see
worker.py:score_pages_with_copista), which this module cannot import
without a circular dependency (worker.py imports this module).

Why an isolated venv: copisteria requires Python 3.12 (this worker's main
image is 3.11) and declares unpinned numpy/torch/torchvision/opencv-python
deps of its own — installing any of that into the main image risks exactly
the kind of silent cross-package breakage already hit twice in this file's
history (anthropic SDK, torchvision ABI — see the page-omr image-build
block's comments). Isolated via `uv` the same way basic-pitch already is
(/opt/mediant-bp), not pip+venv: `uv venv --python 3.12` can provision a
3.12 interpreter on a 3.11 base image without needing a system package
(Debian bookworm's default apt repos don't carry python3.12).

Comparison evidence this is built on: the real, independently-verified
run against the actual production failure case (Home Alone Bb Clarinet,
measures 9-21 silently collapsed to rests by page-omr) and two existing
ground-truth-backed regression fixtures (synthetic cello, real trumpet
photo) — see the "MEDIANT -- Test a Better Sheet-Music Reader" round's
report. Net result: copista recovers real content where page-omr
collapses entirely and fixes a known rhythm-segmentation defect, but is
NOT a universal fix -- it is still not accuracy-perfect (see the
Home Alone measure-undercount finding below), which is why its known
failure modes are either caught structurally (a merged measure fails
that page outright, see _measure_overflows_time_signature) or left to
the same mandatory human score-review checkpoint every engine already
goes through, rather than graded on trust.

Confirmed root causes (independently re-verified against the real printed
scores, not just cross-model agreement, in the "MEDIANT -- Finish Copista
Accuracy Validation" round):

- Measure-merging / barline under-detection. Confirmed on TWO independent
  fixtures, not an ending-specific quirk: the cello fixture's measure 12
  and the trumpet fixture's measure 1 are each a single MusicXML <measure>
  containing several real measures' worth of notes with an impossible
  total duration (e.g. the cello's "measure 12" sums to ~9 beats of 4/4
  material; the trumpet's "measure 1" is two real 3/4 measures of a tied
  F5 half note merged into one). On the cello page this also causes real
  content loss: the real printed page continues cleanly to at least
  measure 19, but copista's output stops at measure 12.

  A controlled experiment (see "MEDIANT -- Fix Copista's Measure-Boundary
  Errors") found TWO DIFFERENT mechanisms behind this one symptom:
  re-running the cello's affected systems as isolated, single-system crops
  (clef+key preserved) fixed them completely — every crop came back as 2
  clean 4.00-beat measures, no merge — pointing at low effective
  resolution-per-system on a synthetic page that crams 7 systems into
  1024x1024px. The SAME isolation does NOT fix the trumpet case (its
  fixture was already a single-row crop and still merges), pointing at a
  second, different cause: likely the tied half note's curve crossing the
  barline confusing copista's own barline/ink-continuity heuristic
  (src/copisteria/front.py's _ink_links and synthetic-barline-fill logic),
  not a resolution problem.

  Follow-up round ("MEDIANT -- Improve Copista's Measure Recognition")
  tested whether per-system cropping generalizes to REAL photographed
  scores (not just the clean synthetic cello page): cropped two systems
  directly from the real Home Alone photo, and an even-tighter crop of
  the trumpet's merged region. Result was genuinely mixed, not a clean
  win: the tighter trumpet crop DID resolve its merge with accurate
  content (independently re-confirmed against the photo: the tied-F5
  figure is actually 4 real measures, not the 3 originally counted), but
  cropping real systems out of the Home Alone photo helped nothing (that
  page's actual bug, the leading-rest undercount, isn't a merge and
  wasn't affected) AND introduced a new, consistent regression across
  every real-photo crop tested (both Home Alone and trumpet): the key
  signature was misread (C major instead of the real 1-flat) in every
  cropped case, never in the full-page reading. Because the benefit is
  inconsistent across real inputs and comes with a reproducible new
  failure mode, per-system cropping was NOT implemented as a
  preprocessing step — the full-page behavior is preserved, per this
  round's own instruction to stop rather than extend into further
  research once cropping failed to generalize.

  What WAS implemented, since it addresses the merge regardless of which
  mechanism caused it: score_pages_with_copista rejects (fails that page,
  same as any other copista error) any measure whose notated content
  SPANS more time than its own time signature's capacity by more than
  1.5x (see _measure_overflows_time_signature) — a merged measure can no
  longer silently reach DTW grading as if it were ordinary content. This
  was itself audited and corrected once: the first version summed every
  note's duration, which would have false-flagged a chord or genuine
  multi-voice writing (simultaneous content, not sequential) as a merge.
  It now measures the actual time SPAN (latest note-end minus earliest
  note-start), which chords and overlapping voices don't inflate, while a
  real merge (sequential, non-overlapping content) still triggers it.

- The trumpet's "repeated F5" is NOT a pitch-recognition defect. Verified
  by pixel-level staff-position measurement against the real photo: the
  measures before rehearsal 38 are a genuine tied/repeated F5 figure in
  the printed part (at least 4 real measures of it, not the 3 originally
  counted — re-confirmed directly against the photo in the follow-up
  round). Copista's pitches there are correct; the only defect is the
  measure-merge above (two or more of those real measures landing in one
  output <measure>).

- Home Alone's "53 vs 58 measures" gap is a copista measure-undercount,
  not a parse_musicxml/music21 expansion bug. The raw MusicXML copista
  produced for this page was inspected directly: the page's printed
  8-measure rest (preceding rehearsal "9") is represented by only TWO
  <measure> elements (one explicit whole rest, one bare <forward> with no
  note at all) — 6 real rest-measures are simply absent from the file,
  with no multi-rest marker or other metadata encoding how many measures
  they should have been. There is nothing in the XML for our parser to
  expand; this is a copista-side segmentation miss. The content copista
  DOES recover from measure 9 onward (the region page-omr fabricated as a
  23-measure rest) was independently confirmed against the real
  photographed page: genuine notes exist there, matching copista's
  recovered rhythm pattern measure-for-measure.
"""
from __future__ import annotations

import os
import subprocess
import tempfile

_COPISTERIA_ROOT = "/opt/copisteria"
_COPISTERIA_PYTHON = "/opt/mediant-copista/bin/python3.12"
_TIMEOUT_SECONDS = 180  # measured: 8-57s/page in the comparison round; generous margin


def _bytes_to_png_file(page_bytes: bytes, mime: str, out_path: str) -> None:
    """Writes page_bytes to out_path as a PNG. Mirrors page_omr_adapter's
    _bytes_to_image PDF handling (pymupdf, already a worker.py dependency)."""
    from PIL import Image
    import io

    if "pdf" in (mime or "").lower():
        import fitz  # pymupdf

        doc = fitz.open(stream=page_bytes, filetype="pdf")
        pix = doc[0].get_pixmap(dpi=300)
        img = Image.open(io.BytesIO(pix.tobytes("png")))
    else:
        img = Image.open(io.BytesIO(page_bytes))

    if img.mode != "RGB":
        img = img.convert("RGB")
    img.save(out_path, format="PNG")


def run_copista_page(page_bytes: bytes, mime: str) -> tuple[bytes | None, str | None]:
    """
    Runs copista-28m on ONE already-orientation-normalized page image
    (worker.py's _normalize_page_orientation runs before any page ever
    reaches an adapter — see its own docstring — so this function does
    no EXIF handling of its own, same contract as
    page_omr_adapter.score_pages_with_page_omr).

    Returns (musicxml_bytes, None) on success, or (None, error_message)
    on any failure — environment missing, subprocess failure, timeout, or
    no .musicxml produced. Never raises.
    """
    if not os.path.exists(_COPISTERIA_PYTHON):
        return None, (
            f"copista venv not found at {_COPISTERIA_PYTHON} — this image was not "
            "built with MEDIANT_BUILD_SCORE_ENGINE set, so the experimental engine "
            "is unavailable (expected in a default production image)"
        )

    with tempfile.TemporaryDirectory() as tmp:
        page_path = os.path.join(tmp, "page.png")
        out_dir = os.path.join(tmp, "out")
        try:
            _bytes_to_png_file(page_bytes, mime, page_path)
        except Exception as e:
            return None, f"could not decode image ({type(e).__name__}: {e})"

        try:
            proc = subprocess.run(
                [_COPISTERIA_PYTHON, "-m", "copisteria.pipeline", page_path, "--out", out_dir],
                cwd=_COPISTERIA_ROOT,
                capture_output=True, text=True, timeout=_TIMEOUT_SECONDS,
            )
        except subprocess.TimeoutExpired:
            return None, f"copista timed out after {_TIMEOUT_SECONDS}s"
        except Exception as e:
            return None, f"copista subprocess failed to start ({type(e).__name__}: {e})"

        if proc.returncode != 0:
            return None, f"copista exited {proc.returncode}: {proc.stderr[-800:]}"

        musicxml_path = os.path.join(out_dir, "page.musicxml")
        if not os.path.exists(musicxml_path):
            return None, f"copista produced no MusicXML output at {musicxml_path}"

        try:
            with open(musicxml_path, "rb") as f:
                return f.read(), None
        except Exception as e:
            return None, f"could not read copista output ({type(e).__name__}: {e})"
