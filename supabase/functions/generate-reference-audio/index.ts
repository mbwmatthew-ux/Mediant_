import { serve } from 'https://deno.land/std@0.168.0/http/server.ts'
import { createClient } from 'https://esm.sh/@supabase/supabase-js@2'
import { corsHeaders, requireAuth } from '../_shared/cors.ts'
import { modalProxyAuthHeaders } from '../_shared/modal-auth.ts'
import { shouldPauseForMaintenance } from '../_shared/maintenance-gate.ts'

// The cached score a take's reference audio is built from is not guaranteed
// to cover the whole piece from measure 1 — score_cache is shared across
// every take that reuses the same photographed page, and can be a partial
// parse left over from whichever take first populated it (the vision read
// can anchor on that take's own played range instead of the full page).
// Silently labelling a partial excerpt "the reference audio" reads as wrong
// content ("this doesn't sound like my piece") rather than what it is: a
// correct but incomplete window. Surface the actual measure range so the
// caller can be honest about it instead of implying full-piece coverage.
function measureRangeFromTimeline(timeline: unknown): { start: number, end: number } | null {
  if (!Array.isArray(timeline) || timeline.length === 0) return null
  const nums = timeline
    .map((t: unknown) => (t && typeof t === 'object' ? (t as { measure?: unknown }).measure : null))
    .filter((n: unknown): n is number => typeof n === 'number')
  if (!nums.length) return null
  return { start: Math.min(...nums), end: Math.max(...nums) }
}

// Was 5 * 60 * 1000 (matching job-status/index.ts). Raised because
// read_score_notes_claude now cross-validates with 2-3 sequential vision
// reads instead of 1 (see that function's docstring in worker.py), and the
// Modal background function's own timeout was raised to 890s to give that
// room — a self-heal window shorter than the job it's watching fires on
// every single legitimately-still-running generation, wastefully
// redispatching a fresh (and equally slow) attempt before the first one
// gets a chance to finish. Kept comfortably above 890s rather than equal
// to it, so ordinary scheduling jitter doesn't trip it early.
const STUCK_JOB_MS = 950 * 1000

