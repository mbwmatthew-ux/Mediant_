-- Score-review checkpoint (see "MEDIANT — Implement Score Verification
-- Before Grading"). An image/PDF score's recognized notation has a real,
-- measured error rate (page-omr/Claude vision), so a student must
-- explicitly confirm it matches their sheet music before a take is
-- graded against it. Review status lives on score_cache itself —
-- already the shared, content-hash-keyed cache for a score's parsed
-- notes — so "verify once per unchanged cached score" falls out of the
-- existing cache key for free, with no new table.
ALTER TABLE public.score_cache
  ADD COLUMN IF NOT EXISTS review_status TEXT NOT NULL DEFAULT 'pending',
  ADD COLUMN IF NOT EXISTS review_engine_version TEXT,
  ADD COLUMN IF NOT EXISTS reviewed_at TIMESTAMPTZ;

DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM pg_constraint WHERE conname = 'score_cache_review_status_check'
  ) THEN
    ALTER TABLE public.score_cache
      ADD CONSTRAINT score_cache_review_status_check
      CHECK (review_status IN ('pending', 'approved', 'rejected'));
  END IF;
END $$;

-- No RLS change: score_cache already denies all anon/authenticated
-- access (see 20260701000002_create_score_cache.sql) and is read/written
-- only by the service role from preview-score, review-score, and
-- analyze-performance — review status is server-mediated workflow
-- state, never read or written directly by a client.
