import { serve } from 'https://deno.land/std@0.168.0/http/server.ts'
import { createClient } from 'https://esm.sh/@supabase/supabase-js@2'
import Anthropic from 'https://esm.sh/@anthropic-ai/sdk@0.30.0'
import { corsHeaders } from '../_shared/cors.ts'
import { isScoreCacheRowProtected, shouldCacheScoreParse } from '../_shared/score-review-gate.ts'

// ── Practice plan generation ──────────────────────────────────────────────────

async function generatePracticePlan(opts: {
  flags:       unknown[]
  pieceTitle:  string
  instrument:  string
  anthropicKey: string
}): Promise<unknown> {
  const { flags, pieceTitle, instrument, anthropicKey } = opts
  const client = new Anthropic({ apiKey: anthropicKey })

  const flagSummary = (flags as any[]).slice(0, 8).map(f =>
    `- ${f.type ?? 'issue'} in m.${f.measure ?? '?'}: ${f.title ?? ''} — ${(f.detail ?? f.body ?? '').slice(0, 120)}`
  ).join('\n')

  const prompt = `You are a music practice coach. A student just completed an AI analysis of "${pieceTitle}" on ${instrument}. Here are the issues the AI found:

${flagSummary}

Generate a focused 5-day practice plan to address these issues. Each day should be achievable in a single practice session.

Return ONLY valid JSON (no markdown):
{
  "summary": "<one sentence describing the overall focus for the week>",
  "days": [
    {
      "day": 1,
      "label": "<short label e.g. 'Intonation Focus'>",
      "tasks": [
        {
          "title": "<8 words max>",
          "description": "<2 sentences: what to do and how>",
          "minutes": <10-20>,
          "measure": <measure number or null>
        }
      ],
      "total_minutes": <sum of task minutes>
    }
  ]
}`

  const msg = await client.messages.create({
    model:      'claude-haiku-4-5-20251001',
    max_tokens: 1200,
    messages:   [{ role: 'user', content: prompt }],
  })

  const raw = (msg.content[0] as { type: string; text: string }).text ?? '{}'
  try {
    const start = raw.indexOf('{')
    const end   = raw.lastIndexOf('}')
    return JSON.parse(raw.slice(start, end + 1))
  } catch {
    return null
  }
}

// ── Main handler ──────────────────────────────────────────────────────────────

