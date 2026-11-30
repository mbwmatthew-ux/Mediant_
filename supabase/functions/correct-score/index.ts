import { serve } from 'https://deno.land/std@0.168.0/http/server.ts'
import { createClient } from 'https://esm.sh/@supabase/supabase-js@2'
import { corsHeaders, requireAuth } from '../_shared/cors.ts'
import { modalProxyAuthHeaders } from '../_shared/modal-auth.ts'
import { shouldPauseForMaintenance } from '../_shared/maintenance-gate.ts'
import { isMusicXmlReplacementPath, measuresFromScoreCacheRow, ownsScorePath } from '../_shared/score-review-gate.ts'

// Score-correction workflow (see "MEDIANT — Make Sheet-Music Corrections
// Possible"). Mediant's score-review checkpoint (preview-score/review-score)
// lets a student confirm or reject a recognized transcription, but gives
// them no way to FIX one that's wrong — their only option was to retake
// the photo and hope a fresh OMR/vision read does better. This endpoint
// is the repair path: it overwrites the SAME score_cache row the take's
// own scorePath already resolves to (the same row preview-score/
// review-score/analyze-performance all read and write — see that
// module's docstring on why score_cache is keyed by path, not by take),
// so the correction becomes "the actual canonical score used by grading"
// the moment it's approved, with zero changes to analyze-performance,
// the score-review gate, or the takes table.
//
// Three modes: 'fetch_current' (read-only — the currently cached
// measures/notes, to seed a direct-edit UI, never a fresh OMR/vision
// read) and two write modes, both ending the same way (score_cache row
// overwritten,
// forced back to review_status: 'pending' — analyze-performance already
// refuses to grade a 'pending' score, so "require fresh approval" is
// enforced by the EXISTING gate, not new logic here):
//
//   'replace_file'  — a verified MusicXML/MXL file replaces the
//                      transcription entirely. Reuses the EXISTING
//                      preview_score Modal endpoint unchanged (it already
//                      parses MusicXML/MXL deterministically via
//                      music21 — see read_score_notes_for_review) by
//                      pointing it at the replacement file instead of
//                      the original photo. Refused if the replacement
//                      doesn't look like a MusicXML/MXL file BEFORE any
//                      Modal call, and refused again after parsing if it
//                      didn't come back as the deterministic ("music21")
//                      engine — this path must never fall through to a
//                      real vision/OMR read (no paid inference here).
//
//   'manual_edit'   — the student's own literal edited measures/notes
//                      replace the transcription. Never inferred or
//                      auto-completed here or in Modal's
//                      render_score_correction (see worker.py's
//                      _validate_correction_measures/_render_score_correction) —
//                      a missing or malformed value is refused back to
//                      the student, never filled in.
serve(async (req: Request) => {
  const CORS = corsHeaders(req)
  if (req.method === 'OPTIONS') return new Response('ok', { headers: CORS })

  const auth = await requireAuth(req)
  if (auth instanceof Response) return auth
  const { user } = auth

  const jsonHeaders = { 'Content-Type': 'application/json', ...CORS }

  // Same posture as preview-score: a correction can still trigger a real
  // Modal call (render_score_correction, or preview_score for a
  // replacement file), so it honors the same maintenance pause.
  if (shouldPauseForMaintenance(user.id, Deno.env)) {
    return new Response(
      JSON.stringify({
        error: 'Score correction is temporarily unavailable while we finish rolling out. '
          + 'Please try again shortly.',
      }),
      { status: 503, headers: jsonHeaders },
    )
  }

  try {
    const { scorePath, scorePaths, mode, replacementPath, measures } = await req.json()

    const ownsPath = (p: unknown): boolean => ownsScorePath(user.id, p)

    const safeScorePaths: string[] = Array.isArray(scorePaths)
      ? scorePaths.filter((p): p is string => typeof p === 'string' && ownsPath(p))
      : []
    if (Array.isArray(scorePaths) && safeScorePaths.length !== scorePaths.length) {
      return new Response(JSON.stringify({ error: 'Forbidden' }), { status: 403, headers: jsonHeaders })
    }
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

    // Read-only: returns the CURRENTLY CACHED transcription (whatever a
    // take's analysis would actually be graded against right now) so the
    // direct-edit UI can seed itself from real values — never a fresh
    // OMR/vision re-read (preview-score's job, and potentially paid);
    // this is a plain score_cache select, no Modal call at all.
    //
    // No row, or a row with zero measures (a total recognition failure —
    // e.g. the engine rejected the page outright, which score_cache never
    // caches in the first place — see shouldCacheScoreParse), is NOT an
    // error here: it means "nothing to seed from," not "something broke."
    // Returns an empty measures array either way, so the direct-edit UI
    // can still start from a blank slate rather than dead-ending — this
    // is the only repair path a student has when the automatic read
    // produced literally nothing to review in the first place (see
    // "MEDIANT — Make First-Time Score Uploads Reliable").
    if (mode === 'fetch_current') {
      const { data: row } = await admin.from('score_cache')
        .select('parsed_notes').eq('score_path', scoreCacheKey).maybeSingle()
      return new Response(JSON.stringify({
        measures: measuresFromScoreCacheRow(row ?? null),
      }), { headers: jsonHeaders })
    }

    let correctedScore: Record<string, unknown>
    let musicxml: string
    let correctionSource: 'replacement_file' | 'manual_edit'

    if (mode === 'replace_file') {
      if (typeof replacementPath !== 'string' || !ownsPath(replacementPath)) {
        return new Response(JSON.stringify({ error: 'Forbidden' }), { status: 403, headers: jsonHeaders })
      }
      // Must look like a MusicXML/MXL file BEFORE any Modal call — this
      // is what keeps "replace with a verified structured score" from
      // ever falling through to a real (paid) vision/OMR read on an
      // image mistakenly renamed with the right extension; a mismatched
      // extension is refused here, not discovered after a paid call.
      if (!isMusicXmlReplacementPath(replacementPath)) {
        return new Response(JSON.stringify({
          error: 'The replacement file must be a MusicXML (.musicxml/.xml) or compressed MXL (.mxl) file.',
        }), { status: 400, headers: jsonHeaders })
      }

      const { data: signedReplacement } = await admin.storage
        .from('sheet-music').createSignedUrl(replacementPath, 1800)
      if (!signedReplacement?.signedUrl) {
        return new Response(JSON.stringify({ error: 'Could not access the replacement file' }), {
          status: 500, headers: jsonHeaders,
        })
      }

      const modalUrl = Deno.env.get('MODAL_SCORE_PREVIEW_URL')
      if (!modalUrl) {
        return new Response(JSON.stringify({ error: 'Score correction is not configured' }), {
          status: 500, headers: jsonHeaders,
        })
      }
      const modalRes = await fetch(modalUrl, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', ...modalProxyAuthHeaders(Deno.env) },
        body: JSON.stringify({
          score_urls: [signedReplacement.signedUrl],
          instrument: '',
        }),
        signal: AbortSignal.timeout(60000),
      }).catch((e) => { console.warn('[correct-score] Modal preview call failed:', e?.message); return null })

      if (!modalRes || !modalRes.ok) {
        return new Response(JSON.stringify({ error: 'Could not read the replacement file. Please try again.' }), {
          status: 502, headers: jsonHeaders,
        })
      }
      const result = await modalRes.json()
      // Refuses anything that didn't come back through the deterministic
      // music21 parse (engine_source === 'music21') -- a renamed image or
      // an unreadable file never becomes "verified" just by reaching this
      // far; "a verified MusicXML/MXL score" means exactly this check.
      if (result.engine_source !== 'music21' || !result.score || !result.musicxml) {
        return new Response(JSON.stringify({
          error: result.error || 'That file could not be verified as a readable MusicXML/MXL score.',
        }), { status: 422, headers: jsonHeaders })
      }
      correctedScore = result.score
      musicxml = result.musicxml
      correctionSource = 'replacement_file'
    } else if (mode === 'manual_edit') {
      if (!Array.isArray(measures) || !measures.length) {
        return new Response(JSON.stringify({ error: 'measures is required and must be a non-empty list' }), {
          status: 400, headers: jsonHeaders,
        })
      }
      const modalUrl = Deno.env.get('MODAL_SCORE_CORRECTION_URL')
      if (!modalUrl) {
        return new Response(JSON.stringify({ error: 'Score correction is not configured' }), {
          status: 500, headers: jsonHeaders,
        })
      }
      const modalRes = await fetch(modalUrl, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', ...modalProxyAuthHeaders(Deno.env) },
        body: JSON.stringify({ measures }),
        signal: AbortSignal.timeout(30000),
      }).catch((e) => { console.warn('[correct-score] Modal render call failed:', e?.message); return null })

      if (!modalRes || !modalRes.ok) {
        return new Response(JSON.stringify({ error: 'Could not render your correction. Please try again.' }), {
          status: 502, headers: jsonHeaders,
        })
      }
      const result = await modalRes.json()
      if (result.error || !result.musicxml) {
        return new Response(JSON.stringify({ error: result.error || 'Could not render your correction.' }), {
          status: 422, headers: jsonHeaders,
        })
      }
      // The student's own literal values, verbatim -- nothing inferred
      // or filled in on this side either.
      correctedScore = { measures, source: 'user_correction' }
      musicxml = result.musicxml
      correctionSource = 'manual_edit'
    } else {
      return new Response(JSON.stringify({ error: "mode must be 'fetch_current', 'replace_file', or 'manual_edit'" }), {
        status: 400, headers: jsonHeaders,
      })
    }

    // Overwrites the SAME row analyze-performance reads by scoreCacheKey —
    // forced back to 'pending' (never auto-approved here, even for the
    // replace_file/music21 path, which DOES auto-approve on a brand-new
    // upload elsewhere) because this is a correction to a score a take
    // may already have been graded against; the student confirms it
    // through the existing review-score endpoint, same as any other
    // preview, before it can be used for a NEW take submission.
    const { error: upsertErr } = await admin.from('score_cache').upsert({
      score_path: scoreCacheKey,
      parsed_notes: correctedScore,
      review_status: 'pending',
      review_engine_version: null,
      review_fingerprint: null,
      reviewed_at: null,
      correction_source: correctionSource,
    }, { onConflict: 'score_path' })

    if (upsertErr) {
      return new Response(JSON.stringify({ error: 'Could not save your correction. Please try again.' }), {
        status: 500, headers: jsonHeaders,
      })
    }

    return new Response(JSON.stringify({
      musicxml,
      measureCount: (correctedScore.measures as unknown[] | undefined)?.length ?? 0,
      reviewStatus: 'pending',
      scorePath: scoreCacheKey,
    }), { headers: jsonHeaders })

  } catch (err) {
    return new Response(JSON.stringify({ error: (err as Error).message }), {
      status: 500, headers: { 'Content-Type': 'application/json', ...CORS },
    })
  }
})
