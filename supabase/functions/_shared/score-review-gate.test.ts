// Run: deno test supabase/functions/_shared/score-review-gate.test.ts
// Zero network, zero cost — pure unit tests of the review-gate decision.
// See "MEDIANT — Implement Score Verification Before Grading", Task 4.

import { assertEquals, assertNotEquals } from 'https://deno.land/std@0.168.0/testing/asserts.ts'
import {
  computeTranscriptionFingerprint, currentReviewEngineVersion, isMusicXmlReplacementPath,
  isScoreApprovedForGrading, isScoreCacheRowProtected, looksLikeDeterministicScoreBytes,
  measuresFromScoreCacheRow, ownsScorePath, scoreNeedsReview, shouldCacheScoreParse,
  type ScoreReviewEnv, type ScoreReviewRow,
} from './score-review-gate.ts'

function fakeEnv(vars: Record<string, string>): ScoreReviewEnv {
  return { get: (key: string) => vars[key] }
}

const SCORE_A = { measures: [{ number: 1, notes: [{ pitch: 'C4', is_rest: false, beat: 1, duration_beats: 1 }] }] }
const SCORE_B = { measures: [{ number: 1, notes: [{ pitch: 'D4', is_rest: false, beat: 1, duration_beats: 1 }] }] }

async function approvedRow(parsedNotes: unknown, engineVersion = 'v1'): Promise<ScoreReviewRow> {
  return {
    review_status: 'approved',
    review_engine_version: engineVersion,
    review_fingerprint: await computeTranscriptionFingerprint(parsedNotes),
    parsed_notes: parsedNotes,
  }
}

Deno.test('[1] an approved row at the current engine version, fingerprint matching live content, is approved for grading', async () => {
  const env = fakeEnv({})
  const row = await approvedRow(SCORE_A)
  assertEquals(await isScoreApprovedForGrading(row, env), true)
})

Deno.test('[3] an unreviewed (pending) score is never approved for grading', async () => {
  const env = fakeEnv({})
  const row: ScoreReviewRow = { review_status: 'pending', review_engine_version: null, review_fingerprint: null, parsed_notes: SCORE_A }
  assertEquals(await isScoreApprovedForGrading(row, env), false)
})

Deno.test('[3] no score_cache row at all (never previewed) is never approved for grading', async () => {
  const env = fakeEnv({})
  assertEquals(await isScoreApprovedForGrading(null, env), false)
})

Deno.test('[2] a rejected score is never approved for grading', async () => {
  const env = fakeEnv({})
  const row: ScoreReviewRow = { review_status: 'rejected', review_engine_version: 'v1', review_fingerprint: null, parsed_notes: SCORE_A }
  assertEquals(await isScoreApprovedForGrading(row, env), false)
})

Deno.test('[4] an approved score at the SAME engine version is approved again without re-review', async () => {
  const env = fakeEnv({ MEDIANT_SCORE_REVIEW_ENGINE_VERSION: 'page-omr-2026-11' })
  const row = await approvedRow(SCORE_A, 'page-omr-2026-11')
  assertEquals(await isScoreApprovedForGrading(row, env), true)
})

Deno.test('[5] an approved score at a DIFFERENT (changed) engine version requires review again', async () => {
  const env = fakeEnv({ MEDIANT_SCORE_REVIEW_ENGINE_VERSION: 'page-omr-2027-01' })
  const row = await approvedRow(SCORE_A, 'page-omr-2026-11')
  assertEquals(await isScoreApprovedForGrading(row, env), false)
})

Deno.test('[Task1-1] computeTranscriptionFingerprint is deterministic for the same content', async () => {
  assertEquals(await computeTranscriptionFingerprint(SCORE_A), await computeTranscriptionFingerprint(SCORE_A))
})

Deno.test('[Task1-1] computeTranscriptionFingerprint differs for different content', async () => {
  assertNotEquals(await computeTranscriptionFingerprint(SCORE_A), await computeTranscriptionFingerprint(SCORE_B))
})

Deno.test('[Task1-1] fingerprint is stable across key order (object key order never changes the hash)', async () => {
  const reordered = { measures: [{ notes: [{ duration_beats: 1, beat: 1, is_rest: false, pitch: 'C4' }], number: 1 }] }
  assertEquals(await computeTranscriptionFingerprint(SCORE_A), await computeTranscriptionFingerprint(reordered))
})

Deno.test('[Task1-2] an approved row whose parsed_notes changed since approval (e.g. analysis-webhook overwrote it) fails the fingerprint check and requires review again', async () => {
  const env = fakeEnv({})
  const row = await approvedRow(SCORE_A)
  // Simulate exactly analysis-webhook's own real-world write: parsed_notes
  // changes, review_status/engine_version/fingerprint do not (that upsert
  // never touches them).
  const mutated: ScoreReviewRow = { ...row!, parsed_notes: SCORE_B }
  assertEquals(await isScoreApprovedForGrading(mutated, env), false)
})