serve(async (req: Request) => {
  const CORS = corsHeaders(req)
  if (req.method === 'OPTIONS') return new Response('ok', { headers: CORS })

  const auth = await requireAuth(req)
  if (auth instanceof Response) return auth
  const { user } = auth

  const jsonHeaders = { 'Content-Type': 'application/json', ...CORS }

  // ── Maintenance gate ───────────────────────────────────────────────────
  // This endpoint's Claude vision read (read_score_notes_for_reference_audio,
  // reached via _generate_reference_audio in worker.py) calls
  // read_score_notes_claude with no budget argument at all -- per that
  // function's own reservation helper, "budget=None means no tracking is
  // wanted at all -- always proceeds" -- so unlike analyze-performance's
  // now-guarded path, a non-owner request here can still trigger a real,
  // completely uncapped Claude vision call. Paused here under the SAME
  // MEDIANT_MAINTENANCE_MODE flag until that path has its own cost
  // protection (either a budget argument wired through, or its own guard).
  if (shouldPauseForMaintenance(user.id, Deno.env)) {
    return new Response(
      JSON.stringify({
        error: 'Reference audio generation is temporarily unavailable while we roll out '
          + 'cost protections. Please try again shortly — nothing was submitted.',
      }),
      { status: 503, headers: jsonHeaders },
    )
  }

  try {
    const { takeId } = await req.json()
    if (!takeId || typeof takeId !== 'string') {
      return new Response(JSON.stringify({ error: 'takeId is required' }), {
        status: 400, headers: jsonHeaders,
      })
    }

    const admin = createClient(
      Deno.env.get('SUPABASE_URL')!,
      Deno.env.get('SUPABASE_SERVICE_ROLE_KEY')!,
    )

    // Ownership check happens in the same query that fetches the row — a
    // take that exists but belongs to someone else returns no row, exactly
    // like a take that doesn't exist. Same pattern as job-status/index.ts.
    const { data: take, error: takeErr } = await admin
      .from('takes')
      .select('id, score_path, score_paths, instrument, declared_bpm, reference_audio_path, reference_audio_bpm, reference_audio_timeline, reference_audio_job_status, reference_audio_job_error, reference_audio_job_started_at')
      .eq('id', takeId)
      .eq('user_id', user.id)
      .single()

    if (takeErr || !take) {
      return new Response(JSON.stringify({ error: 'Take not found' }), {
        status: 404, headers: jsonHeaders,
      })
    }

    // Cache hit: already generated, return it without touching Modal.
    if (take.reference_audio_path) {
      const { data: signed, error: signErr } = await admin.storage
        .from('reference-audio')
        .createSignedUrl(take.reference_audio_path, 86400)
      if (!signErr && signed?.signedUrl) {
        return new Response(JSON.stringify({
          status: 'done',
          audioUrl: signed.signedUrl,
          timeline: take.reference_audio_timeline ?? [],
          bpm: Number(take.reference_audio_bpm),
          measureRange: measureRangeFromTimeline(take.reference_audio_timeline),
        }), { headers: jsonHeaders })
      }
      // Signing failed (e.g. the stored object was deleted out from under a
      // still-cached path) — fall through to regeneration instead of a
      // permanent dead end.
      console.warn('[generate-reference-audio] cached reference audio could not be signed, regenerating:', signErr?.message)
    }

    // A job is already in flight — report processing without re-dispatching,
    // unless it's been stuck long enough to self-heal (mirrors
    // job-status/index.ts's exact 5-minute stuck-job window).
    if (take.reference_audio_job_status === 'processing' && take.reference_audio_job_started_at) {
      const ageMs = Date.now() - new Date(take.reference_audio_job_started_at).getTime()
      if (ageMs <= STUCK_JOB_MS) {
        return new Response(JSON.stringify({ status: 'processing' }), { headers: jsonHeaders })
      }
      console.warn('[generate-reference-audio] job for take', takeId, 'stuck for', ageMs, 'ms — self-healing to failed and restarting')
      await admin.from('takes').update({
        reference_audio_job_status: 'failed',
        reference_audio_job_error: 'Reference audio generation timed out',
      }).eq('id', takeId)
    }

    if (take.reference_audio_job_status === 'failed' && !take.reference_audio_path) {
      // Report the failure once, then clear the job status — the next
      // call (a poll that raced past this response, or the user clicking
      // "Play reference" again later) starts a clean fresh attempt
      // instead of getting stuck reporting the same stale failure
      // forever. Without this clear, every future call would hit this
      // same branch and never retry at all.
      await admin.from('takes').update({
        reference_audio_job_status: null,
        reference_audio_job_error: null,
      }).eq('id', takeId)
      return new Response(JSON.stringify({
        status: 'failed',
        error: take.reference_audio_job_error || 'Reference audio generation failed',
      }), { headers: jsonHeaders })
    }

    if (!take.score_path) {
      return new Response(JSON.stringify({ error: 'This take has no sheet music to generate reference audio from' }), {
        status: 400, headers: jsonHeaders,
      })
    }

    // Start a fresh job: do a FRESH, dedicated vision read of the take's own
    // score page(s) — NOT a reuse of score_cache. score_cache is shared
    // per-image content-hash across every take that reuses that exact photo,
    // and can hold a partial parse left over from whichever take first
    // populated it (confirmed live 2026-09-09 — see Gotchas: "score_cache is
    // shared per-image and can silently hold a PARTIAL parse, not the whole
    // piece"). The worker's fresh-read path always anchors at measure 1,
    // never any take's own start measure.
    //
    // score_cache is still queried, but only as a FALLBACK the worker uses
    // if the fresh read fails (network hiccup, vision call error) — a
    // possibly-partial result beats a hard failure.
    const paths = Array.isArray(take.score_paths)
      ? take.score_paths.filter((p: unknown): p is string => typeof p === 'string')
      : (take.score_path ? [take.score_path] : [])

    const signedScorePages = await Promise.all(
      paths.map((p: string) =>
        admin.storage.from('sheet-music').createSignedUrl(p, 7200)
          .then(r => r.data?.signedUrl ?? null)
          .catch(() => null)
      )
    )
    const scoreUrls = signedScorePages.every(Boolean) ? signedScorePages as string[] : []
    if (!scoreUrls.length) {
      return new Response(JSON.stringify({ error: 'Could not access the sheet music for this take' }), {
        status: 500, headers: jsonHeaders,
      })
    }

    const scoreCacheKey = paths.length > 1 ? paths.join('|') : take.score_path
    const { data: cacheRow } = await admin
      .from('score_cache')
      .select('parsed_notes')
      .eq('score_path', scoreCacheKey)
      .maybeSingle()

    const bpm = Number(take.declared_bpm)
    if (!Number.isFinite(bpm) || bpm < 20 || bpm > 300) {
      return new Response(JSON.stringify({ error: 'This take has no valid declared tempo to generate reference audio at' }), {
        status: 400, headers: jsonHeaders,
      })
    }

    const modalUrl = Deno.env.get('MODAL_REFERENCE_AUDIO_URL')
    if (!modalUrl) {
      return new Response(JSON.stringify({ error: 'Reference audio service is not configured' }), {
        status: 500, headers: jsonHeaders,
      })
    }

    const anthropicKey = Deno.env.get('ANTHROPIC_API_KEY')
    const webhookSecret = Deno.env.get('MODAL_WEBHOOK_SECRET')

    // Opaque token identifying THIS dispatch — threaded through to the
    // worker and back via the webhook, so a late webhook from a job that
    // was superseded by self-heal (see STUCK_JOB_MS above) can be told
    // apart from the current attempt and ignored instead of corrupting
    // its state. Reusing job_started_at avoids inventing a second id.
    const jobToken = new Date().toISOString()

    await admin.from('takes').update({
      reference_audio_job_status: 'processing',
      reference_audio_job_started_at: jobToken,
      reference_audio_job_error: null,
    }).eq('id', takeId)

    const spawnRes = await fetch(modalUrl, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', ...modalProxyAuthHeaders(Deno.env) },
      body: JSON.stringify({
        take_id: takeId,
        job_token: jobToken,
        webhook_url: `${Deno.env.get('SUPABASE_URL')}/functions/v1/generate-reference-audio-webhook`,
        webhook_secret: webhookSecret,
        webhook_anon_key: Deno.env.get('SUPABASE_ANON_KEY'),
        score_urls: scoreUrls,
        score: cacheRow?.parsed_notes ?? null,
        instrument: take.instrument ?? '',
        bpm,
        anthropic_api_key: anthropicKey,
      }),
      signal: AbortSignal.timeout(15000), // this call only kicks off a spawn — fast, not the slow vision call
    }).catch((e) => { console.warn('[generate-reference-audio] spawn dispatch failed:', e?.message); return null })

    let spawnJson: { error?: string } | null = null
    if (spawnRes) {
      try { spawnJson = await spawnRes.json() } catch { /* non-JSON body, treated as failure below */ }
    }

    if (!spawnRes || !spawnRes.ok || spawnJson?.error) {
      const reason = spawnJson?.error || 'Could not start reference audio generation'
      await admin.from('takes').update({
        reference_audio_job_status: 'failed',
        reference_audio_job_error: reason,
      }).eq('id', takeId)
      return new Response(JSON.stringify({ status: 'failed', error: reason }), {
        status: 502, headers: jsonHeaders,
      })
    }

    return new Response(JSON.stringify({ status: 'processing' }), { headers: jsonHeaders })

  } catch (err) {
    return new Response(JSON.stringify({ error: (err as Error).message }), {
      status: 500, headers: { 'Content-Type': 'application/json', ...CORS },
    })
  }
})
