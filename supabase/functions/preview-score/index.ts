import { serve } from 'https://deno.land/std@0.168.0/http/server.ts'
import { createClient } from 'https://esm.sh/@supabase/supabase-js@2'
import { corsHeaders, requireAuth } from '../_shared/cors.ts'
import { modalProxyAuthHeaders } from '../_shared/modal-auth.ts'
import { shouldPauseForMaintenance } from '../_shared/maintenance-gate.ts'
import { computeTranscriptionFingerprint, currentReviewEngineVersion, ownsScorePath } from '../_shared/score-review-gate.ts'

// Score-review checkpoint, step 1: read the score fresh (same engine
// analyze-performance's grading path will actually use) and render it as
// MusicXML so the student can compare it against their own upload before
// any take is graded against it. See "MEDIANT — Implement Score
// Verification Before Grading". Deterministic MusicXML/MXL scores never
// reach this endpoint — the frontend only calls it for image/PDF scores,
// mirroring analyze-performance's own scoreNeedsReview check — but the
// Modal endpoint still bypasses them correctly if it ever is called with
// one, since score_cache (and the gate that reads it) is keyed only on
// scorePath; nothing here assumes the mime type client-side.
//
// Ownership (Task 2, "MEDIANT — Score Review: Final Predeployment
// Corrections"): scorePath/scorePaths are always storage paths of the
// shape `${user.id}/scores/...` (see NewRecordingModal.jsx/
// UploadPieceModal.jsx) — EVERY score path is already namespaced by its
// uploader's own user.id, so score_cache rows are inherently per-user;
// there is no cross-user "shared by content hash" caching to protect
// here (a correction to this file's own earlier comment, which claimed
// otherwise). ownsPath below is still the thing that actually enforces
// this: it's checked BEFORE scoreCacheKey is ever built, so a request
// naming a path outside the caller's own prefix never reaches score_cache
// at all. "Shared" caching here only ever means the SAME user reusing
// their own prior upload of the same photo across multiple takes.
serve(async (req: Request) => {
  const CORS = corsHeaders(req)
  if (req.method === 'OPTIONS') return new Response('ok', { headers: CORS })

  const auth = await requireAuth(req)
  if (auth instanceof Response) return auth
  const { user } = auth

  const jsonHeaders = { 'Content-Type': 'application/json', ...CORS }

  // This endpoint can trigger a real (budget-capped) score read on a cache
  // miss, so it must honor the SAME maintenance pause as analyze-performance
  // and generate-reference-audio — otherwise a non-owner could reach a real
  // recognition call through the review flow while maintenance mode is
  // supposed to be blocking all new work from non-owners ("MEDIANT —
  // Direct Production Release Preparation", "Keep production maintenance
  // mode enabled throughout preparation").
  if (shouldPauseForMaintenance(user.id, Deno.env)) {
    return new Response(
      JSON.stringify({
        error: 'Score review is temporarily unavailable while we finish rolling out. '
          + 'Please try again shortly.',
      }),
      { status: 503, headers: jsonHeaders },
    )
  }

  try {
    const { scorePath, scorePaths, instrument, startMeasure } = await req.json()

    const ownsPath = (p: unknown): boolean => ownsScorePath(user.id, p)

    const safeScorePaths: string[] = Array.isArray(scorePaths)
      ? scorePaths.filter((p): p is string => typeof p === 'string' && ownsPath(p))
      : []
    if (Array.isArray(scorePaths) && safeScorePaths.length !== scorePaths.length) {
      return new Response(JSON.stringify({ error: 'Forbidden' }), { status: 403, headers: jsonHeaders })
    }
    // A singular scorePath that WAS provided but belongs to someone else is
    // a distinct case from "nothing provided at all" -- the former is a
    // real ownership violation (403), not a missing-field error (400).
    // Found live during Phase 4 testing: this used to fall through to the
    // 400 branch below, masking the denial with a misleading "required"
    // message even though access was (correctly) still refused either way.
    if (!safeScorePaths.length && scorePath && !ownsPath(scorePath)) {
      return new Response(JSON.stringify({ error: 'Forbidden' }), { status: 403, headers: jsonHeaders })
    }
    if (!safeScorePaths.length && !scorePath) {
      return new Response(JSON.stringify({ error: 'scorePath or scorePaths is required' }), {
        status: 400, headers: jsonHeaders,
      })
    }

    const admin = createClient(
      Deno.env.get('SUPABASE_URL')!,
      Deno.env.get('SUPABASE_SERVICE_ROLE_KEY')!,
    )

    const paths = safeScorePaths.length ? safeScorePaths : [scorePath as string]
    const scoreCacheKey = paths.length > 1 ? paths.join('|') : paths[0]

    const signed = await Promise.all(
      paths.map(p => admin.storage.from('sheet-music').createSignedUrl(p, 1800)
        .then(r => r.data?.signedUrl ?? null).catch(() => null)),
    )
    if (!signed.every(Boolean)) {
      return new Response(JSON.stringify({ error: 'Could not access the uploaded sheet music' }), {
        status: 500, headers: jsonHeaders,
      })
    }

    const modalUrl = Deno.env.get('MODAL_SCORE_PREVIEW_URL')
    if (!modalUrl) {
      return new Response(JSON.stringify({ error: 'Score preview is not configured' }), {
        status: 500, headers: jsonHeaders,
      })
    }

    const modalRes = await fetch(modalUrl, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', ...modalProxyAuthHeaders(Deno.env) },
      body: JSON.stringify({
        score_urls: signed as string[],
        instrument: instrument ?? '',
        start_measure: Number.isFinite(Number(startMeasure)) ? Number(startMeasure) : 1,
        anthropic_api_key: Deno.env.get('ANTHROPIC_API_KEY'),
      }),
      // A single score read, not a full analysis — generous but bounded,
      // matching this endpoint's own synchronous (no-webhook) design.
      signal: AbortSignal.timeout(100000),
    }).catch((e) => { console.warn('[preview-score] Modal call failed:', e?.message); return null })

    if (!modalRes || !modalRes.ok) {
      return new Response(JSON.stringify({
        error: 'Could not read this score right now. Please try again.',
        reviewStatus: 'pending',
        renderable: false,
      }), { status: 502, headers: jsonHeaders })
    }

    const result = await modalRes.json()
    const reviewStatus = result.review_status ?? (result.renderable ? 'pending' : 'rejected')

    // Persist the read + the (possibly automatic) review decision under
    // this user's own score_cache row (see the ownership note above) —
    // same table/key analysis-webhook already writes, so a later take
    // submission for this exact score gets both the cache hit AND the
    // review decision from one row. Auto-decided outcomes (MusicXML
    // bypass, or a read that failed/couldn't render) are stamped
    // reviewed_at now; a genuine "pending" leaves reviewed_at null until
    // review-score sets it.
    //
    // 'approved' is only ever auto-set here for the MusicXML/MXL bypass
    // (deterministic parse, Task 2's explicit exemption) — so it gets a
    // real fingerprint of exactly what's being cached right now, the same
    // way review-score computes one for a human approval. Without this,
    // isScoreApprovedForGrading (which requires a non-null fingerprint)
    // would never actually approve a bypassed score for grading.
    // .upsert(...) returns a PromiseLike query builder, not a native
    // Promise -- chaining .catch() directly on it (without a preceding
    // .then()) throws "catch is not a function" rather than catching
    // anything. Found live during Phase 4 testing (a real 500 on an
    // otherwise-successful preview). await + try/catch avoids the
    // footgun entirely instead of relying on the .then()-before-.catch()
    // chaining order other callers in this codebase happen to use.
    if (result.score && typeof result.score === 'object') {
      const reviewFingerprint = reviewStatus === 'approved'
        ? await computeTranscriptionFingerprint(result.score)
        : null
      try {
        await admin.from('score_cache').upsert({
          score_path: scoreCacheKey,
          parsed_notes: result.score,
          review_status: reviewStatus,
          review_engine_version: reviewStatus === 'pending' ? null : currentReviewEngineVersion(Deno.env),
          review_fingerprint: reviewFingerprint,
          reviewed_at: reviewStatus === 'pending' ? null : new Date().toISOString(),
        }, { onConflict: 'score_path' })
      } catch (e) {
        console.warn('[preview-score] score_cache upsert failed:', (e as Error)?.message)
      }
    } else if (reviewStatus === 'rejected') {
      // Fail-safe case (no measures / unrenderable) — still record the
      // rejection so a repeat submission of the SAME bad file doesn't
      // pay for another vision call just to re-discover the same result.
      try {
        await admin.from('score_cache').upsert({
          score_path: scoreCacheKey,
          parsed_notes: { measures: [], error: result.error ?? 'unrenderable' },
          review_status: 'rejected',
          review_engine_version: currentReviewEngineVersion(Deno.env),
          review_fingerprint: null,
          reviewed_at: new Date().toISOString(),
        }, { onConflict: 'score_path' })
      } catch (e) {
        console.warn('[preview-score] score_cache upsert (rejected) failed:', (e as Error)?.message)
      }
    }

    return new Response(JSON.stringify({
      reviewStatus,
      musicxml: result.musicxml ?? null,
      renderable: Boolean(result.renderable),
      engineSource: result.engine_source ?? null,
      bypassReason: result.bypass_reason ?? null,
      measureCount: result.measure_count ?? 0,
      error: result.error ?? null,
      scorePath: scoreCacheKey,
      // The same structured score_cache.parsed_notes shape this endpoint
      // already upserts above, surfaced to the caller for the first time —
      // "MEDIANT — Make Sheet-Music Corrections Possible"'s direct-edit
      // workflow needs the actual measures/notes to seed its editor, not
      // just the rendered MusicXML text.
      parsedNotes: (result.score && typeof result.score === 'object') ? result.score : null,
    }), { headers: jsonHeaders })

  } catch (err) {
    return new Response(JSON.stringify({ error: (err as Error).message }), {
      status: 500, headers: { 'Content-Type': 'application/json', ...CORS },
    })
  }
})