Deno.test('[Task1-2] an approved row with no fingerprint stored at all is never approved (defends against a pre-fingerprint legacy row)', async () => {
  const env = fakeEnv({})
  const row: ScoreReviewRow = { review_status: 'approved', review_engine_version: 'v1', review_fingerprint: null, parsed_notes: SCORE_A }
  assertEquals(await isScoreApprovedForGrading(row, env), false)
})

Deno.test('currentReviewEngineVersion defaults to "v1" when unconfigured', () => {
  assertEquals(currentReviewEngineVersion(fakeEnv({})), 'v1')
})

Deno.test('currentReviewEngineVersion reflects the configured secret', () => {
  assertEquals(currentReviewEngineVersion(fakeEnv({ MEDIANT_SCORE_REVIEW_ENGINE_VERSION: 'x' })), 'x')
})

Deno.test('[6] scoreNeedsReview is false for MusicXML/MXL and other non-image mime types', () => {
  assertEquals(scoreNeedsReview('application/vnd.recordare.musicxml+xml'), false)
  assertEquals(scoreNeedsReview('application/zip'), false)
  assertEquals(scoreNeedsReview(null), false)
  assertEquals(scoreNeedsReview(undefined), false)
})

Deno.test('scoreNeedsReview is true for image and PDF scores', () => {
  assertEquals(scoreNeedsReview('image/jpeg'), true)
  assertEquals(scoreNeedsReview('image/png'), true)
  assertEquals(scoreNeedsReview('application/pdf'), true)
})

// "MEDIANT — Move to Performance-Analysis Accuracy": the fix for a declared
// scoreMimeType being untrustworthy for the review-skip decision — this is
// the actual byte check analyze-performance falls back to.
Deno.test('[ByteSniff] real MXL/XML signatures are recognized regardless of declared mime type', () => {
  assertEquals(looksLikeDeterministicScoreBytes(new TextEncoder().encode('<?xml version="1.0"?><score-partwise/>')), true)
  assertEquals(looksLikeDeterministicScoreBytes(new TextEncoder().encode('   <score-partwise version="4.0">')), true)
  assertEquals(looksLikeDeterministicScoreBytes(new Uint8Array([0x50, 0x4b, 0x03, 0x04, 0, 0, 0, 0])), true)
})

Deno.test('[ByteSniff] a real photo/PDF never passes as deterministic, no matter what it is named or labeled', () => {
  // JPEG magic bytes — what an attacker would actually be pointing scorePath at
  // while spoofing scoreMimeType to something that is not /pdf|image/i.
  assertEquals(looksLikeDeterministicScoreBytes(new Uint8Array([0xff, 0xd8, 0xff, 0xe0, 0, 0, 0, 0])), false)
  // PNG
  assertEquals(looksLikeDeterministicScoreBytes(new Uint8Array([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a])), false)
  // PDF
  assertEquals(looksLikeDeterministicScoreBytes(new TextEncoder().encode('%PDF-1.4')), false)
  // Garbage/unrecognized bytes must also fail safe to "not proven deterministic"
  assertEquals(looksLikeDeterministicScoreBytes(new Uint8Array([1, 2, 3, 4])), false)
  assertEquals(looksLikeDeterministicScoreBytes(new Uint8Array([])), false)
})

Deno.test("[Task2-3] a user owns their own score path", () => {
  assertEquals(ownsScorePath('user-a', 'user-a/scores/abc123-piece.jpg'), true)
})

Deno.test("[Task2-3] a user does NOT own another user's score path by supplying it directly", () => {
  assertEquals(ownsScorePath('user-b', 'user-a/scores/abc123-piece.jpg'), false)
})

Deno.test("[Task2-3] a user cannot claim ownership via a crafted prefix match (user-ab vs user-a)", () => {
  // 'user-ab/...' does NOT start with 'user-a/' (the slash matters) --
  // guards against a naive substring check being fooled by a similar id.
  assertEquals(ownsScorePath('user-a', 'user-ab/scores/abc123-piece.jpg'), false)
})

Deno.test('[Task2-3] a non-string path is never owned by anyone', () => {
  assertEquals(ownsScorePath('user-a', null), false)
  assertEquals(ownsScorePath('user-a', undefined), false)
  assertEquals(ownsScorePath('user-a', 123), false)
})

// "MEDIANT — Make Sheet-Music Corrections Possible": correct-score's
// replace_file mode must refuse anything that isn't a real MusicXML/MXL
// extension BEFORE it ever reaches the Modal preview call, so a renamed
// image can never fall through to a real (paid) vision/OMR read.
Deno.test('[Correction] accepts .musicxml, .xml, and .mxl, case-insensitively', () => {
  assertEquals(isMusicXmlReplacementPath('user-a/scores/abc-piece.musicxml'), true)
  assertEquals(isMusicXmlReplacementPath('user-a/scores/abc-piece.MXL'), true)
  assertEquals(isMusicXmlReplacementPath('user-a/scores/abc-piece.Xml'), true)
})

