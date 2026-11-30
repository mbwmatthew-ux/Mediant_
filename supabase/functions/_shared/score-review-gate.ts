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
  review_fingerprint: string | null
  parsed_notes: unknown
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

// Deterministic content fingerprint of a parsed-score dict — sorts object
// keys at every level before stringifying so the hash never depends on
// insertion/column order (Postgres JSONB round-trips do not guarantee
// that), only on actual content. Used to bind a review decision to the
// EXACT transcription the student was shown, not merely to the row it
// happened to live in.
function canonicalStringify(value: unknown): string {
  if (Array.isArray(value)) return `[${value.map(canonicalStringify).join(',')}]`
  if (value !== null && typeof value === 'object') {
    const keys = Object.keys(value as Record<string, unknown>).sort()
    return `{${keys.map(k => `${JSON.stringify(k)}:${canonicalStringify((value as Record<string, unknown>)[k])}`).join(',')}}`
  }
  return JSON.stringify(value)
}

export async function computeTranscriptionFingerprint(parsedNotes: unknown): Promise<string> {
  const bytes = new TextEncoder().encode(canonicalStringify(parsedNotes))
  const digest = await crypto.subtle.digest('SHA-256', bytes)
  return Array.from(new Uint8Array(digest)).map(b => b.toString(16).padStart(2, '0')).join('')
}

// A score is approved for grading only when ALL of: (1) a human actually
// approved it, (2) at the engine version still current, AND (3) the
// transcription actually cached right now hashes to what was approved —
// catching the case where some OTHER write (most concretely:
// analysis-webhook's own pre-existing score_cache upsert, which updates
// `parsed_notes` on a cache miss without touching review_status at all)
// silently replaced the approved transcription with a different one while
// leaving review_status='approved' untouched. Never trust review_status
// alone — it is only ever meaningful paired with the fingerprint check
// against whatever parsed_notes currently lives in the row the caller is
// about to actually use for grading, so call this with the SAME row's
// parsed_notes that will be passed through to the worker.
export async function isScoreApprovedForGrading(row: ScoreReviewRow, env: ScoreReviewEnv): Promise<boolean> {
  if (!row || row.review_status !== 'approved') return false
  if (row.review_engine_version !== currentReviewEngineVersion(env)) return false
  if (!row.review_fingerprint) return false
  const liveFingerprint = await computeTranscriptionFingerprint(row.parsed_notes)
  return liveFingerprint === row.review_fingerprint
}

// Every score storage path in this app is namespaced by its uploader's
// own user.id (`${user.id}/scores/...` — see NewRecordingModal.jsx and
// UploadPieceModal.jsx), so this single check is what actually prevents
// Task 2's named risks: User B can never name a path under User A's
// prefix, so User B can never preview, review, or retrieve User A's
// score_cache row by supplying its path/hash — the row is simply
// unreachable from a request authenticated as User B. Shared by
// preview-score and review-score (both only ever touch score_cache
// through a path that has passed this check first).
export function ownsScorePath(userId: string, path: unknown): boolean {
  return typeof path === 'string' && path.startsWith(`${userId}/`)
}

// Extracted for testability (see "MEDIANT — Make Sheet-Music Corrections
// Possible"): correct-score's replace_file mode must never let a
// mis-extensioned file (most concretely: an image renamed to end in
// .xml) reach the real Modal preview call, since that call could fall
// through to a real paid vision/OMR read instead of the free,
// deterministic music21 parse this mode exists to guarantee.
export function isMusicXmlReplacementPath(path: string): boolean {
  return /\.(musicxml|xml|mxl)$/i.test(path)
}

// Extracted for testability, and to give analysis-webhook's score_cache
// write a single, well-tested decision instead of an inline condition.
// Root-caused live in production: a budget-exhausted re-read came back
// with parsed_notes = {measures: [], error: "..."}, which passed the OLD
// "unresolvedCount === 0" check (there were no measures to BE unresolved)
// and got upserted straight over a student's own prior, manually-corrected
// transcription for the same score_path — permanently destroying it, since
// the upsert only ever writes `parsed_notes`. A cache MISS costs one
// re-read next time; writing a total failure over good data costs the
// correction itself. unresolvedCount===0 still gates the OTHER case this
// guard already covered (a parse with some measures left unresolved).
export function shouldCacheScoreParse(
  parsedNotes: unknown,
  unresolvedCount: number,
): boolean {
  if (!parsedNotes || typeof parsedNotes !== 'object') return false
  const notes = parsedNotes as { measures?: unknown[]; error?: unknown }
  const hasRealMeasures = Array.isArray(notes.measures) && notes.measures.length > 0
  const isTotalFailure = Boolean(notes.error) || !hasRealMeasures
  return unresolvedCount === 0 && !isTotalFailure
}

