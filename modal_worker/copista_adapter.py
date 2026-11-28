"""
copista-28m / copisteria adapter — an EXPERIMENTAL alternate score-reading
engine, gated the same way page-omr is: selected only when
MEDIANT_SCORE_ENGINE=copista is set on the Modal deployment. Unset or any
other value keeps the existing default path unchanged.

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
NOT a universal fix (it reproduces one of page-omr's own failures on the
trumpet photo's opening, and shows a possible measure-merging issue on a
complex ending) -- this is why it ships gated OFF by default, behind the
same human score-review checkpoint every engine already goes through.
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