serve(async (req: Request) => {
  const CORS = corsHeaders(req)
  if (req.method === 'OPTIONS') return new Response(null, { headers: CORS })
  if (req.method !== 'POST') {
    return new Response('Method not allowed', { status: 405, headers: CORS })
  }

  const secret        = Deno.env.get('MODAL_WEBHOOK_SECRET')
  const incomingToken = req.headers.get('x-webhook-secret')
  if (!secret || incomingToken !== secret) {
    console.error('[analysis-webhook] invalid or missing webhook secret')
    return new Response(JSON.stringify({ error: 'Forbidden' }), {
      status: 403, headers: { 'Content-Type': 'application/json', ...CORS },
    })
  }

  const admin = createClient(
    Deno.env.get('SUPABASE_URL')!,
    Deno.env.get('SUPABASE_SERVICE_ROLE_KEY')!,
  )

  let body: Record<string, unknown>
  try {
    body = await req.json()
  } catch {
    return new Response(JSON.stringify({ error: 'Invalid JSON' }), {
      status: 400, headers: { 'Content-Type': 'application/json', ...CORS },
    })
  }

  const { takeId, error: jobError } = body as { takeId: string; error?: string }
  if (!takeId) {
    return new Response(JSON.stringify({ error: 'takeId is required' }), {
      status: 400, headers: { 'Content-Type': 'application/json', ...CORS },
    })
  }

  // Job failed
  if (jobError) {
    console.error('[analysis-webhook] job failed for take', takeId, ':', jobError)
    await admin
      .from('takes')
      .update({ job_status: 'failed', job_error: String(jobError) })
      .eq('id', takeId)
    return new Response(JSON.stringify({ ok: true }), {
      headers: { 'Content-Type': 'application/json', ...CORS },
    })
  }

  const {
    score, flags, measureLayout, audioAlignment,
    analysisQuality, analysisBackend, pipelineDebug,
    parsedScoreNotes, scorePath, analysisEvidence,
    performanceErrorAssessment, scorePracticeInsights,
  } = body as {
    score:            number
    flags:            unknown[]
    measureLayout:    unknown
    audioAlignment:   unknown
    analysisQuality:  unknown
    analysisBackend:  string
    pipelineDebug:    unknown
    parsedScoreNotes: unknown
    scorePath:        string | null
    analysisEvidence: unknown
    performanceErrorAssessment: unknown
    scorePracticeInsights:      unknown
  }

  console.log('[analysis-webhook] writing result for take', takeId,
    '| score:', score, '| flags:', (flags ?? []).length,
    '| backend:', analysisBackend,
    '| cacheWrite:', Boolean(parsedScoreNotes && scorePath))

  // Write analysis result
  const { error: dbErr } = await admin
    .from('takes')
    .update({
      job_status:       'done',
      job_error:        null,
      score,
      flags,
      measure_layout:   measureLayout  ?? null,
      audio_alignment:  audioAlignment ?? null,
      analysis_quality: analysisQuality ?? null,
      analysis_backend: analysisBackend ?? null,
      pipeline_debug:   pipelineDebug  ?? null,
      performance_error_assessment: performanceErrorAssessment ?? null,
      score_practice_insights:      scorePracticeInsights      ?? null,
    })
    .eq('id', takeId)

  if (dbErr) {
    console.error('[analysis-webhook] db update failed:', dbErr.message)
    return new Response(JSON.stringify({ error: dbErr.message }), {
      status: 500, headers: { 'Content-Type': 'application/json', ...CORS },
    })
  }

  // Awaited on purpose, unlike the fire-and-forget writes below it. This bundle
  // is by far the largest write in this handler (up to ~300-400 KB at evidence.py's
  // 2000/2000 caps), this function has no EdgeRuntime.waitUntil, and the isolate
  // can tear down as soon as we `return new Response` — so fire-and-forget was
  // liable to lose the write outright, leaving analysis_evidence sparse while
  // every analysis still looked green. Awaiting is safe: the `takes` update above
  // has already committed (and its dbErr guard already returned on failure), so
  // this only delays the 200 handed back to the Modal worker, which nothing
  // blocks on. The .catch stays, so a failed evidence write still cannot throw
  // into the handler and cannot fail the analysis the student is waiting for.
  if (analysisEvidence && typeof analysisEvidence === 'object') {
    await admin.from('analysis_evidence')
      .upsert({
        take_id: takeId,
        version: Number((analysisEvidence as { version?: number }).version ?? 1),
        bundle:  analysisEvidence,
      }, { onConflict: 'take_id' })
      .then(() => console.log('[analysis-webhook] evidence stored for', takeId))
      .catch((e: Error) => console.warn('[analysis-webhook] evidence write failed:', e.message))
  }

  // Store freshly-parsed score notes in cache (fire-and-forget).
  //
  // (I2) Do NOT cache a parse carrying unresolved measures. This is the
  // same class of problem worker.py's `_degraded` guard exists for (see
  // its comment there: "a poisoned row costs every future take on this
  // score", cleared only by manual row delete) — that guard was never
  // extended to cover this case. score_cache is keyed on score_path,
  // which is the photo's CONTENT HASH, shared by every take that reuses
  // that photo. If one read of one bar comes back unresolved, caching it
  // here suppresses that bar's feedback (D1: an unresolved measure
  // produces no score-dependent output) for every future take of the
  // same page, forever, with no signal anything is stuck. The take this
  // request is for still gets its own unresolved measures — D1 requires
  // `unresolved` to be preserved through THIS take's analysis, and
  // `parsedScoreNotes` above (the `takes` row update) is untouched by
  // this guard. Only the shared, content-hash-keyed cache write is
  // skipped. A cache miss costs one re-read; this costs every future
  // take on this score.
  const unresolvedCount = Number(
    (parsedScoreNotes as { unresolved_measure_count?: number } | null)?.unresolved_measure_count ?? 0
  )
  // See shouldCacheScoreParse's own comment: a TOTAL failure (budget
  // exhausted, download error, unparseable response) must never overwrite
  // whatever is already cached under this shared content-hash key — that
  // bug once destroyed a student's own manually-corrected transcription
  // in production.
  //
  // (2026-11-29 finalization) shouldCacheScoreParse alone only judges the
  // INCOMING result's shape — it says nothing about what's already cached.
  // A stale or concurrent analysis run can produce a perfectly well-formed,
  // nonempty parse that is still wrong to write here: isScoreCacheRowProtected
  // checks the EXISTING row (read fresh, right before deciding) and refuses
  // to let this background write touch a row a human has already approved
  // or hand-corrected, no matter how good the incoming result looks. Only
  // correct-score/review-score may move a protected row forward.
  if (parsedScoreNotes && scorePath && shouldCacheScoreParse(parsedScoreNotes, unresolvedCount)) {
    admin.from('score_cache')
      .select('review_status, correction_source')
      .eq('score_path', scorePath)
      .maybeSingle()
      .then(({ data: existingRow }) => {
        if (isScoreCacheRowProtected(existingRow)) {
          console.log('[analysis-webhook] not caching score parse: existing row for', scorePath,
            'is human-approved or hand-corrected — never overwritten by a background analysis run')
          return
        }
        return admin.from('score_cache')
          .upsert({ score_path: scorePath, parsed_notes: parsedScoreNotes }, { onConflict: 'score_path' })
          .then(() => console.log('[analysis-webhook] score cache written for', scorePath))
      })
      .catch((e: Error) => console.warn('[analysis-webhook] score cache write failed:', e.message))
  } else if (parsedScoreNotes && scorePath) {
    console.log('[analysis-webhook] not caching score parse: '
      + unresolvedCount + ' unresolved measure(s), or a total failure — '
      + 'never written under the shared content-hash cache key')
  }

  // Generate practice plan with Haiku (fire-and-forget — doesn't block response)
  const anthropicKey = Deno.env.get('ANTHROPIC_API_KEY')
  if (anthropicKey && Array.isArray(flags) && flags.length > 0) {
    // Fetch piece metadata from take so we can personalize the plan
    admin.from('takes')
      .select('piece_title, instrument')
      .eq('id', takeId)
      .maybeSingle()
      .then(async ({ data: take }) => {
        try {
          const plan = await generatePracticePlan({
            flags,
            pieceTitle:   take?.piece_title  ?? 'this piece',
            instrument:   take?.instrument   ?? 'your instrument',
            anthropicKey,
          })
          if (plan) {
            await admin.from('takes').update({ practice_plan: plan }).eq('id', takeId)
            console.log('[analysis-webhook] practice plan written for take', takeId)
          }
        } catch (e) {
          console.warn('[analysis-webhook] practice plan generation failed:', (e as Error).message)
        }
      })
      .catch(() => {})
  }

  return new Response(JSON.stringify({ ok: true }), {
    headers: { 'Content-Type': 'application/json', ...CORS },
  })
})
