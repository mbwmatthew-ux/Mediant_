-- "MEDIANT — Make Sheet-Music Corrections Possible": a score_cache row's
-- parsed_notes can now be overwritten by the student's own explicit
-- correction (a verified MusicXML/MXL replacement file, or a direct
-- measure edit) rather than only by a fresh OMR/vision read. This column
-- is provenance metadata only — it changes no gating logic (review_status
-- / review_fingerprint already force the row back to 'pending' on any
-- correction, same as any other overwrite) — so support/debugging can
-- tell a user-corrected row apart from an original recognition read.
ALTER TABLE public.score_cache
  ADD COLUMN IF NOT EXISTS correction_source TEXT;

DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM pg_constraint WHERE conname = 'score_cache_correction_source_check'
  ) THEN
    ALTER TABLE public.score_cache
      ADD CONSTRAINT score_cache_correction_source_check
      CHECK (correction_source IS NULL OR correction_source IN ('replacement_file', 'manual_edit'));
  END IF;
END $$;

-- No RLS change: score_cache already denies all anon/authenticated access
-- (see 20260701000002_create_score_cache.sql) and is written only by the
-- service role from the new correct-score edge function, mirroring
-- preview-score/review-score's existing access pattern exactly.