Deno.test('[Correction] refuses a non-MusicXML extension, including one disguised with a fake suffix', () => {
  assertEquals(isMusicXmlReplacementPath('user-a/scores/abc-piece.jpg'), false)
  assertEquals(isMusicXmlReplacementPath('user-a/scores/abc-piece.pdf'), false)
  // the real extension is .jpg -- '.xml' only appears mid-filename
  assertEquals(isMusicXmlReplacementPath('user-a/scores/abc-piece.xml.jpg'), false)
})

// Root-caused live in production (2026-11-29): a budget-exhausted Claude
// vision re-read returned {measures: [], error: "..."}, which the OLD
// "unresolvedCount === 0" check alone treated as cacheable (zero
// measures means zero of them are "unresolved") and it got upserted
// straight over a student's own prior, manually-corrected transcription
// for the same score_path -- destroying it permanently, since the upsert
// only ever writes `parsed_notes`.
Deno.test('[CacheCorruption] a total failure (error set, zero measures) is never cacheable', () => {
  assertEquals(shouldCacheScoreParse({ measures: [], error: 'paid-call budget exhausted or uncountable before this score read' }, 0), false)
})

Deno.test('[CacheCorruption] zero measures with no error set is still never cacheable (nothing useful to serve)', () => {
  assertEquals(shouldCacheScoreParse({ measures: [] }, 0), false)
})

Deno.test('[CacheCorruption] a real, fully-resolved parse IS cacheable', () => {
  assertEquals(shouldCacheScoreParse(SCORE_A, 0), true)
})

Deno.test('[CacheCorruption] a parse with unresolved measures is still never cacheable, same as before this fix', () => {
  assertEquals(shouldCacheScoreParse(SCORE_A, 2), false)
})

Deno.test('[CacheCorruption] null/undefined parsed_notes is never cacheable', () => {
  assertEquals(shouldCacheScoreParse(null, 0), false)
  assertEquals(shouldCacheScoreParse(undefined, 0), false)
})

Deno.test('[CacheCorruption] an error set alongside otherwise-real measures is still never cacheable', () => {
  assertEquals(shouldCacheScoreParse({ measures: SCORE_A.measures, error: 'partial failure' }, 0), false)
})

// "MEDIANT — Optimize the Actual Cost of Performance Analysis" (2026-11-29):
// a stale or concurrent analysis-webhook write must never overwrite a
// human-approved or human-corrected row, even with a well-formed, nonempty
// incoming result.
Deno.test('[CacheProtection] an approved row is protected, even against a nonempty incoming result', () => {
  assertEquals(isScoreCacheRowProtected({ review_status: 'approved', correction_source: null }), true)
})

Deno.test('[CacheProtection] a row with a correction_source is protected, regardless of review_status', () => {
  assertEquals(isScoreCacheRowProtected({ review_status: 'pending', correction_source: 'manual_edit' }), true)
  assertEquals(isScoreCacheRowProtected({ review_status: null, correction_source: 'replace_file' }), true)
})

Deno.test('[CacheProtection] a pending, uncorrected row is NOT protected (a legitimate first/fresh read may write it)', () => {
  assertEquals(isScoreCacheRowProtected({ review_status: 'pending', correction_source: null }), false)
})

Deno.test('[CacheProtection] a rejected, uncorrected row is NOT protected', () => {
  assertEquals(isScoreCacheRowProtected({ review_status: 'rejected', correction_source: null }), false)
})

Deno.test('[CacheProtection] no existing row at all is NOT protected (first-ever write for this score_path)', () => {
  assertEquals(isScoreCacheRowProtected(null), false)
})

// "MEDIANT — Make First-Time Score Uploads Reliable" (2026-11-30):
// correct-score's 'fetch_current' mode must return an empty array, never
// an error, when there's nothing cached yet -- the direct-edit correction
// workflow is the one recovery path a student has when a first-time
// upload was rejected outright (no score_cache row at all, by design --
// shouldCacheScoreParse never caches a total failure).
Deno.test('[FetchCurrent] no row at all yields an empty measures array, not an error', () => {
  assertEquals(measuresFromScoreCacheRow(null), [])
})

Deno.test('[FetchCurrent] a row with zero measures yields an empty array', () => {
  assertEquals(measuresFromScoreCacheRow({ parsed_notes: { measures: [] } }), [])
})

Deno.test('[FetchCurrent] a row whose parsed_notes has no measures key at all yields an empty array', () => {
  assertEquals(measuresFromScoreCacheRow({ parsed_notes: { error: 'total failure' } }), [])
})

Deno.test('[FetchCurrent] a row with real measures returns them unchanged', () => {
  assertEquals(measuresFromScoreCacheRow({ parsed_notes: SCORE_A }), SCORE_A.measures)
})
