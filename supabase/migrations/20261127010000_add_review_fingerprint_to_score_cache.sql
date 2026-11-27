-- "MEDIANT — Score Review: Final Predeployment Corrections", Task 1: bind
-- a review approval to a content fingerprint of the exact transcription
-- shown to the student, not just to the score_cache row it happened to
-- live in. Without this, analysis-webhook's own pre-existing score_cache
-- upsert (which updates parsed_notes on a cache miss and never touches
-- review_status) could silently replace an approved transcription with a
-- different, never-reviewed one while review_status stayed 'approved'.
ALTER TABLE public.score_cache
  ADD COLUMN IF NOT EXISTS review_fingerprint TEXT;
