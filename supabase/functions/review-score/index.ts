import { serve } from 'https://deno.land/std@0.168.0/http/server.ts'
import { createClient } from 'https://esm.sh/@supabase/supabase-js@2'
import { corsHeaders, requireAuth } from '../_shared/cors.ts'
import { shouldPauseForMaintenance } from '../_shared/maintenance-gate.ts'
import { computeTranscriptionFingerprint, currentReviewEngineVersion, ownsScorePath } from '../_shared/score-review-gate.ts'

// Score-review checkpoint, step 2: records the student's own explicit
// decision about the notation preview-score just showed them. See
// "MEDIANT — Implement Score Verification Before Grading". This is the
// ONLY place review_status is ever set to 'approved' by a real human
// decision (preview-score sets it automatically only for the MusicXML/
// MXL bypass and the fail-safe "could not render" case — see that
// function's own comments).
serve(async (req: Request) => {
  const CORS = corsHeaders(req)
  if (req.method === 'OPTIONS') return new Response('ok', { headers: CORS })

  const auth = await requireAuth(req)
  if (auth instanceof Response) return auth
  const { user } = auth

  const jsonHeaders = { 'Content-Type': 'application/json', ...CORS }

  // Consistent with preview-score: no new work for non-owners while
  // maintenance mode is on, even though this endpoint itself has no cost
  // implication — matches "Keep production maintenance mode enabled
  // throughout preparation" and avoids a confusing half-blocked state.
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
    const { scorePath, scorePaths, decision } = await req.json()
    if (decision !== 'approved' && decision !== 'rejected') {
      return new Response(JSON.stringify({ error: "decision must be 'approved' or 'rejected'" }), {
        status: 400, headers: jsonHeaders,
      })
    }

    const ownsPath = (p: unknown): boolean => ownsScorePath(user.id, p)

    const safeScorePaths: string[] = Array.isArray(scorePaths)
      ? scorePaths.filter((p): p is string => typeof p === 'string' && ownsPath(p))
      : []
    if (Array.isArray(scorePaths) && safeScorePaths.length !== scorePaths.length) {
      return new Response(JSON.stringify({ error: 'Forbidden' }), { status: 403, headers: jsonHeaders })
    }
    // See preview-score/index.ts's identical fix for why this is split:
    // a provided-but-not-owned scorePath is a 403, not a 400.
    if (!safeScorePaths.length && scorePath && !ownsPath(scorePath)) {
      return new Response(JSON.stringify({ error: 'Forbidden' }), { status: 403, headers: jsonHeaders })
    }
    if (!safeScorePaths.length && !scorePath) {
      return new Response(JSON.stringify({ error: 'scorePath or scorePaths is required' }), {
        status: 400, headers: jsonHeaders,
      })
    }

    const paths = safeScorePaths.length ? safeScorePaths : [scorePath as string]
    const scoreCacheKey = paths.length > 1 ? paths.join('|') : paths[0]

    const admin = createClient(
      Deno.env.get('SUPABASE_URL')!,
      Deno.env.get('SUPABASE_SERVICE_ROLE_KEY')!,
    )

    const { data: row } = await admin
      .from('score_cache')
      .select('review_status, parsed_notes')
      .eq('score_path', scoreCacheKey)
      .maybeSingle()

    if (!row) {
      return new Response(JSON.stringify({ error: 'No score preview found for this score. Preview it before reviewing.' }), {
        status: 404, headers: jsonHeaders,
      })
    }

    // Approving requires an actual renderable preview to have existed —
    // never let a client approve a transcription it was never shown (the
    // fail-safe "could not render" case leaves parsed_notes.measures
    // empty, which this also catches).
    const hasRenderableMeasures = Array.isArray((row.parsed_notes as { measures?: unknown[] })?.measures)
      && ((row.parsed_notes as { measures: unknown[] }).measures.length > 0)
    if (decision === 'approved' && !hasRenderableMeasures) {
      return new Response(JSON.stringify({ error: 'This score has no reviewable preview — try a clearer upload instead.' }), {
        status: 409, headers: jsonHeaders,
      })
    }

    // Bind the decision to a fingerprint of the EXACT transcription the
    // student was just shown (row.parsed_notes, read above in the same
    // request — not re-fetched). If anything later overwrites
    // parsed_notes for this score_path (most concretely: analysis-webhook's
    // own pre-existing score_cache upsert on a cache miss, which touches
    // only parsed_notes and never review_status), the fingerprint stored
    // here will no longer match what's actually cached, and
    // isScoreApprovedForGrading will correctly refuse to treat the new,
    // never-reviewed content as approved.
    const reviewFingerprint = decision === 'approved'
      ? await computeTranscriptionFingerprint(row.parsed_notes)
      : null

    const { error: updateErr } = await admin.from('score_cache').update({
      review_status: decision,
      review_engine_version: currentReviewEngineVersion(Deno.env),
      review_fingerprint: reviewFingerprint,
      reviewed_at: new Date().toISOString(),
    }).eq('score_path', scoreCacheKey)

    if (updateErr) {
      return new Response(JSON.stringify({ error: 'Could not record your decision. Please try again.' }), {
        status: 500, headers: jsonHeaders,
      })
    }

    return new Response(JSON.stringify({ reviewStatus: decision, scorePath: scoreCacheKey }), { headers: jsonHeaders })

  } catch (err) {
    return new Response(JSON.stringify({ error: (err as Error).message }), {
      status: 500, headers: { 'Content-Type': 'application/json', ...CORS },
    })
  }
})
