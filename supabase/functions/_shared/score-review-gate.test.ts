// Run: deno test supabase/functions/_shared/score-review-gate.test.ts
// Zero network, zero cost — pure unit tests of the review-gate decision.
// See "MEDIANT — Implement Score Verification Before Grading", Task 4.

import { assertEquals } from 'https://deno.land/std@0.168.0/testing/asserts.ts'
import {
  currentReviewEngineVersion, isScoreApprovedForGrading, scoreNeedsReview,
  type ScoreReviewEnv, type ScoreReviewRow,
} from './score-review-gate.ts'

function fakeEnv(vars: Record<string, string>): ScoreReviewEnv {
  return { get: (key: string) => vars[key] }
}

Deno.test('[1] an approved row at the current engine version is approved for grading', () => {
  const env = fakeEnv({})
  const row: ScoreReviewRow = { review_status: 'approved', review_engine_version: 'v1' }
  assertEquals(isScoreApprovedForGrading(row, env), true)
})

Deno.test('[3] an unreviewed (pending) score is never approved for grading', () => {
  const env = fakeEnv({})
  const row: ScoreReviewRow = { review_status: 'pending', review_engine_version: null }
  assertEquals(isScoreApprovedForGrading(row, env), false)
})

Deno.test('[3] no score_cache row at all (never previewed) is never approved for grading', () => {
  const env = fakeEnv({})
  assertEquals(isScoreApprovedForGrading(null, env), false)
})

Deno.test('[2] a rejected score is never approved for grading', () => {
  const env = fakeEnv({})
  const row: ScoreReviewRow = { review_status: 'rejected', review_engine_version: 'v1' }
  assertEquals(isScoreApprovedForGrading(row, env), false)
})

Deno.test('[4] an approved score at the SAME engine version is approved again without re-review', () => {
  const env = fakeEnv({ MEDIANT_SCORE_REVIEW_ENGINE_VERSION: 'page-omr-2026-11' })
  const row: ScoreReviewRow = { review_status: 'approved', review_engine_version: 'page-omr-2026-11' }
  assertEquals(isScoreApprovedForGrading(row, env), true)
})

Deno.test('[5] an approved score at a DIFFERENT (changed) engine version requires review again', () => {
  const env = fakeEnv({ MEDIANT_SCORE_REVIEW_ENGINE_VERSION: 'page-omr-2027-01' })
  const row: ScoreReviewRow = { review_status: 'approved', review_engine_version: 'page-omr-2026-11' }
  assertEquals(isScoreApprovedForGrading(row, env), false)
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
