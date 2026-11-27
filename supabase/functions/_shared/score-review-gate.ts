// Score-review checkpoint gate (see "MEDIANT — Implement Score
// Verification Before Grading"). An image/PDF score is read by page-omr
// or Claude vision — a real, measured error rate, not deterministic
// parsing (see agent_workspace/PAGE_OMR_*.md) — so a student must
// explicitly confirm the recognized notation matches their sheet music
// before any take is graded against it. MusicXML/MXL scores bypass this
// entirely (see analyze-performance/index.ts's own mime-type check,
// which this gate mirrors exactly) since they're parsed deterministically.

export type ScoreReviewEnv = { get(key: string): string | undefined }

export type ScoreReviewRow = {
  review_status: string | null
  review_engine_version: string | null
} | null

// Owner-set escape hatch for Task 3's "invalidate verification if ...
// recognition-engine version changes": bump this secret whenever a
// change to score recognition (toggling MEDIANT_SCORE_ENGINE, a page-omr
// checkpoint/adapter change, a Claude vision prompt rewrite that could
// change what gets recognized) should force every previously-approved
// score back to pending. Deliberately a manual value, not derived from
// a live read of the worker's own engine selection — recomputing that
// live would mean re-reading (and re-paying for) the score on every
// single take submission just to check whether it's still approved,
// which defeats Task 3's "verify once per unchanged cached score" and
// the "zero unnecessary inference costs" priority. No secret configured
// defaults to "v1" so this works out of the box without owner setup.
export function currentReviewEngineVersion(env: ScoreReviewEnv): string {
  return env.get('MEDIANT_SCORE_REVIEW_ENGINE_VERSION') || 'v1'
}

export function isScoreApprovedForGrading(row: ScoreReviewRow, env: ScoreReviewEnv): boolean {
  if (!row || row.review_status !== 'approved') return false
  return row.review_engine_version === currentReviewEngineVersion(env)
}

// Mirrors analyze-performance's own score_cache-eligibility condition
// exactly (scoreMimeType && /pdf|image/i.test(...)) — this gate must
// apply to the SAME set of scores that path treats as image/PDF-sourced,
// no more and no less. MusicXML/MXL (or no score at all) never reaches
// this check, matching Task 2's explicit bypass.
export function scoreNeedsReview(scoreMimeType: string | null | undefined): boolean {
  return Boolean(scoreMimeType && /pdf|image/i.test(scoreMimeType))
}