// "MEDIANT — Optimize the Actual Cost of Performance Analysis" (2026-11-29),
// finalizing cache integrity: shouldCacheScoreParse above only looks at the
// SHAPE of the incoming result (empty/errored vs. real) -- it says nothing
// about what's already sitting in the row being overwritten. A stale or
// concurrent analysis run can produce a perfectly well-formed, nonempty
// parse that is nonetheless WRONG for this score_path (wrong engine
// version, a race against another in-flight read, simply a worse read than
// what a human already confirmed) -- shouldCacheScoreParse alone would
// happily let that overwrite a transcription a human already approved or
// hand-corrected. review_status='approved' and correction_source are both
// set ONLY by a real human action (review-score's explicit decision,
// correct-score's explicit submission) -- once either is true, analysis-
// webhook's own background write must never touch parsed_notes again,
// regardless of how the incoming result looks. Only correct-score/review-
// score themselves may move a protected row forward (and correct-score
// already resets review_status to 'pending' + correction_source on its own
// write, so a later correction is never blocked by this check).
export function isScoreCacheRowProtected(
  existingRow: { review_status?: string | null; correction_source?: string | null } | null,
): boolean {
  if (!existingRow) return false
  return existingRow.review_status === 'approved' || Boolean(existingRow.correction_source)
}

// Mirrors analyze-performance's own score_cache-eligibility condition
// exactly (scoreMimeType && /pdf|image/i.test(...)) — this gate must
// apply to the SAME set of scores that path treats as image/PDF-sourced,
// no more and no less. MusicXML/MXL (or no score at all) never reaches
// this check, matching Task 2's explicit bypass.
export function scoreNeedsReview(scoreMimeType: string | null | undefined): boolean {
  return Boolean(scoreMimeType && /pdf|image/i.test(scoreMimeType))
}

// "MEDIANT — Move to Performance-Analysis Accuracy" (2026-11-29): scoreNeedsReview
// above decides from the CLIENT-SUPPLIED scoreMimeType field of the
// analyze-performance request body — which is just JSON the caller wrote,
// not evidence about what is actually stored at scorePath. A caller can
// send any scoreMimeType that doesn't match /pdf|image/i (omit it, or
// claim "application/xml") while scorePath still names their own real,
// unreviewed/rejected photo; scoreNeedsReview then returns false and the
// review-required gate never runs at all, even though worker.py's own
// sniff_score_kind (run after dispatch, on the REAL bytes) will correctly
// detect it as a visual score and run a brand-new, never-approved OMR
// read that gets graded immediately. This is the one trustworthy signal
// that can't be spoofed by editing a request body: the file's own magic
// bytes, checked the same way worker.py's sniff_score_kind checks them.
// Only a confirmed MusicXML/MXL signature may bypass review — anything
// else (a real image/PDF, unrecognized bytes, or a failed/short read)
// must fall back to requiring review, never to skipping it.
export function looksLikeDeterministicScoreBytes(headBytes: Uint8Array): boolean {
  if (headBytes.length >= 4
    && headBytes[0] === 0x50 && headBytes[1] === 0x4b && headBytes[2] === 0x03 && headBytes[3] === 0x04) {
    return true // PK\x03\x04 — a zip container, which is what a real .mxl file is
  }
  let start = 0
  while (start < headBytes.length && headBytes[start] <= 0x20) start++
  const text = new TextDecoder('utf-8', { fatal: false }).decode(headBytes.slice(start, start + 32))
  return text.startsWith('<?xml') || text.startsWith('<score-partwise') || text.startsWith('<score-timewise')
}

// "MEDIANT — Make First-Time Score Uploads Reliable" (2026-11-30):
// correct-score's 'fetch_current' mode used to 404 when score_cache had
// no row, or a row with zero measures, for this score_path -- exactly
// the shape a rejected first-time upload leaves behind (shouldCacheScoreParse
// never caches a total failure in the first place). That made "Edit the
// notes directly" a dead end for a student whose very first upload was
// rejected: there was nothing to seed the editor from, and no path
// forward except re-uploading a different photo. An empty array is not
// an error -- it just means "nothing recognized yet to start from,"
// which the direct-edit UI can still build on from a blank measure.
export function measuresFromScoreCacheRow(
  row: { parsed_notes?: unknown } | null,
): unknown[] {
  const parsedMeasures = (row?.parsed_notes as { measures?: unknown[] } | null)?.measures
  return Array.isArray(parsedMeasures) ? parsedMeasures : []
}
