# Changelog — Practapal (formerly Mediant)

## 2026-11-30 (4) — Decisive diagnostic: the mistake-detection failure is in the comparator, not alignment

- Ran the one decisive diagnostic the directive asked for: real CREPE events, measure assignment via DTW vs via MusicNet's own independently-verified ground-truth timing (bypassing DTW, not grading it) — same unmodified `find_wrong_note_candidates` both ways.
- **Result: verified alignment changed nothing.** Recall on 6 pre-built real injected-mistake fixtures stayed 0/6 either way. False positives on the full 18-piece correct-performance set were slightly worse with verified alignment (11/18, 41 flags) than with DTW (10/18, 38) — not better. Alignment is not the bottleneck.
- Followed up on why: CREPE accurately detects the real injected wrong pitch in all 6 cases (65-89% confidence) — not an audio-event failure. Traced the suppression to two concrete mechanisms inside `find_wrong_note_candidates` itself: (1) the squeak filter's own confidence threshold (70) sits above the main evidence gate's (65), discarding real evidence in that band as a false squeak (3/6 cases); (2) the measure-wide "far enough from every pitch in the bar" tolerance also excuses a genuine wrong note whenever it lands near some unrelated pitch elsewhere in a dense measure (6/6 cases, confirmed).
- Separately diagnosed the persistent one-measure offset without assuming a cause: not pickup/numbering (starts near zero), not tempo drift (not monotonic) — a sharp, localized DTW derailment during dense/fast passages that recovers afterward, consistent with CREPE's already-known event-extraction unreliability there.
- **Decision:** fix the comparator's measure-wide pitch tolerance (the 6/6-confirmed mechanism) as the single highest-value next correction, with the squeak-filter dead zone as a smaller complementary fix. No new alignment algorithm. Not implemented this round — diagnosis and decision only, per the directive.
- No production code touched. 3 new diagnostic scripts, zero paid API calls. Commit `282ad92`.

## 2026-11-30 (3) — Tested the tempo-adaptive chroma/CQT alignment fix: NO-GO, explained

- Implemented the previously-identified fix for the chroma/CQT alignment experiment's known regression on fast pieces (2244, 2289): a tempo-adaptive frame hop (`adaptive_frame_hop_sec`) replacing the old fixed 0.10s value. 7 new regression tests, all passing.
- Re-ran the real frozen 6-piece set (baseline first, to confirm the regression still reproduces under current `worker.py`, then with the fix) and the full 18-piece false-positive set, same harness, apples-to-apples.
- **Result: does not fix the regression.** Accuracy on the two targeted pieces was statistically unchanged (2244: 47.1%→46.7%; 2289: 85.4%→84.3%). Root cause: the dominant failure mode is a near-constant one-measure offset (not scattered noise), pointing at the template's single average-tempo assumption, not frame resolution — finer sampling of the same wrong model doesn't help. The hybrid also introduced 6 new false positives on 2244 where production has zero.
- Broader 18-piece FP check was directionally better in aggregate (8/18 vs 10/18 pieces, 34 vs 38 flags) but not uniform — 3 pieces improved, 3 got worse.
- Stopped here per the directive, rather than trying another speculative parameter — a real fix would need local/dynamic tempo tracking, a much larger scope.
- No production code touched (standalone validation scripts only). Zero cost impact. Commit `c1e62c7`. **Verdict: BLOCKED for broader accuracy validation via this specific approach** — the underlying mistake-detection defect remains open.

## 2026-11-29 (3) — Closed a scoreMimeType review-bypass; re-confirmed the audio-detector accuracy defect is current

- Verified the correction-UI deployment is genuinely live (GitHub deployment API + live bundle check for the new UI strings), per the directive.
- **Found and fixed a real security/correctness defect while checking it.** `analyze-performance`'s review-required gate trusted the client-supplied `scoreMimeType` body field; a caller sending a value that doesn't match `/pdf|image/i` (omit it, or lie) while `scorePath` still named their own real, unreviewed photo skipped review entirely, even though `worker.py`'s own byte-sniffing would still run a fresh, never-approved OMR read and grade the take against it immediately. Fixed with a magic-byte sniff (`looksLikeDeterministicScoreBytes`) that verifies any "safe to skip review" claim against the file's real bytes — only on that narrow path, failing safe to "review required" on any sniff failure. 38/38 tests passing. Commit `2cf9b52`, deployed, pushed.
- **Re-ran the existing, zero-cost audio-detector evaluation harness against current code** (DTW/alignment fixes have landed since the original Oct-31 measurement, so the old numbers needed re-verification). Confirmed current, not stale: wrong-pitch recall still ~0%; false-positive rate on 18 real, completely correct MusicNet performances is now 10/18 (55.6%), 37 false flags — same order of magnitude as before, not improved by the intervening alignment fixes. No new fix attempted (three prior dedicated sprints already concluded no safe narrow comparator patch exists); the chroma/CQT alignment experiment remains the one concrete, mostly-validated next step, not yet re-validated.
- Cost impact: zero. Evaluation was 100% local/CPU, no Claude/Gemini calls. The one shipped code change is a cheap Storage-only Range-fetch on a rare path.

## 2026-11-30 (2) — First-time score-upload rejection is now actually recoverable — DEPLOYED

- Traced the real UX for a first-time photo copista rejects (no take exists yet) and found 3 concrete integration gaps: (1) the already-uploaded video got silently re-uploaded and orphaned on any retry — fixed with a `mediaUnchanged` check and a new `invalidateScoreUpload()` helper; (2) the file picker couldn't select `.musicxml/.xml/.mxl` even though the rejection screen recommends it — added them; (3) the correction workflow (`ScoreCorrectionModal`) was only reachable from an existing take's Analysis view, so a first-time rejection had no way to reach it at all — wired it directly into `NewRecordingModal`'s rejection flow.
- That wiring surfaced a deeper dead end: `correct-score`'s `fetch_current` 404'd whenever nothing was cached yet — exactly what a rejected first-time upload leaves behind. Now returns an empty array instead of an error; the editor seeds one blank measure to build from.
- Also fixed a real correctness gap this surfaced: a corrected resubmit must still send the original image/PDF `scoreMimeType` even after `scoreFiles` is cleared, or `analyze-performance`'s review-required gate silently skips itself instead of correctly re-checking approval.
- 4 new tests (36/36 total), build/lint clean, zero `worker.py` changes (cost/ceiling/maintenance mode untouched by construction).
- **Deployed**: `supabase functions deploy correct-score` (owner-confirmed) + pushed to `origin/main` (`273ede7`) for Vercel. Commit `273ede7`.

## 2026-11-30 — Verified the deployed copista default end-to-end against real fixtures — READY FOR CONTROLLED TESTING

- Called the already-deployed `staging_score_copista` Modal function directly (the real production artifact, not a re-implementation) against 10 real-fixture cases: the 3 known hard real-world cases from the earlier integration round (Home Alone real photo, cello, trumpet) plus 7 more from the existing MusicNet visual-validation corpus (clean/mild/severe tiers, real ground truth).
- Result: 6 successful, 4 safely rejected, 0 crashes, 0 fabrications. 2220-clean scored 48/48 measures exact, 98.2% note-level pitch accuracy against real ground truth. Engine-selection fallback confirmed structurally unreachable to Claude vision (mutually-exclusive `elif` dispatch), not just by convention.
- **New honest finding:** realistic (mild-degraded) photos reject noticeably more often than clean ones — only 1 of 6 "realistic" cases succeeded outright, the rest safely caught by the existing overflow guard or a total-parse failure (never silently graded). Clean-tier was 3/3. A meaningful fraction of real first uploads will likely need the correction workflow, not an instant auto-accept.
- Real Modal cost confirmed via `modal billing report`: ~1.4¢ total for all 10 verification pages, consistent with the $0.0003-$0.0017/page estimate. First-time take cost remains ≈$0.045-$0.053 total.
- Zero code defects found; no changes needed. `MEDIANT_MAX_ANALYSIS_SPEND_USD` ($0.25) and `MEDIANT_MAINTENANCE_MODE` both confirmed untouched.

## 2026-11-29 (5) — First-time score reads switched to copista (free, local) instead of Claude vision ($0.6-1.5+/piece) — DEPLOYED

- Traced the true first-time cost: every visual (photo/PDF) score read, including the owner's own, was still going through `read_score_notes_claude` — the owner-only canary that could have routed to a cheaper engine was never actually deployed. Real uncapped cost: $0.98-$1.11 for ONE piece (measured earlier today).
- copista-28m (Modal CPU only, zero paid API calls) was already built and already validated against the real Home Alone/cello/trumpet fixtures this directive names — it just wasn't the default. Unset `MEDIANT_SCORE_ENGINE` now means copista, not Claude vision, in both `read_score_notes_for_review`/`preview_score` and `_score_pipeline`/`run_full_analysis`. `MEDIANT_SCORE_ENGINE=claude_vision` is the new explicit escape hatch; `page_omr` is unchanged (still staging-only).
- Promoted copista's install into the unconditional production image (was staging-only, shared with page-omr); tightened page-omr's own conditional so a copista-only deploy no longer pays its weight. Added `cpu=2.0` to `run_full_analysis`/`preview_score` to match the resource profile copista's cost figures were actually measured under; raised `preview_score`'s timeout (120s→300s) for copista's measured per-page latency.
- No automatic expensive fallback: a copista hard failure routes to the existing correction workflow (upload a verified file / edit measures directly), never to a silent Claude-vision retry.
- Net cost for a first-time (never-cached) take: score read ~$0.0003-0.006 (CPU only) + Gemini ~$0.044 + Haiku coaching ~$0.001-0.003 ≈ **$0.045-$0.053** — meets both the $0.25 ceiling and the $0.05-$0.08 preferred average, including on a photo nobody has ever analyzed before.
- 32/32 + 2/2 new/updated tests, full regression green (same 4 pre-existing fluidsynth failures as baseline, confirmed via `git stash`). **Deployed**: `modal deploy worker.py`, built clean on the first attempt. Verified live, zero cost: still 401 without auth; maintenance mode untouched.
- Commit `861508b`.
- Honest gaps: instrument coverage validated on clarinet/trumpet/cello only; copista's own rest-undercount failure mode (right content, shifted measure numbers) has no dedicated detector, relying on the existing human-review/correction workflow instead — building one was out of scope this round.

## 2026-11-29 (4) — Cache integrity finalized; coaching switched to Haiku (validated, not assumed) — DEPLOYED

- **Cache protection, finalized**: new `isScoreCacheRowProtected` (`score-review-gate.ts`) reads the existing `score_cache` row fresh before any analysis-webhook write and refuses to touch `parsed_notes` once a human has approved (`review_status='approved'`) or corrected (`correction_source` set) it — closes the gap the prior round's `shouldCacheScoreParse` left open (that one only judged the incoming result's shape, not what's already cached). Only `correct-score`/`review-score` may move a protected row forward.
- **Coaching switched from Sonnet to Haiku 5.5** — the main remaining real cost driver once score-reading is cached. Not assumed: ran a bounded, explicitly-approved real comparison (2 Haiku calls, a few cents) using the exact real production facts two real takes already stored, compared against the real Sonnet output already shipped for those same facts. Haiku came back MORE compliant with the prompt's own rules (no hedging on "confirmed" issues, stayed inside the 40-word limit where Sonnet's real output ran 70-86 words, correct "Sharp"/"Flat" intonation titles where Sonnet's real output put a forbidden cents number in every one) while costing ~40-45x less at Haiku 5.5's real $0.10/$0.50-per-1M rate.
- Found and fixed a real accounting bug this surfaced: the cost function priced every Claude call at Sonnet's rate regardless of which model ran — would have silently overstated Haiku's real savings. Now model-aware.
- Net real cost for a cached-score take: Gemini (~$0.044) + coaching (~$0.001-0.003, down from ~$0.08-0.19) ≈ **$0.045-0.047** — inside the preferred $0.05-$0.08 average, not just under the $0.25 ceiling.
- 32/32 + 65/65 new/updated tests, full regression green. **Deployed**: `modal deploy worker.py` + `supabase functions deploy analysis-webhook`. Verified live (zero cost): all endpoints still 401 without auth; maintenance mode untouched.
- Commits `34c3b7c`, `5e6c8a1`.

## 2026-11-29 (3) — P0: cut real per-take cost, not just its reservation

- Triggered by hitting the exact budget-exhausted failure live (see entry below) while re-analyzing: investigated REAL (not worst-case reservation) cost first. A genuine uncapped production run of `read_score_notes_claude` (`modal_worker/probe_result_2243.json`, documented in `AGENT_TASKS.md`) actually cost **$0.98-$1.11 for ONE piece** — hard evidence the architecture, not the accounting, is the real constraint.
- **Biggest fix, a correctness bug not just a cost one**: `analysis-webhook`'s `score_cache` upsert wrote a TOTAL failure (0 measures, `error` set) over whatever was already cached, because `unresolvedCount === 0` is trivially true when there are no measures at all. Confirmed live via DB query that this had already destroyed the user's own manually-corrected transcription for take `aac53bcb`'s score. New `shouldCacheScoreParse` (`score-review-gate.ts`) refuses to cache any total failure. This is what makes repeat takes of an already-reviewed photo genuinely fit $0.25 (just Gemini + coaching, no re-read, ever again).
- Reverted `read_score_notes_claude`'s "always fire 3 parallel reads" (2026-10-09) back to "2 first, 3rd only if they disagree" — that change explicitly traded real dollars for latency; cost is the priority now, same quality.
- `_call_claude_score_batch` no longer reserves a flat `max_tokens=64000` regardless of batch size — right-sized to the batch's real unit count (2000 floor, 4000/unit, 64000 ceiling), so a small read can actually proceed instead of being refused outright every time.
- Found `get_measure_positions_gemini` was a real paid Gemini call with zero budget wiring at all — invisible to the admission gate and to any real-cost accounting. Wired through the same reserve/settle pattern `evaluate_with_gemini` already uses.
- Honest result: $0.25 achieved for the common (repeat-take, cached-score) case; a from-scratch read of a genuinely dense, never-before-seen photo can still exceed it — not papered over.
- Commits `229a567`, `988d61a`, `035298e`. Nothing deployed (per directive), no spend caps raised. Full regression suite green throughout.

## 2026-11-29 (2) — Rest-gap detection upgraded to actual recovery

- Owner's follow-up ask after the detection fix below: "fix Claude vision so that part is actually read," not just flagged. Added `resolve_suspected_rest_gap` + `_recover_suspected_rest_gaps` (`modal_worker/worker.py`): one bounded (max 3/analysis), targeted re-verification call per affected row, asking for an explicit answer per enumerated measure number instead of inferring rest-by-omission — the exact mechanism that let the original bug slip past 3 independent reads. Uses the whole row crop rather than a tight per-measure crop (`align_claude_to_measure_crops`'s own docstring already explains why per-measure crop indexing is untrustworthy inside a misjudged multirest region).
- A confirmed recovery (passes revalidation) is spliced into the graded score with its real notes; an unconfirmed one stays out of the score and keeps the existing human-review warning — never fabricated either way.
- 2 new end-to-end tests (`read_score_notes_claude` through the full mocked pipeline) prove both outcomes directly. 909/909 total. Deployed via `modal deploy`.

## 2026-11-29 — Two real bugs from first live use, both fixed and deployed

- **"Re-analyze this performance now" did nothing visible.** It fired a fire-and-forget call and closed the modal in the same tick; the only feedback (loading/success/error) went to the coach chat, invisible right after a modal closes. Split into a fast, awaited kickoff (errors now show inline in the modal, matching every other action there) and the existing slow background poll-to-completion (still chat-reported — it can take minutes). `src/pages/Analysis.jsx`, `src/components/ScoreCorrectionModal.jsx`. Commit `64af899`.
- **Real OMR bug, found via a real user's actual take**: downloaded and visually inspected the uploaded photo (Home Alone Pt. 2) — a genuine 8-measure rest is followed immediately by 6 measures of real notes, and all three independent Claude score reads agreed to misjudge the rest as 14 measures instead of 8 (a correlated mistake, not noise the existing disagreement-based reconciliation can catch). Added `_detect_suspect_rest_gaps` (`modal_worker/worker.py`): cross-checks Claude's inferred rest gaps against Audiveris's independent row-local read for real non-rest content — detection only, never fabricates notes/durations. Flows through existing plumbing (`score_cache` → `preview-score`) with zero new backend wiring; added a specific warning banner naming the suspect measures to `ScoreReviewModal.jsx` (the existing mandatory review screen). 4 new tests reproducing the real case plus a no-false-positive case; 905/905 total. Commit `06774c0`. Deployed: `modal deploy` + Vercel.
- Also pushed this session's full local history (20 commits, `42403ed..06774c0`) to `origin/main` — it had never been pushed; GitHub and the live site were silently out of sync. Reviewed for secrets/scope first (none found); confirmed safe fast-forward, no force-push.

## 2026-11-28 (3) — Score-correction frontend deployed to production (getmediant.com)

- Discovered the backend-only deploy in the previous entry wasn't enough: this session's entire local `main` (16 commits) had never reached GitHub — `origin/main` was still at `42403ed`, so Vercel's GitHub-integration auto-deploy had nothing new to build, and getmediant.com was serving frontend code from before any of this session's work, including the correction UI.
- Deployed the current local tree straight to the existing linked Vercel project (`mediant-music`) via `vercel deploy --prod`, rather than pushing 16 unreviewed commits of session history to the shared GitHub remote just to trigger the normal pipeline. Confirmed clean `npm run build` first.
- Verified live, zero cost: fetched the deployed bundle and confirmed it contains the new UI copy ("Re-analyze this performance", "Correction saved and approved.") and calls `correct-score`; confirmed it's baked with the correct production Supabase URL (`xcutbsggzykegtbbebqo`); confirmed `correct-score`/`preview-score`/`analyze-performance`/the Modal `render_score_correction` endpoint all still 401 without auth; confirmed maintenance-mode secrets untouched.
- No browser-automation tool was available in this session, so the authenticated click-through smoke test called for by the directive wasn't done — real gap, noted in `AGENT_TASKS.md`, not swept under "zero-cost API checks."
- `origin/main` remains 16 commits behind local HEAD (`86f459e`..`551bcc5` unpushed) — owner decision needed on when to push that history to GitHub; it does not block getmediant.com, which now serves local HEAD directly via the CLI deploy.

## 2026-11-28 (2) — Score-correction workflow finalized, verified end-to-end, and DEPLOYED

- Real end-to-end verification against an isolated LOCAL Supabase stack (Docker, `supabase db reset` + `supabase functions serve`, real auth users, real Postgres/Storage/RLS) — 31/31 checks passed: direct-edit correction, replacement-file correction, file-extension validation (including a disguised `.xml.jpg` rename), grading blocked pre-approval and allowed post-approval with the exact corrected pitches/rests/durations reaching the dispatch payload, and full cross-user isolation (a second account gets 403 on every correction/preview/review/fetch_current call and cannot write to the first account's storage path directly).
- **Found and fixed a real, confirmed, release-blocking defect**: the existing follow-up-take upload flow (`handleFileUpload`, `Analysis.jsx`) never sent `scoreMimeType` to `analyze-performance`, which silently skipped the entire score-review gate (`scoreNeedsReview` requires a pdf/image mime type to activate) for every follow-up take — correction or not. Fixed via a new `inferScoreMimeType(scorePath)` helper (extension-based, mirrors `isVisualScore`'s existing logic) used by both `handleFileUpload` and the new reanalyze handler. Confirmed both the bug and the fix against the real local gate (`e2e_test_reanalyze_fix.py`).
- **New "Re-analyze this performance" action**: after a correction is approved, `ScoreCorrectionModal` now offers to re-run analysis against the same existing recording (`take.video_path`, no re-upload) — reuses the exact mechanism `handleFileUpload` already used for a follow-up take, creates a new take (does not retroactively rewrite the already-graded one, which remains a true historical record). Clearly states the current report does *not* update automatically when the student declines.
- **Deployed to production** (`xcutbsggzykegtbbebqo`): migration `20261128000000` applied directly (scoped — confirmed via a live schema dump that ~9 other "pending"-looking migrations were in fact already applied to production, a pre-existing migration-history tracking quirk unrelated to this feature, left untouched); edge functions `correct-score` and `preview-score` deployed; `modal deploy` shipped `render_score_correction`; `MODAL_SCORE_CORRECTION_URL` secret set. Verified live (zero-cost, no real user/account touched): both edge functions and the new Modal endpoint correctly return 401 without authentication. Maintenance mode secrets left untouched and unread in value (confirmed present/configured, not toggled).
- Full regression unchanged: `test_analysis.py` 734/734, `test_page_omr_adapter.py` 51/51, `test_copista_adapter.py` 36/36, `test_score_correction.py` 16/16. Frontend build/lint clean.

## 2026-11-28 — Score-correction workflow: fix a wrong transcription after the fact

- New entry point on an existing take's Analysis view ("Fix sheet music", next to the score panel, shown whenever the take has an image/PDF score): opens `ScoreCorrectionModal`, offering two repair paths for a wrong recognized transcription.
- **Replace with a verified file**: upload a MusicXML/MXL file; reuses the existing `preview_score` Modal endpoint's deterministic `music21` parse unchanged (refused before any Modal call if the extension isn't `.musicxml`/`.xml`/`.mxl`, and refused again after parsing if it didn't come back through the deterministic engine — never falls through to a paid vision/OMR read).
- **Edit measures directly**: a plain per-note editable list (pitch, duration, rest, articulation, dynamic) per measure, with insert/remove measure and insert/remove note — no notation editor. New Modal endpoint `render_score_correction` (`modal_worker/worker.py`) re-renders the edit as MusicXML for preview, reusing the existing `score_dict_to_musicxml` verbatim; `_validate_correction_measures` rejects malformed/out-of-range input rather than ever filling in or guessing a value.
- New edge function `supabase/functions/correct-score/index.ts` (modes `fetch_current` / `replace_file` / `manual_edit`) overwrites the SAME `score_cache` row the take's `scorePath` already resolves to, forcing `review_status` back to `'pending'` — `analyze-performance`'s existing gate already refuses to grade a `'pending'` score, so "require fresh approval" falls out of the existing gate with zero changes to it. The student re-confirms through the existing `review-score` endpoint, unchanged.
- New `score_cache.correction_source` column (migration `20261128000000`) — provenance only, no gating change.
- Tested against this session's own three documented recognition failures as explicit corrections (not inferred): Home Alone's undercounted 8-measure rest, the cello's merged measure, the trumpet's merged tied-F5 region — all three render correctly when the real values are submitted directly (`modal_worker/test_score_correction.py`, 16/16). Full regression: `test_analysis.py` 734/734, `test_page_omr_adapter.py` 51/51, `test_copista_adapter.py` 36/36, 837/837 total. Frontend `npm run build` and `eslint` on new/changed files clean.
- Owner setup needed before use: `MODAL_SCORE_CORRECTION_URL` Supabase secret, pointing at the new `render_score_correction` Modal endpoint (same pattern as the existing `MODAL_SCORE_PREVIEW_URL`). No `modal deploy` run this round.
- Deno tests added (`score-review-gate.test.ts`) for the new `isMusicXmlReplacementPath` helper — not executed in this environment (no local `deno`), same as the file's existing tests.

## 2026-11-22 (2) — Owner-only canary routing for the hybrid Modal worker (local prep, not deployed)

- `supabase/functions/analyze-performance/worker-routing.ts`: `resolveWorkerUrl(userId, env)` routes to a canary Modal URL only when both `MEDIANT_CANARY_OWNER_USER_ID` and `MEDIANT_CANARY_MODAL_WORKER_URL` are set server-side AND `userId` (the already-JWT-verified `user.id`, never a client-supplied value) matches the owner id. Any missing/partial config falls through to the existing `MODAL_WORKER_URL` for everyone, unchanged.
- `index.ts`'s Modal dispatch now calls `resolveWorkerUrl` instead of reading `MODAL_WORKER_URL` directly, and stamps the existing `pipeline_debug` JSONB column (`takes`, added `20260630000005`) with `routed_to: "canary"` when it fires — no new migration.
- 6 new Deno unit tests (`worker-routing.test.ts`), zero network, all green. Re-verified `test_analysis.py` (728/728), `test_v1_hybrid_integration.py` (2/2), `test_benchmark_full_pipeline.py` (1/1) at HEAD to confirm the P0 alignment fix and the V1/V2 hybrid both remain intact on the worker.py the canary would deploy.
- Commit `12b87a5`. No Modal/Supabase/frontend deployment executed — stopped per the directive's explicit instruction, pending owner approval. See `agent_workspace/AGENT_TASKS.md` → Needs Review for the exact deployment sequence and rollback.

## 2026-11-22 — Fix: DTW alignment measure-1 time collapse (P0 Alignment Correction)

- Root cause: `_dtw_path`'s Sakoe-Chiba band (`max(4, int(max(n, m_len) * 0.25))`) didn't guarantee covering `abs(n - m_len)`. On real MusicNet 2288 (n=1104 audio clusters vs m_len=761 score notes, gap 343 > band 276), the DTW corridor emptied near the matrix's bottom-right corner, the last row went entirely `np.inf`, and the traceback's inf-tied comparisons free-fell back to score index 0 — 342 of 1104 real audio clusters (0.79-56.24s) landed on measure 1.
- This fed `audioAlignment` in the webhook, which `supabase/functions/ask-coach/index.ts` injects verbatim into the coaching chat's prompt — a real student-facing defect, not just an internal metric.
- Fix: `band = max(4, int(max(n, m_len) * 0.25), abs(n - m_len))` — the standard Sakoe-Chiba connectivity condition. One line, `modal_worker/worker.py`.
- Added an independent safeguard in `assess_quality`: detects any measure whose aligned span is a robust outlier against the piece's own tempo + median neighboring-measure span, downgrades trust, and names the measure in a caveat — without touching `audioAlignment`'s actual contents or `scorePracticeInsights`.
- Verified against the real injected-error and control MusicNet 2288 recordings (CREPE/DTW only, zero paid calls): measure 1 now spans 0.25s; the real known A4→F4 injection at ~10.3s now falls exactly inside the corrected measure-4 window; error and control runs agree byte-for-byte on every measure except the one substituted note.
- 4 new regression tests, `test_analysis.py` 727→736, red-green verified. Full suite + `test_benchmark_full_pipeline.py` + `test_v1_hybrid_integration.py` green. Commit `7b369e3`.

## 2026-11-14 — Directive D: local E2E test of V2 persistence/display — GO, two real defects found and fixed

- Installed Docker Desktop (explicitly authorized) to get a disposable local Supabase stack running; `supabase init` + `supabase start`, localhost-only, nothing linked to the hosted project.
- Found and fixed a migration-ordering defect: `20260630000001_create_profiles.sql` referenced `public.teacher_students` (created one migration later) in two RLS policies, breaking any from-scratch migration replay. Moved those two policies into `20260630000002_create_teacher_students.sql`, after the table exists.
- Found and fixed a UI defect: the only control that reveals the "summary" view (where V2's sheet-music practice suggestions render) was gated on `take.flags.length > 0` — always false for V2 takes, so the practice-suggestions feature shipped 2026-11-10 was persisted and returned correctly but unreachable in the UI for every V2 take. Fixed in `src/pages/Analysis.jsx` by also allowing the toggle when there are practice targets to show.
- Verified live, in a real headless-Chromium browser (Playwright, already a repo dependency) against the real app and real edge functions: synthetic V2 result through `analysis-webhook` → persists in `takes` → returns via `job-status` → renders measure, suggestion, and "Based on your sheet music" label, no false "clean performance" claim. V1 control (real flag) still renders correctly, confirming no regression.
- No real recordings, no paid Claude calls, no deployment. Disposable stack and dev server stopped afterward; local-only test secrets deleted. Fixes left uncommitted pending review.

## 2026-11-13 (3) — blind-review protocol frozen in AGENT_TASKS.md, still deferred, no packet assembled

- Owner specified the exact blind-listening-review protocol (≤16 excerpts, half from saved D flags / half independent, HARPSET excerpts show only the original score, randomized hidden-label clip IDs, confirmed/false/ambiguous reported per group and never pooled, recall left unmeasured if too few independent mistakes surface). Recorded verbatim in `AGENT_TASKS.md` (Needs Review) so it can execute exactly once a qualified listener is confirmed.
- Per explicit instruction, did NOT assemble any packet, select any excerpts, or contact/recruit anyone this round — the task stays deferred until the owner confirms a listener is available. No code, scripts, or production files touched.

## 2026-11-13 (2) — close out F/D, blind-review task deferred (no reviewer, no code change)

- Candidate F formally closed as STOP and archived (no further tuning or re-runs); Candidate D remains frozen as the offline detection baseline, unchanged.
- Checked for an "existing blind-review directive" (qualified reviewer judging ≤16 hidden-output excerpts of existing external audio/scores) across `agent_workspace/`, `docs/superpowers/`, `modal_worker/`, and the Obsidian vault — none found, and no reviewer is available to this session. Per the directive's own fallback, marked deferred in `AGENT_TASKS.md` (Needs Review) and stopped; did not reopen app exports, recording recruitment, or dataset searches.
- No code, gates, thresholds, or production files touched. $0.

## 2026-11-13 — research: HARPSET transfer test on candidates D/F — STOP, F archived

- `modal_worker/harpset_sequence_matcher_check.py`: ran the frozen (unmodified, untuned) sequence-matcher candidates D and F from commit `533bd53` against the corrected HARPSET manifest (`e0d25fc`: 13 real harp performances, 26 verified pitch deviations across 8 pieces). D: 20/26 detected+localized, 5/13 originals falsely flagged (1.37% note FP). F: 13/26 detected+localized (exactly meets the ≥13 GO floor), but still 2/13 originals falsely flagged (0.23% note FP) — fails the directive's ≤1/13 bar. All 7 of F's suppressed true detections (relative to D) are confirmed cases of the played pitch's pitch class matching a neighboring score note — the same suppression mechanism that cut FP on synthetic MusicNet injections also removes real hits on this real-mistake corpus, at a steeper cost.
- Also reconciled the previously-reported 0.24% MusicNet dev aggregate against its own per-instrument and per-piece raw counts: all three levels (aggregate 17/7211, per-instrument 1/1913+15/4537+1/761, per-piece sum 17) agree exactly — no counting-rule discrepancy, no rerun needed.
- **Decision: STOP.** F does not clear the directive's own GO bar for broader offline validation; archived as a research result only. No gates/thresholds changed, no new datasets, no production code touched, no paid calls. $0, CPU-only.

## 2026-11-11 — research: neighbor-pitch-class suppression cuts sequence-matcher FP ~80-93%, not shipped to production

- `modal_worker/sequence_matcher_gated_benchmark.py`: applies the already-recommended, never-built neighbor-pitch-class suppression test (named in `cross_model_fp_classification.py`'s own "Decision" section) to `sequence_error_matcher.py`'s substitution flags ("candidate F"). Measured on the same 8-piece/7211-note dev benchmark this week already used: D (unfiltered sequence matcher) 3.51% FP, 6/6 recall → F 0.24% FP, 5/6 recall. A CREPE-cross-model-gate variant ("candidate E") was tried first and found WORSE — it halves recall to 3/6 by reintroducing the exact CREPE-window dependency D was built to avoid — reported as a negative result, not shipped.
- `modal_worker/sequence_matcher_gated_frozen6_check.py` + `basic_pitch_extract_frozen6.py`: re-ran candidate F's FP check on this project's frozen 6-piece held-out set (2204/2218/2222/2297/2244/2289), never opened for tuning before. D 7.55%→F 1.59% FP, every instrument improved, no instrument collapse. Recall generalization is untested on this set (no injected-mistake ground truth exists there) — disclosed, not glossed over.
- `worker.py` and every other production file untouched. F is NOT wired into production — its FP rate (0.24%-1.59%) is still well above production's own near-zero 0.11% (achieved mainly by almost never firing, 0% recall), and swapping it in would be a materially more aggressive detector than ships today — an owner decision, not something to ship on a code-only round.
- Regression: 324 passed (real venv with `omr`/`partitura`/`parangonar`), same 5 pre-existing failures + 1 collection error, unchanged.
- Commit `533bd53`.

## 2026-11-10 (4) — connect scorePracticeInsights to the results UI

- `scorePracticeInsights`/`performanceErrorAssessment` were being silently dropped: `analysis-webhook/index.ts` never persisted either (no DB column existed). Added migration `20261110000000_add_score_practice_insights_to_takes.sql` (`takes.score_practice_insights`, `takes.performance_error_assessment`, JSONB); webhook now writes both; `job-status/index.ts` now selects/returns both; `NewRecordingModal.jsx`'s localStorage `takeRecord` and `Analysis.jsx`'s main `takes` select both carry them through to the UI.
- `Analysis.jsx`: renders up to 5 "Based on your sheet music" practice targets (measure range, part/voice, characteristic, suggestion) in the existing results summary, reusing existing CSS classes only.
- Found and fixed two real pre-existing bugs: the "DETECTED ISSUES" panel and the session-summary card both showed "clean performance"/"no issues detected" whenever `flags` was empty — true for every current V2 take, since no detector runs on that path, which falsely implied a graded clean result. Both now gate on `isExperimentalV2Take` and show honest "mistake detection isn't available yet" copy instead.
- `npm run build` clean, lint unchanged (0 new errors). Could not exercise the Deno edge functions or a live Supabase instance locally (no `deno`/local Supabase stack) — verified by direct code trace instead, flagged as such.
- Commit `1aeed6f`.

## 2026-11-10 (3) — V2: score-grounded practice-target recommendations

- New `modal_worker/score_practice_analysis.py` (`analyze_score_for_practice`): deterministic, score-only analysis of the canonical V2 score — melodic-interval leaps (chord tones never read as sequential leaps; a chord's tones first collapse to one skyline event), note-attack density (ties excluded from the attack count), and simultaneous-voice/chord complexity, all per `(part, voice)` track, all thresholds relative to the piece's own median. Produces up to 5 ranked, measure-specific targets with numeric evidence and a concrete suggestion; empty evidence yields an explicit empty result with a reason, never a manufactured recommendation.
- Wired into `_run_analysis_v2` as a new `scorePracticeInsights` webhook field, computed right after `score_dict` so it's populated even if later alignment/Basic Pitch steps fail. Never feeds `flags` (stays `[]`) or `performanceErrorAssessment` (stays `"unavailable"`). Partial/incomplete scores get `scope.partial=True` with the excluded page(s) named explicitly.
- No frontend display added this round — no existing UI surface renders any V2 experimental field yet, so there was nothing to extend without a new build (optional per the directive).
- 11 new tests (`test_score_practice_analysis.py`, cases A-G + determinism/shape/cap). Verified end-to-end on the real production fixture (MusicNet 2220, real page-omr + alignment): 5 ranked targets, `flags=[]`, `performanceErrorAssessment` unchanged. Pytest 313 -> 324 passed (dedicated test venv with real `omr`/`partitura`), same 5 pre-existing failures + 1 collection error.
- Commit `5e10eee`.

## 2026-11-10 (2) — page-omr: preserve all parts/voices/chords/ties, not just parts[0]

- Root-caused across all 4 possible boundaries (OMR model output, music21's humdrum parser, Mediant's own extraction, the alignment-facing note array) before writing any fix. Ran the real page-omr model on real rendered multi-part and multi-voice fixtures: the model itself correctly emits multi-part (parallel `**kern` spines) and multi-voice (Humdrum spine-split) kern, and music21's parser correctly builds multi-Part/Voice structures from it. The loss was entirely in `kern_to_measures`: `parts[0]`-only, and `measure.notesAndRests` never recursing into `Voice` sub-streams (confirmed: returns `[]` whenever voices are present).
- `kern_to_measures` now steps every part in lockstep by measure position and reads every `Voice` separately when present. Each note gains `part`, `voice` (positional index, not `Voice.id` — a raw memory address on real spine-split kern), and `tied`. Single-voice/single-part case unchanged (part=0, voice=None, tied=None).
- `worker.py`'s alignment note_array intentionally still uses part 0 only (Parangonar unvalidated for polyphonic input; `performanceErrorAssessment` already always "unavailable") — added a debug note instead of silently dropping the fact that more parts exist.
- 6 new tests (Task 3 cases A-F) using real page-omr output as fixtures. Pytest 305 -> 313 passed, same 5 pre-existing failures.
- Commit `a325dcb`.

## 2026-11-10 (1) — V2: process every uploaded score page, not just page 1

- `_run_analysis_v2` only ever downloaded/read `score_url` (page 1), hardcoding `pages_processed=1` even though `page_omr_adapter.score_pages_with_page_omr` already supported multi-page concatenation (the V1/page_omr path already used it correctly — the gap was entirely in the V2 caller). Now downloads every `score_urls` entry, derives `pages_processed` from real coverage (`_pages_covered`), and builds the Parangonar-facing `note_array` by combining every page's already-computed kern output into one continuous `music21` Part (verified empirically) instead of re-running deskew+inference a second time on page 1 alone.
- `page_omr_adapter.score_pages_with_page_omr` now also returns `page_kern` (per-page raw kern), `failed_pages` (structured), and `duplicate_page_warning` (byte-identical pages — diagnostic, not a failure).
- Verified live on the real 3-page MusicNet 2289 fixture via `.local()`: `pages_total=3, pages_processed=3`, 162 measures continuously numbered across pages (71/72/19), real Parangonar alignment on the combined score (`accepted`, `aligned_rate=0.96`), `performanceErrorAssessment` stays `"unavailable"`, `flags=[]`. A deliberately-corrupted middle page correctly reports `pages_processed=2/3`, `status="incomplete"`, still returns the two good pages.
- 2 new tests in `test_page_omr_adapter.py`, 2 new real-model tests in `test_analysis_v2.py`. Pytest 303 -> 305 passed, same 5 pre-existing failures + 1 collection error. No `src/` change, no deploy.
- Commit `dd15da0`.

## 2026-11-08 (2) — worker.py: MEDIANT_ANALYSIS_V2_ENABLED feature flag (staging-only, default off)

- First change to `modal_worker/worker.py` in this week's audio-pipeline work (`+242/-0`). Off: byte-for-byte the existing `run_full_analysis`. On: new `_run_analysis_v2` runs page-omr -> Basic Pitch -> Parangonar (reusing `local_e2e_integration_harness.py`'s `max_bp_for_piece`/`bp_onset_support` directly) and always reports `performanceErrorAssessment.status = "unavailable"` — never calls `compare_and_coach_claude`, so `flags` is always `[]`.
- Real gap found: `score_conditioned_error_classifier.BP_PY` is a local-machine-only path; the staging image has neither `partitura` nor `parangonar`. `_run_analysis_v2` degrades to `"unavailable"` at every such boundary rather than crashing.
- New `modal_worker/test_analysis_v2.py` (4 tests, each in a fresh subprocess), exercising the real decorated `run_full_analysis.local(...)` handler against real MusicNet fixtures with httpx faked.
- Pytest 299 -> 303 passed; same 5 failed + 1 error as before. `src/` untouched. No `modal deploy` run — the live staging canary (Task 4) was stopped before any spend; see `agent_workspace/LIMITED_STAGING_CANARY_2026-11-08.md`.

## 2026-11-08 (1) — Local E2E harness: completeness check, alignment/meter statuses, coaching boundary

- `modal_worker/local_e2e_integration_harness.py`: `assess_score_completeness` (omitted voices vs doublings; coverage only with a label CSV), explicit `alignment_status` / `meter_dependent_claims_available` fields, per-entry timing claim marked unavailable, and a Task 3 call of the real `worker.compare_and_coach_claude` with only the Anthropic client stubbed (ran, 0 flags).
- New `modal_worker/test_score_completeness.py` (3 tests, subprocess-isolated from `test_analysis.py`'s music21 stub).
- Pytest 296 -> 299 passed; the same 5 failed + 1 error as before. No `worker.py`, `page_omr_adapter.py`, or `src/` change.
- Details: `agent_workspace/FINAL_STAGING_READINESS_2026-11-08.md`.

## 2026-11-01 (1) — Parangonar alignment experiment: strongest result in this entire investigation, two real caveats, held-out integrity exhausted

Task 1 of "MEDIANT — Score-Conditioned Audio Verification Feasibility."
Tested Parangonar (`AudioToScoreMatcher`, Apache-2.0, CPJKU/Silvan
Peter -- version 3.4.1 and license verified directly against the
installed package, isolated-venv-only, zero production dependency
change). Full-pitch-resolution (88-bin IIR log-frequency spectrogram,
not chroma-folded) elastic-DP alignment -- a materially different
internal representation from the prior sprint's chroma/CQT experiment.

**10 of 13 real pieces land at 92.7-99.2% correct** -- the largest,
most consistent alignment improvement found across this whole
investigation, including 2244 (96.4%), the exact piece where the
chroma/CQT experiment regressed severely (47.1%) -- fixed here,
independently of that defect.

**Two real problems, not smoothed over:** 2220 (2.0%) and 2296 (54.6%)
beat the current pipeline but not chroma-DTW. **2241 (1.6%) is a brand
new catastrophic failure**, not seen in either prior candidate --
314/498 notes classified "wrong" rather than "unmatched," suggesting a
global desync (plausible, unconfirmed: a repeat MusicNet's performance
omits/adds that the elastic DP's bounded stretch can't recover from).
2241 reached 90-100% under the prior sprint's perfect-ground-truth
diagnostic -- this is genuinely new, not a known problem recurring.

**Real constraint found, reported honestly rather than worked around:**
every one of MusicNet's 24 monophonic solo Violin/Cello/Flute pieces
has now been touched by this project (18 held-out + 4 excluded + 2
designated dev/tuning pieces) -- no fresh piece remains for a new
frozen validation subset. Only 156 unused Solo Piano pieces exist --
different, polyphonic, out of scope here without separate
authorization. A real fresh set needs downloading more MusicNet audio
(free, same dataset) -- not done this round.

Committed: `modal_worker/parangonar_alignment_experiment.py`. No
production code touched. Regression clean: `test_analysis.py` 727/727.
$0 spend, CPU-only. Full detail: `agent_workspace/AUDIO_PIPELINE_AUDIT.md`.

## 2026-10-31 (20) — Audio Recovery sprint closes: NO-GO on chroma/CQT alignment, classified (D) combination problem; three reusable artifacts shipped

The authoritative final result — supersedes entry (19) below, which was
a preliminary self-check by the same agent that built the experiment
and did not use the properly-validated DP evaluator or test actual
wrong-note detection. This entry is from the separately-dispatched,
dedicated Task 3/4 validation (`modal_worker/p0_frozen_validation.py`,
commit `554e66c`).

**The frozen 6-piece set (2204/Flute, 2218/Cello, 2222/Cello,
2297/Cello, 2244/Violin, 2289/Violin) did NOT confirm a generalizable
advantage.** 2204/2297/2222 replicate real gains. **2244 collapses
89.6%→47.1% (-42.3pt), 2289 drops 92.5%→86.5%** — a severe,
previously-untested-profile regression: the dev set's two regression
checks (2293, 2295) had coincidentally both been Cello, so no Violin
piece with 2244's tempo/density profile was tested before this run.
Likely mechanism: the chroma template's single nominal piece-average
tempo desyncs against real local tempo variation.

**The metric that actually matters: wrong-pitch detection via the
verified-injection benchmark.** Only 1 of 6 frozen pieces produced a
valid injection in 8 attempts (reproducing the dev-set's benchmark-
reliability finding on fresh data). On that one testable case, **both
the current pipeline and a minimal CREPE+chroma-DTW hybrid missed the
injected mistake — zero recall improvement**, despite much better raw
alignment localization on other pieces. This is exactly the
alignment-vs-detection conflation the parent directive warned against.

**Decision: NO-GO. No production code touched anywhere in this
investigation.** Classification: **(D) — a combination requiring
larger architectural changes.** CREPE's event over-generation (real,
confirmed on 9/12 dev pieces), the alignment algorithm's two distinct
piece-dependent failure modes (discrete-DTW fails on some pieces,
chroma-DTW fails on others — no single formulation is uniformly
correct), and the comparator/gate stage (still blocks detection even
where alignment works) are all independently implicated. No
single-component fix addresses all three.

**Three reusable artifacts survive the NO-GO**, all committed: the
validated DP note-sequence evaluator (`note_sequence_evaluator.py`,
`5e02fe3`), the chroma/CQT alignment experiment (`chroma_alignment_experiment.py`,
`35bfc01`), and the frozen-validation harness (`p0_frozen_validation.py`,
`554e66c`). $0 spend, CPU-only throughout. Full detail:
`agent_workspace/AUDIO_PIPELINE_AUDIT.md`.

## 2026-10-31 (18) — Task 2, chroma/CQT alignment experiment: large, consistent, real gains on exactly the pieces where discrete-event DTW is defective

New file `modal_worker/chroma_alignment_experiment.py` (standalone
experiment, not wired into production): a continuous chroma/CQT DTW
(`librosa.sequence.dtw` over `chroma_cqt`), replacing the alignment
stage's discrete-pitch-event input with continuous audio features,
score template rendered with transposition applied via the existing
`transpose_for_instrument`.

**Measured on real MusicNet audio, same 5 pieces as the prior sprint's
diagnostic:**

```
piece  instrument  current(real CREPE)  chroma-DTW
2220   Cello        0.4%                 66.8%
2242   Violin       49.8%                78.3%
2296   Cello        2.0%                 80.1%
2293   Cello        82.5%                88.7%
2295   Cello        83.2%                85.3%
```

2220/2242/2296 are exactly the pieces the prior fork found the current
DTW defective on even with PERFECT ground-truth events (7.4%/6.8%/9.0%).
Those same pieces align 60-80 points better under a continuous-feature
formulation -- real evidence the defect is in the discrete-event DTW
formulation itself. No piece tested regressed; unmatched rate dropped
to ~0% from the current approach's 2.3%-41.5%.

DTW itself runs in 0.08-0.3s/piece, CPU-only, no new model (standard
librosa DSP functions already installed).

**Does not demonstrate mistake-detection accuracy** -- only the
alignment stage was tested; adapting the wrong-note comparator to this
output is separate, unbuilt work. No production code touched.

## 2026-10-31 (19) — Task 3/4, frozen-set validation: real gains, but NOT a clean win -- one real regression identified and explained

Ran the chroma-DTW experiment once against the frozen 6-piece set
(2204, 2218, 2222, 2244, 2289, 2297), untouched until this run:

```
piece  current   chroma-DTW   delta
2204   31.7%     81.1%        +49.4
2297   57.7%     87.3%        +29.6
2222   30.2%     36.1%        +5.9
2218   92.3%     93.3%        +1.0
2244   89.7%     47.1%        -42.6  <- real regression
2289   92.4%     85.4%        -7.0   <- real regression
```

**Root cause of the regression identified, not just observed:** 2244
and 2222 are the two fastest pieces tested (lowest sec_per_beat); this
prototype's FIXED 0.10s frame resolution is too coarse to resolve
individual notes in genuinely fast passages. 2222 still nets positive
because its current-pipeline baseline was already broken (30.2%,
little to lose); 2244's baseline was excellent (89.7%, likely from the
project's existing within-segment pitch-jump detection) and the coarse
template can't match that bar.

**Decision: NOT a GO for blanket integration as-is** -- the regression
is real and large enough to violate "benefit must outweigh regression."
**Not a dead end either**: confirms the remaining production problem is
(B) score alignment, and the fix path forward is narrow and specific
(tempo-adaptive frame resolution, one re-validation round) rather than
a restart or a new broad investigation.

## 2026-10-31 (17) — P0 sprint Phase C/D/E: STOP, no fix exists within constraints -- confirms an already-abandoned problem, correctly, before writing any code

Diagnosed the exact CREPE-vs-ground-truth divergence on all 9
CREPE-bound dev pieces via an order-respecting sequence diff (self-
corrected mid-task: a looser nearest-time matcher gave an implausible
44.9% wrong-pitch rate from cross-matching in dense passages). CREPE
substantially over-generates candidate events vs. real notes on every
piece (e.g. 2241: 912 events vs. 608 real notes).

**Decision: STOP, nothing implemented.** The over/under-detection
pattern is the exact shape of the rapid/dense-passage problem already
tried four separate ways and reverted from the real corpus every time
-- this confirms the existing, already-abandoned problem rather than
revealing a new one. Separately, the wrong-pitch rate itself proved
methodology-sensitive (two matching approaches gave 3268 vs. 2447 on
the same data) -- not a confirmed root cause worth building a fix on.

No branch, no commit. The frozen 6-piece validation set was never
opened -- correctly, since no correction existed to validate.

**This closes out the full two-sprint search (P0 Audio Detector
Reliability Sprint + Accelerated Audio Accuracy Recovery Sprint) for a
quick, safe, single correction to wrong-note detection with a clear
negative result: none exists within these constraints.** A real fix
needs either a genuinely new idea for the CREPE dense-passage problem
(already given up on once) or a methodology-robust sequence-alignment
matcher just to get a trustworthy number to work from (new backlog
item). Full detail: `agent_workspace/AUDIO_PIPELINE_AUDIT.md`.

## 2026-10-31 (16) — P0 sprint Phase A+B: benchmark repaired, dominant failure isolated with hard evidence -- CREPE extraction, not DTW, on 75% of pieces

Commit `73d9484`. Repaired `inject_audio_mistakes.py` with a real
verification gate (`verify_injection`/`inject_mistake_verified`) --
only counts a wrong_pitch injection as valid if it survives as clean,
confident, stable, musically-unambiguous audio, checked against the
real post-DTW aligned-event pool the comparator actually sees.

**9 of 12 development pieces produced no valid injection in 8 attempts
each** -- the injection methodology is considerably less reliable than
previously assumed. Of the 3 that validated: recall 1/3 = 33.3%, the
first non-zero properly-gated number this sprint (tiny sample).

**The decisive diagnostic experiment**, real CREPE events vs MusicNet's
own ground-truth note events through unmodified `dtw_align_to_score`,
same score/algorithm otherwise: **Condition A 60.8%, Condition B 76.2%,
+15.4pt gap, sharply bimodal.** 9/12 pieces reach 90-100% with perfect
input (CREPE pitch/onset extraction is the dominant failure there);
3/12 (2220, 2242, 2296) stay in single digits even with perfect input --
this confirms, with hard numbers for the first time, the project's
already-known, already-"stop tuning" DTW over-counting limitation on
exactly those same pieces. Not a new problem.

**Engineering target decided for Phase C: CREPE pitch/onset extraction
and event-consolidation quality** -- dominant on 9/12 (75%) of pieces.
A frozen, untouched 6-piece validation set was committed
(`modal_worker/p0_sprint_frozen_eval_manifest.json`) before any of this
repair work, reserved for final validation only.

Full regression clean: `test_analysis.py` 727/727,
`test_page_omr_adapter.py` 16/16, new `test_inject_audio_mistakes.py`
6/6. $0 spend, CPU-only. No detector/alignment code touched.

## 2026-10-31 (15) — Task 3 of the P0 sprint: squeak-filter fix is NO-SHIP, decided correctly before writing or validating it

Before proposing anything, built a full gate-by-gate trace of all 15
real observable misses from Task 1, then a ceiling check: even with
the squeak filter's confirmed-real confidence-alone over-triggering
(worker.py:792, fires on 8/15 candidates, including the exact piece-2220
case: confidence=70, perfectly stable spread=0) completely removed,
**0 of 15 misses would flip to correct** -- every one has an
independent, redundant blocker:

- 6/15: the comparator's OWN quality gates correctly reject genuinely
  unstable/noisy/too-brief audio -- librosa.effects.pitch_shift splice
  artifacts, a synthetic-injection-methodology limitation.
- 5/15: DTW alignment puts the event in the wrong measure entirely --
  the same pre-existing, already-"stop tuning" limitation driving
  Task 2's false positives.
- 4/15: the random substitute pitch happens to already be legitimately
  expected elsewhere in that measure -- a real gap in
  inject_audio_mistakes.py's own methodology, not a comparator defect.

No fix written, no 4-way validation run (would have validated a
provable zero benefit), no commit. The squeak filter's confidence-alone
branch remains a real, latent issue worth fixing on its own merits
someday, but it is demonstrably not the bottleneck here. Real recall
improvement requires fixing the injection benchmark's own methodology
or improving DTW alignment accuracy -- both materially larger than "one
minimal correction." Full detail: `agent_workspace/AUDIO_PIPELINE_AUDIT.md`.

## 2026-10-31 (14) — Task 1 of the P0 sprint, full 18-piece scale: recall is genuinely ~0% on clean, observable mistakes -- overturns the earlier 4-piece sample's conclusion

The earlier root-cause pass (4 sample pieces) suggested roughly half the
"0% recall" misses were synthetic-injection-methodology artifacts
rather than real detector failures. The full 18-piece measurement shows
the opposite: **only 3/18 (17%) injections were non-observable; 15/18
(83%) produced clean, correctly-pitched, observable CREPE events that
the real production detector still never flagged.** Recall conditional
on observable injections: 0/15 = 0%, uniform across every instrument
(Violin, Cello, Flute). `deleted_note`/`duplicated_note` measured for
completeness -- 0/18 on both, expected by design since this detector
was never built to catch either.

**This makes the squeak-filter mechanism found on the small sample far
more consequential than it looked** -- plausibly dominant across most
of these 15 real misses, not an edge case. No detector code touched
this entry; Task 3 (squeak-filter correction attempt, full validation)
is next. Full detail: `agent_workspace/AUDIO_PIPELINE_AUDIT.md`.

## 2026-10-31 (13) — Task 2 of the P0 Audio Detector Reliability Sprint: the 50% false-positive rate is resolved, and it's not a comparator bug

Re-ran `find_wrong_note_candidates` against all 18 held-out MusicNet
pieces' real, unmodified audio (no detector changes). Confirmed 9/18
pieces produce false wrong-note flags, 36 total, and classified every
one against MusicNet's own ground truth: **15/36 (41.7%) are DTW
alignment/measure-mismatch** (CREPE's pitch is exactly right; alignment
put the event in the wrong measure), **14/36 (38.9%) are genuine CREPE
pitch misreads**, 7/36 (19.4%) too ambiguous to attribute, and **0/36
trace to the comparator's own logic** (squeak filter, semitone-distance
gates, transposition guard).

**Conclusion: the wrong-note comparator itself isn't buggy for false
positives — it's faithfully amplifying pre-existing upstream DTW-
alignment and CREPE pitch-tracking error into confident, student-facing
false accusations.** The real fix is improving alignment/pitch-tracking
accuracy (both already-known, already-"stop tuning" limitation
classes), not a comparator patch. No code changed, no detector
modified — pure diagnosis. Full detail: `agent_workspace/AUDIO_PIPELINE_AUDIT.md`.

## 2026-10-31 (12) — Root-caused the 0% recall / 50% FP finding: one real detector design issue, two measurement artifacts, FP cause still open

Applied the systematic-debugging skill's Iron Law (root cause before
any fix) to entry (11) below. Instrumented 4 real pieces directly
(2293, 2217, 2242, 2220) instead of guessing.

**Confirmed real, not injection-specific:** `looks_like_squeak`
(worker.py:792) kills an exact-pitch-match injected wrong note with
confidence 70 and **zero pitch instability (cents_spread=0)** purely
because confidence sits at its own threshold -- one OR-branch with no
instability requirement. This would affect a real wrong note played
under the same conditions too. **Not fixed** -- `looks_like_squeak` has
its own validated squeak/crack-protection history; a change validated
on 4 pieces risks regressing it. Needs full-corpus validation first.

**Confirmed measurement artifacts (not detector bugs):**
`librosa.effects.pitch_shift`'s own phase-vocoder artifacts depress
CREPE confidence below the detector's bar on one piece; a very short
injected note produced no distinct CREPE event at all on another. Both
mean the "0% recall" figure understates real-world recall, which
remains genuinely unmeasured.

**Still open:** the 50% false-positive rate on unmodified correct audio
is confirmed real (present regardless of injection) but not traced to a
specific root cause this round.

No fix implemented, no commit -- per the Iron Law, none of the three
recall mechanisms had a fix safely validatable within this turn's
scope. Full detail: `agent_workspace/AUDIO_PIPELINE_AUDIT.md`.

## 2026-10-31 (11) — CRITICAL: real wrong-note detector measured at 0% true recall, 50% false-positive rate; prior "96.3% detection" number was a degenerate metric

Phase 2 of "MEDIANT — Continue Pipeline Validation and Prepare Coaching
Evaluation." Re-ran the existing free, CPU-only MusicNet mistake-
injection harness on the same 18 held-out pieces used by every prior
round, but this time called the REAL production detector
(`find_wrong_note_candidates`) instead of only checking DTW alignment
continuity.

**The prior "96.3% detection / 57.7% localization / 100% control FP"
number (Track B) was re-confirmed to be measuring whether DTW aligns
*something* within 0.3s of a reference timestamp — true by construction
on almost every piece, mistake or not. It was never a mistake-detection
measurement.**

**Real number, measured for the first time, using the actual production
function:** wrong-pitch recall 0/18 = 0.0%; false-positive rate on
unmodified correct audio 9/18 = 50.0%. No missing/extra-note detector
exists in production at all. A "squeak-shaped event routing" hypothesis
for the root cause is plausible but explicitly unverified.

Full detail: `agent_workspace/AUDIO_PIPELINE_AUDIT.md`'s new top
section. $0 spend, CPU-only, zero code changes (pure measurement).

## 2026-10-31 (10) — Full pipeline compatibility audit: real run_beat_tracking crash found and fixed (not page-omr-specific); page-omr/Claude-vision parity confirmed byte-identical on real matched case

Owner's "MEDIANT — Full Pipeline Compatibility and Accuracy Validation"
directive, Phase 1. First time `run_full_analysis` was actually executed
end-to-end for real (via Modal's `.local()`, with only the Anthropic/
Gemini network boundary stubbed — zero paid spend), against real
MusicNet audio and real clean-tier page-omr page renders, rather than
inspected via unit tests or run through the isolated `staging_score_page_omr`
test hook that bypasses the real audio/coaching pipeline entirely.

**Real bug found and fixed, commit `b09e1d1`:** `run_beat_tracking`
crashed on every real recording regardless of score-reading engine —
`librosa.beat.beat_track` 0.10.2 returns `tempo` as a shape-(1,) ndarray,
and `float(tempo)` raises `TypeError` on numpy>=1.25. numpy is unpinned
in the Modal image build, so this was one dependency-resolution away
from reproducing in production on the next ordinary `modal deploy`,
independent of page-omr or anything else this session touched. Fixed
via `float(np.ravel(tempo)[0])`; added the first-ever unit test for this
function, red-green verified. Regression: 724/724 -> 727/727
`test_analysis.py`, 16/16 `test_page_omr_adapter.py` unchanged.

**Everything else on the real matched test case (MusicNet piece 2293,
Bach Cello Suite 4) came back byte-identical between the Claude-vision
and page-omr paths:** pitch/octave mapping, rhythm/tempo/time-signature,
measure numbering, multi-page ordering, score caching/invalidation
across engines, `dtw_align_to_score`, `find_wrong_note_candidates`
error localization, and webhook/feedback-formatting structure. Two
open items flagged for an owner decision, not fixed (judgment calls,
not mechanical bugs -- see Backlog in `agent_workspace/AGENT_TASKS.md`):
page-omr notes carry no `articulation`/`dynamic` keys at all (silent
feature gap for any page-omr-sourced score), and `assess_quality` can
report `trust: "high"` on a fully-synthesized-skeleton total-failure
fallback (not page-omr-specific). Instrument transposition was not
empirically tested -- MusicNet's solo corpus has no transposing
instrument -- confirmed engine-independent by code inspection only.

No production deploy. No paid API spend.

## 2026-10-31 (9) — Production build-isolation fix; audio-pipeline category audit (no new DTW/pitch fix, one real finding banked)

Owner's "Finish Visual Integration and Improve Audio Accuracy" directive.
Four priorities, mostly audit against already-done work, not a rebuild.

**Priority 1 (visual production readiness):** found and fixed a real
gap — `git` and the entire page-omr build block (pip install,
torchvision force-reinstall, transformers pin, 737MB checkpoint bake)
were running unconditionally in the Modal image build, even though the
runtime `MEDIANT_SCORE_ENGINE` flag was already gated. The next ordinary
production `modal deploy` would have silently inherited all of it for a
path production never enables. Moved the whole block behind the existing
staging-only conditional. Build-script change only -- confirmed via diff
scope and the full regression suite (719/719 + 16/16 + every other
`modal_worker/test_*.py` file) staying green. No production deploy made.
See `agent_workspace/PAGE_OMR_PRODUCTION_READINESS.md`.

**Priority 3 (rhythm/DTW):** categorized current real alignment-miss
data against the directive's 5 requested failure categories (false
onsets, missed/rapid notes, legato transitions, tempo variation,
mapping drift). All 5 already map onto specific mechanisms from the
existing 13-attempt tuning history (2 shipped, 11 reverted, explicit
2026-10-15 stop-tuning decision on record). **No new DTW change ships**
-- nothing found constitutes new evidence for a 14th attempt.

**Priority 4 (coaching):** confirmed, not re-investigated -- nothing
this round touches the coaching path. Did not restore Gemini-only
detection or LadderSym (both remain rejected).

**Priority 2 (pitch/octave errors) -- real new finding, no fix shipped.**
Re-ran the full real 2,224-clip TinySOL corpus with a per-clip
breakdown: `octave_error` is now the single largest non-correct pitch
category post-breath-noise-fix (45/2224, 2.0%). Two fully-explained
clusters: Double Bass/Tuba near their register floor (missing-
fundamental, always detected an octave high -- 36% of Double Bass's
lowest-octave clips) and Violin/Viola/Flute at CREPE's own documented
~1975-2093Hz ceiling (always detected an octave low -- an already-
disclosed, deliberate gap, not a new bug). Checked directly whether a
"prefer the lower octave" heuristic could work: it can't be
distinguished from an already-correct detection using the decoded pitch
alone (a genuinely correct 110Hz Double Bass reading looks identical to
a wrongly-doubled 55Hz->110Hz error). No fix implemented -- recorded as
a precisely-diagnosed Backlog item instead of shipping an unvalidatable
heuristic.

719/719 + 16/16 + full `modal_worker/test_*.py` suite green throughout.

## 2026-10-31 (8) — page-omr staging deployment LIVE; 3 real env bugs found+fixed; real-photo validation still blocked

Owner's "Staging Deployment Approved + Complete Task 3" directive.
Deployed mediant-worker-staging into a separate `staging` Modal
Environment (production untouched, verified). Took 7 deploy attempts
to reach a working state, fixing three real issues found live:

1. `git` missing from the debian_slim build image (needed for `pip
   install git+...`).
2. Modal refuses a build step after `.add_local_python_source(...)`
   unless `copy=True` -- moved the conditional `.env()` call earlier.
3. Two dependency-resolution breaks invisible at build time, found only
   by running real inference: pinning transformers BEFORE page-omr
   didn't stick (page-omr's own install silently re-resolved it to
   5.22.1, reproducing the original Dinov2Model collapse bug) -- fixed
   by installing page-omr first and pinning transformers last, mirroring
   the pattern already proven across 5 rounds in the isolated venv.
   Separately, page-omr pulled in a non-"+cpu" torchvision mismatched
   with the image's "+cpu" torch ("operator torchvision::nms does not
   exist") -- a plain re-pin wasn't enough (pip considered the mismatched
   build "already satisfied"); needed --force-reinstall --no-deps from
   PyTorch's own CPU index.

3 real calls against the live deployment reproduced the already-
validated 100% pitch / 48/48 exact-measure result exactly -- confirms
functional correctness, not just a successful build. Real Modal numbers
(23-41s/page, 2.3GB RSS) came in higher than the earlier local-CPU
estimate; recomputed cost is still ~$0.001/page. Actual spend so far:
$0.0385 of the approved $5 cap, read directly from `modal billing
report`. Confirmed Modal does have an enforceable per-Environment
spending limit, but it's dashboard-only -- flagged for the owner to set
since I can't set it myself via CLI/API.

Task 3 (real smartphone photos across 6 instruments): zero authentic
photos with verified ground truth exist anywhere in this project,
re-confirmed rather than newly found. This needs a human to physically
photograph sheet music, which I cannot do. Proposed smallest safe
method: photograph existing corpus pages for Cello/Violin/Flute/Piano
(already have verified ground truth); Clarinet/Guitar need ground
truth sourced separately first. No accuracy claim made from unscored
examples. See `agent_workspace/PAGE_OMR_STAGING_DEPLOYED.md`.

## 2026-10-31 (7) — page-omr private staging deployment: plan prepared, not executed

Owner's "Close Flat OMR and Advance page-omr" directive, Task 2.
Confirmed read-only (no deploy run) that only one Modal environment
("main") and one deployed app ("mediant-worker") currently exist.
Proposed isolating staging as a separate Modal Environment rather than
a flag-flip on the production app -- own endpoint URL, own
environment-scoped secrets (MEDIANT_SCORE_ENGINE=page_omr set only
there), checkpoint baked into the image, explicit
cpu=2.0/memory=4096/max_containers=2/min_containers=0, tested only via
direct calls with local corpus images so Supabase/production stay
structurally unreachable. Requested a $5 hard spending cap against a
~$0.02-0.05 realistic estimate. See
`agent_workspace/PAGE_OMR_STAGING_DEPLOYMENT_PLAN.md`. Nothing deployed.

Also closed out Task 1 from the same directive: verified commit
150d801 (and 445e1c6) carry no API keys/credentials, reran both test
suites (719/719 + 16/16), and pushed main to origin.

## 2026-10-31 (6) — Flat OMR API test #2 (mild): structural collapse, recommend STOP spending credits

Owner's "Flat OMR Test #2 Approved" directive. Verified auth/balance
(29 credits, same token as test #1), confirmed via `degrade_visual_
corpus.py`'s own generator code that the mild image shares ground truth
with test #1's clean image, ran exactly one job, confirmed afterward
the balance dropped by exactly 1 credit (29->28).

Flat read measures 1-3 of piece 2220 exactly correctly, then produced
no corresponding content for measures 4-39 (36 consecutive ground-truth
measures) before partially recovering into measures 40-42 and never
reaching the real final 6 measures -- pitch accuracy 7.2%, measure
count 42/48 (mismatch). page-omr+deskew on the identical piece/tier:
100% pitch, 48/48, already-recorded result independently re-confirmed
via the production adapter.

Two data points now (same piece, clean + mild): Flat matched/lost to
page-omr on clean, collapsed structurally on mild -- the realistic
degradation condition. Recommendation: STOP spending Flat credits (not
continue, not retain as fallback). 2 of 30 total credits spent, both
pre-confirmed and post-verified. See
`agent_workspace/FLAT_OMR_TEST2_MILD.md`.

## 2026-10-31 (5) — Flat OMR API: first paid test, 1 credit spent, vs. page-omr

Owner's "Flat OMR API Setup and First Test" directive. Verified auth and
balance (30 credits) via `GET /v2/omr/capabilities` before spending
anything. Ran exactly one Interactive Jobs conversion (piece 2220,
Cello, clean tier, single page, output=musicxml, never touched the Flat
Library) and confirmed afterward the balance dropped by exactly 1
credit (30->29). Scored Flat's MusicXML with the same canonicalization
+ scorer used for every page-omr number this investigation has
produced.

Result on this one piece: Flat 96.4% pitch / 100% rhythm / 91.7%
exact-measure / 71.1s; page-omr 100% / 100% / 100% / 9.5s / $0. Flat's
errors were 4 measures with exactly 2 clean pitch substitutions each,
rhythm otherwise perfect -- not degenerate output. One sample, one
tier -- not a general claim. No further credits spent. See
`agent_workspace/FLAT_OMR_FIRST_TEST.md`.

Note: the Flat API token was shared in plaintext in chat to set this
up and was never printed/logged/committed, but plaintext-in-chat is not
a secure distribution channel -- recommended the owner rotate it.

## 2026-10-31 (4) — page-omr + deskew: staging adapter and feature flag built, NO-GO for rollout

Owner's "Integrate page-omr + Deskew Into Staging" directive. Added
`modal_worker/page_omr_adapter.py` (deskew + page-omr inference + kern
parsing into Mediant's canonical measure shape) and a staging-only
`MEDIANT_SCORE_ENGINE` env-var flag inside `worker.py`'s `_score_pipeline`
-- default (unset) is byte-for-byte the existing Claude+Audiveris path.
Fixed a real score_cache cross-engine cache-collision risk
(`score_cache_matches_engine`) and extended score-DTW eligibility plus the
reference-audio provenance gate to the new engine via one extracted,
tested `is_vision_sourced_score()` helper -- without these, a page-omr
read would have silently regressed to beat-grid alignment or been treated
as unconditionally trusted, with no error either way.

719/719 existing `test_analysis.py` checks still pass (707 + 12 new);
16/16 new checks in `test_page_omr_adapter.py`. Verified the production
adapter reproduces the already-recorded benchmark numbers exactly
(2220/mild: 100% pitch accuracy, byte-identical to `deskew_full_scored.
json`) and spot-checked the one genuinely new code path -- multi-page
concatenation with no privileged ground-truth mapping -- on a real
3-page piece (2186), not shown to underperform the benchmark. Ran the
one real smartphone photo available in this repo (no ground truth) --
succeeded, plausible-looking, unscored.

No `modal deploy` was run. Recommendation: NO-GO for user rollout --
zero scored real-photo accuracy data and no wrong-but-plausible-output
detector remain open blockers. See
`agent_workspace/PAGE_OMR_STAGING_INTEGRATION.md`.

## 2026-10-31 (3) — page-omr deskew preprocessing: INTEGRATE, validated at full scale

Owner's "Full Held-Out Deskew Benchmark Approved" directive. Applied the
frozen deskew implementation (unchanged from the 4-case pilot) to every
held-out page -- all 24 mild-tier pieces (54 pages) and all 25 clean-tier
pieces (55 pages), 109 new CPU inference calls, 21.9 min total, $0 --
scored against the already-collected frozen raw baselines.

Result: mild-tier pitch accuracy 65.3%->91.3% (+26.0pt), exact-measure
50.9%->82.6%, structural measure-count match rate 57.4%->92.6%.
Clean-tier: exactly byte-identical totals before and after across all 25
pieces -- zero regression, not approximate. All 3 tested instruments
improved (Cello +20.9pt, Violin +30.2pt, Flute +34.1pt). A new
sequence-level (measure-boundary-independent) scoring view, reusing the
same Levenshtein alignment already trusted elsewhere, confirmed the gain
is both structural (barline-finding fixed) and a real, smaller
improvement in raw symbol legibility. Zero invalid/runaway outputs
anywhere in 109 pages.

Recommendation: INTEGRATE deskew as a standing preprocessing step ahead
of page-omr for non-guaranteed-clean input -- meets the owner's own bar
(meaningful improvement, zero regression, practical +0.65s/page latency).
This is not a production-deployment recommendation for page-omr itself;
remaining blockers (no real photos tested, no clarinet/guitar coverage,
unresolved failure-detector gap) are named in
`agent_workspace/PAGE_OMR_DESKEW_FULL_VALIDATION.md`. No production
changes, no new model, no paid API calls.

## 2026-10-31 (2) — page-omr root cause found: structural barline misreading; deskew fix shows real gains

Owner's "page-omr: Root-Cause Investigation Approved" directive. Split
mild-tier accuracy by whether page-omr got each page's measure count
right: 86.9% pitch accuracy on structurally-correct pages vs. 65.9%
overall -- the dominant error source is structural/barline misreading,
not symbol (pitch) recognition. Confirmed via a controlled ablation
reusing `degrade_visual_corpus.py`'s own sub-functions: rotation alone,
perspective-warp alone, and lighting-gradient alone each produced the
exact correct measure count on both worst-case pieces tested -- only the
realistic combination of all three breaks structural decoding. This also
answers whether the degradation is realistic: yes, a real phone photo
naturally combines all three at once.

Built and tested one bounded corrective experiment: a blind (not
cheating -- estimated from the image alone) projection-profile deskew.
2 of 4 mild structural-failure cases reached the exact real measure
count after deskewing (0 of 4 before), pitch accuracy gained +13 to +66
points across all 4 cases, zero regression on 2 clean-image checks.
Added latency ~0.7s/page.

Recommended next action: validate this at full scale (the complete
mild-tier held-out set, already-collected assets) before any
integrate/defer decision -- not yet done, this round's sample was 4
cases. See `agent_workspace/PAGE_OMR_ROOT_CAUSE_FINDINGS.md`. No
production changes, no new model, no paid API calls.

## 2026-10-31 — page-omr expanded validation: CONTINUE WITH ONE SPECIFIC FIX

Owner's "page-omr: Expanded Validation Approved" directive. Solved the
pilot's open multi-page gap: built a page-to-measure mapping from verovio's
own real layout of each piece's MusicXML (the exact rendering call that
produced the corpus PNGs), cross-validated two independent ways, zero
failures across all 25 corpus pieces. Expanded to the 20 held-out pieces x
clean+mild tiers (40 cases, 100 page-inferences, 33.6 min CPU, $0) and got
a result that closely matches the 5-piece pilot: clean 95.4% pitch / mild
65.4% pitch (pilot: 96.3%/64.7%) -- not a fluke, multi-page handling doesn't
measurably hurt accuracy.

Tested the one real reusable whole-page preprocessing step in this codebase
(`_binarize_ink` -- there is no actual deskew at the page level; the
existing `dewarp_row` assumes one isolated staff system per crop). No
benefit on mild degradation, actively worse on severe (several cases
collapsed to near-blank output instead of being rescued). Froze the
decision: raw images, no binarization.

Built a ground-truth-free failure detector and caught a real generalization
bug in it before reporting the result as fact: it worked cleanly on the
13-case pilot (100% precision, 60% recall) but produced 21 false positives
on the 40-case held-out expansion, because its absolute output-length
threshold doesn't scale to longer, legitimately-complex pieces. The
repetition-collapse half of the detector held up with zero false positives
across all 53 cases tested, but that specific failure mode never occurred
anywhere in the mild-tier data.

Recommendation: CONTINUE WITH ONE SPECIFIC FIX (normalize the detector's
length signal per predicted measure, not as a raw character count) --
not integrate (mild-degradation accuracy never materially improved and
there's no reliable way yet to flag a bad upload instead of silently
returning a ~65%-accurate read) and not reject (clean-score accuracy is
excellent and now confirmed at real scale). See
`agent_workspace/PAGE_OMR_EXPANDED_FINDINGS.md`. No production changes, no
paid APIs, no GPU spend.

## 2026-10-30 (4) — page-omr five-piece benchmark: EXPAND TESTING (real bug caught before trusting results)

Owner's "page-omr Benchmark Approved" directive: downloaded and
sha256-verified the official `tobiashornbogen/page-omr-a1-kern` checkpoint
(737MB MIT), ran CPU-only inference in an isolated venv against 5 single-page
pieces from the existing visual validation corpus x 3 image-quality tiers
(clean/mild/severe). Found and fixed a real environment bug first
(page-omr's `transformers>=4.30.0` floor resolves to 5.22.1 by default, which
breaks the DINOv2 encoder badly enough to collapse the decoder into one
repeated token regardless of input or checkpoint — pinned `transformers==
4.46.3`, same fix that resolved SMT's version-skew bug earlier this project).

Then caught a real scoring bug in my own adapter before trusting any
number: the first pass scored 0-12.5% pitch accuracy everywhere, which
turned out to be a measure-numbering bug (music21's humdrum reader zeroes
out every measure number after the first) that discarded 7/8 of a
piece's content before scoring — direct inspection showed the raw model
output was actually note-for-note identical to ground truth. Fixed and
re-scored from the already-saved raw outputs (no re-inference needed).

**Real result**: clean-tier pitch accuracy 96.3% across the 5 pieces,
beating the one comparable existing-baseline data point by a wide margin
(piece 2243: 92.0%/96.6% pitch/rhythm vs. the production Claude+Audiveris
pipeline's own 30.7%/21.6% on the same image). Mild degradation drops to
64.7%, inconsistently by piece. Severe degradation collapses to 7.5% with a
reproducible runaway-hallucination pattern (4-14x too many predicted
measures). Recommendation: EXPAND TESTING to the full 24-piece corpus, not
integrate yet (too narrow a sample, severe-tier failure unresolved) and not
reject (clean-tier result is genuinely strong). See
`agent_workspace/PAGE_OMR_BENCHMARK_FINDINGS.md` for full detail. No
production changes, no paid APIs, no GPU spend — CPU-only, local checkpoint.

## 2026-10-30 (3) — LadderSym Gate 3 pilot run: REJECT recommendation; teacher-facing features discontinued

Owner's "Gate 3 Approved & Teacher Features Discontinued" directive: run
the previously-scoped 12-case real mistake-detection pilot (1 held-out
MusicNet piece per instrument x 4 conditions), CPU-only, $0 spend, and
stop building teacher-facing features.

Built the full real pipeline: prepared 12 real inputs (score_audio via
Gate 1B's generator, mistake_audio via the existing
`inject_audio_mistakes.py`, symbolic MIDI prompts), ran the actual
`cocochorales/prompted` checkpoint's `InferenceHandler.inference()` under
the Gate 2 `transformers==4.24.0` environment, and scored the decoded
output against the known injected ground truth. Found and fixed two more
environment issues along the way (`protobuf` reading `note_seq`'s stale
generated code; `numpy>=1.24` removing `np.int`/etc. that LadderSym's own
pinned `pretty_midi==0.2.9` still uses) — both env-var/alias shims, not
dependency reconstruction, and one real bug in the test harness itself
(a missing `use_prompt=True` on the T5Config).

**Result: 0% missing-note precision/recall, 1.5%/16.7% extra-note
precision/recall, 28 unsupported (false-positive) predictions across just
3 UNMODIFIED control cases, 1 of 9 non-control cases correctly detected.**
The failure pattern is inconsistent in both directions across the 3
instruments, not uniformly over- or under-sensitive. **Recommendation:
reject** the released checkpoint as-is — this is a hard zero-shot
cross-dataset transfer (CocoChorales-E training data vs. real MusicNet
solo recordings + a differently-synthesized score reference), and closing
that gap would need real fine-tuning, out of scope here. Full writeup:
`agent_workspace/LADDERSYM_GATE3_FINDINGS.md`.

Per the same directive, teacher-facing feature work (TeacherDashboard,
annotation workflows) is discontinued going forward — existing
infrastructure is left in place, untouched.

No production code, dependencies, or deploys touched. No paid API calls.

## 2026-10-30 (2) — LadderSym Gate 2 blocker RESOLVED (one-line version bump); launch-readiness SQL queries delivered

Owner's "Gate 2 Recovery and Launch-Readiness Directive": one bounded (~2hr
timeboxed, actual ~10min) attempt to unblock Gate 2's dependency failure,
plus read-only launch-readiness SQL for the owner to run themselves.

**Track A, resolved**: the `tokenizers`/`transformers==4.18.0` build
failure from earlier today is fixed by bumping ONLY `transformers` to
`4.24.0` — every other pin (`torch==2.3.0`, `numpy==1.26.4`,
`huggingface_hub==0.23.0`, etc.) resolves unchanged, with zero source
builds. Verified this doesn't silently break anything: inspected the exact
`transformers`/T5 symbols LadderSym's vendored `laddersym_t5.py` imports,
constructed the real model architecture (hyperparameters read from its own
`config/model/laddersym_prompt_MT3Net.yaml`) and ran a forward pass with
dummy tensors through the decoder's `T5Stack.forward()` -> `T5Block(...)`
call chain — the exact call convention Gate 2 flagged as cross-version
risk. Passed. Then downloaded (first attempt used the wrong HF repo_id;
checkpoints live in `ben2002chou/laddersym-checkpoints`, not the dataset
repo) the single already-approved `cocochorales/prompted` checkpoint
(2.07GB) and compared its 740-key state dict directly against the
constructed model: **exact match, 0 missing, 0 unexpected keys**,
`load_state_dict(strict=True)` succeeded, one CPU forward pass with the
real loaded weights ran in 23ms. Full writeup:
`agent_workspace/LADDERSYM_GATE2_RESOLVED.md`. Gate 3's real 12-case
inference pilot was explicitly out of scope for this directive and was not
run — this is an environment/checkpoint compatibility result only, not a
detection-accuracy claim.

**Track B, delivered**: `agent_workspace/LAUNCH_READINESS_QUERIES.sql` —
7 read-only queries for the Supabase SQL Editor (no service-role key used
or requested), authored from the actual migration files
(`takes`/`songs`/`flag_annotations`/`teacher_students` schemas), covering
instrument distribution, sheet-music linkage, analysis completion/failure,
duration/quality, and the real unannotated-and-flagged candidate pool for
teacher annotation. The previously-reported 199-take figure is explicitly
labeled unverified this session (no DB access) — Query 1 re-checks it.

**Track C**: teacher-annotation sampling plan and payments/storage
decision flags delivered in chat per the directive's "concise plan"
framing, not as a separate file.

No production code, dependencies, or deploys touched. No paid API calls.

## 2026-10-30 — LadderSym Gate 2: blocked on dependency reconstruction; parallel DB-inspection track also blocked

Owner approved Gate 2 (checkpoint setup) and a bounded Gate 3 pilot (12
inference cases) plus an independent launch-readiness DB inspection.
Both tracks hit real blockers before any model loaded or data was read.

**Gate 2**: cloned the real LadderSym repo, built an isolated Python 3.11
venv (doesn't touch the existing system Python or any production
dependency), and ran `pip install -r requirements.txt`. It fails building
`tokenizers`, pinned via `transformers==4.18.0`. Root-caused directly
against PyPI's actual file listing: no Apple Silicon (arm64) macOS wheel
exists for this old `tokenizers` version range on any Python version, and
compiling from source fails against this machine's modern Rust toolchain
(a strict lint the old crate predates). Checked what `transformers` is
actually used for before judging workaround risk: the model is a heavily
vendored, modified copy of HuggingFace's old `modeling_t5.py` (reduces
but doesn't eliminate cross-version risk, since the base class and config
are still imported live from whatever version is installed). Both
plausible workarounds (relax the pins and test empirically, or stand up a
separate x86_64/Rosetta Python) cross the owner's own "significant
dependency reconstruction" stop condition — stopped and reported instead
of picking one unilaterally. No checkpoint downloaded, no model loaded.
Full findings: `agent_workspace/LADDERSYM_GATE2_FINDINGS.md`.

**Parallel launch-readiness DB inspection**: also blocked — only the
Supabase anon key is available locally (correctly RLS-restricted, as it
should be), no service-role key or direct DB connection string, and
`supabase db dump` requires Docker, which isn't running in this
environment. Flagged to the owner rather than attempting a workaround
that would need either new credentials or a new environment dependency
(starting Docker).

## 2026-10-30 — LadderSym Gate 1B: timing-accurate reference audio built and validated, blocker resolved

Owner approved building a standalone, experimental reference-audio
generator to resolve Gate 1's tempo-sync blocker (16 of 18 held-out
pieces' cached MIDI tempo tracks diverged 10-32% from real performance
duration). Audited the provenance of MusicNet's timing labels first (a
stop condition) by reading the actual dataset paper, not assuming:
confirmed note identity comes from the score, timing comes from DTW
alignment to the real recording, musician-verified at ~4% error — a
trustworthy basis, not a transcription of performer mistakes.

Built `modal_worker/generate_timing_accurate_reference_audio.py`
(standalone, not wired into production): renders 16kHz mono `score_audio`
directly from this validated per-note timing instead of the unreliable
cached MIDI tempo tracks, reusing `gm_program_for_instrument` and
deliberately skipping `transpose_for_instrument` (MusicNet pitches are
already concert-pitch; none of flute/violin/cello transpose anyway).

**Result: all 6 tested pieces across flute, violin, and cello land within
±0.71% of real duration** (vs. 10-32% before) — cello, which had zero
passing pieces in Gate 1, now matches as well as the other two
instruments. Onset-peak-detection validation came back with a low hit
rate (18-53%) but this was traced to a detector-sensitivity limitation on
dense/legato passages, not real misalignment — corroborated with a
targeted pitch-class content check (8/8 windows matched on the worst-case
piece) and the generator's deterministic note placement. 5 new unit
tests, 12/12 total passing.

Explicitly kept the benchmark-vs-production distinction separate, per
the owner's requirement: this only proves the benchmark's own
score/performance pair can be synchronized using pre-existing ground
truth — it does not claim LadderSym or this approach is production-ready,
since deriving equivalent timing for a brand-new user recording (with no
ground truth) is a different, unsolved problem. No checkpoint downloaded,
no inference run, no production changes, $0 spend, no GPU. Full report:
`agent_workspace/LADDERSYM_GATE1B_FINDINGS.md`. Awaiting owner approval
for the next stage (checkpoint download + CPU-first inference).

## 2026-10-30 — LadderSym Gate 1: systemic tempo-sync blocker found, 16 of 18 held-out pieces fail

Owner issued a conditional GO on the LadderSym benchmark with explicit
gates, Gate 1 being: render authentic `score_audio` via MuseScore from the
existing ground-truth scores (not the original recording), and verify
pitch/duration/rest/instrument correctness, tempo/timing, and whether
LadderSym's inference code actually requires score/performance audio to
be temporally synchronized — stopping and reporting if it's incompatible,
rather than silently substituting.

It is incompatible, for most of the corpus. Read LadderSym's real batching
code directly: it pairs score and mistake audio windows by matching frame
index, with no DTW or search step anywhere in the inference path, so
`score_audio` must track the real performance's actual tempo curve
throughout, not just contain the right notes. Measured MuseScore-rendered
(and `mido`-verified) durations against real performance durations across
all 18 of Track B's held-out pieces: **16 of 18 (89%) diverge by more than
5%, most by 10-32%** — root-caused to the cached ground-truth MIDI's tempo
tracks, which were built for pitch/beat-position correctness earlier in
Track B and never validated for audio-timing fidelity. Also checked
whether Mediant's existing production reference-audio feature
(`generate_reference_audio`) could substitute — it can't, for the
identical reason: it renders at a single nominal BPM with no tempo-curve
tracking at all.

Identified a real, bounded smallest-viable fix (FluidSynth render driven
by the validated per-note `onset_sec`/`end_sec` timing already in Track
B's labels CSVs, reusing `generate_reference_audio`'s own rendering
pattern) but did not build it — flagged as exactly the kind of
methodological substitution the owner's own constraints require stopping
for. No checkpoint downloaded, no inference run, no new dependencies
installed for the model itself. Full findings:
`agent_workspace/LADDERSYM_GATE1_FINDINGS.md`. Awaiting owner direction
on how to proceed before Gates 2-3 can start.

## 2026-10-30 — LadderSym feasibility report: real I/O contract confirmed, checkpoint sizes checked without downloading, one input gap found and flagged

Read-only feasibility pass on LadderSym (the model recommended in the prior
Polytune/LadderSym comparison). Inspected the actual inference code on
GitHub (`laddersym_test_inference.py`, `inference_error.py`, config files)
rather than relying on docs — confirmed the real input contract (16kHz mono
audio for both the performance and the score-audio inputs, a MIDI symbolic
score prompt, ~2.048s windows auto-chunked across the full clip internally)
and the real output contract (3-class note-level MIDI: Correct/Missing/
Extra — no separate "wrong pitch" class, which changes how a wrong_pitch
injection must be scored). Confirmed via Hugging Face `HEAD` requests
(`x-linked-size` header, zero bytes transferred) that both the
`cocochorales/prompted` and `maestro/prompted` checkpoints are ~1.93GiB.
Recommends the `cocochorales/prompted` checkpoint specifically, not
MAESTRO — MAESTRO-E is piano-only; CocoChorales-E is the dataset that
covers flute/violin/cello. Code and checkpoint license: MIT; dataset
license: CC BY 4.0 (not needed for this benchmark anyway, since Mediant's
own held-out MusicNet pieces serve as the test set). Found one real input
gap — no pre-rendered "score audio" sonification exists anywhere in Track
B's current assets — and proposed the smallest viable, explicitly-flagged
substitution (each piece's own unmodified MusicNet recording) rather than
silently assuming compatibility. Full report:
`agent_workspace/LADDERSYM_FEASIBILITY_REPORT.md`. No weights downloaded,
no inference run, no production/CREPE/DTW changes. Awaiting owner go/no-go
to download the checkpoint and run the benchmark.

## 2026-10-30 — Track B closed; security incident remediated and pushed; research comparison for Polytune/LadderSym delivered

Owner accepted Task 4B's recommendation to stop pursuing Gemini as the
primary mistake detector. Before pushing, ran a full security pass per the
owner's explicit checklist: confirmed the previously leaked Gemini key is
permanently dead (now returns `400 INVALID_ARGUMENT`, not even recognized
as a key shape), confirmed the replacement key appears nowhere in the
repo or pending commit, scanned all of git history for other credential
patterns (clean beyond the one known key — one false positive was a
third-party `node_modules/zod` test fixture, not a Mediant secret),
confirmed `.env`/`mobile/.env` are gitignored and untracked, reran the
full regression suite fresh (7/7 pass), and pushed commit `4ed94cd` to
`origin/main` with a normal push (no force, no history rewrite). The
owner's decision to leave the dead key in historical git objects (rather
than rewrite public repo history) is documented at
`agent_workspace/SECURITY_INCIDENT_2026-10-30_GEMINI_KEY.md`, pushed as
`8002763`.

Delivered a research-only comparison of Polytune and LadderSym (specialized
score-conditioned mistake-detection transformers) against Mediant's current
pipeline, at `agent_workspace/TRACK_B_RESEARCH_POLYTUNE_LADDERSYM.md` — no
implementation, no model download, no API spend. Recommends LadderSym
(ICLR 2026, MIT license, both cover flute/violin/cello) over Polytune (its
predecessor, same datasets, worse reported accuracy) if pursued, with a
proposed smallest experiment that reuses Track B's existing held-out
MusicNet benchmark and injection tooling rather than building anything new.
Parked in Backlog pending owner go/no-go approval.

## 2026-10-30 — Task 4B: production-faithful Gemini evaluation (score image + short clips don't fix it)

Owner-approved, budget-capped ($1.50/9 calls) follow-up to Task 4A, testing
whether a real score image and/or short clips — the two ways Task 4A
deviated from production — were responsible for its negative result.
Installed MuseScore 4 locally (Homebrew), rendered real scores for the same
3 Task 4A pieces, verified clef/time-signature/measure-numbering fidelity
before spending anything, then ran short-clip/no-score, short-clip/score,
and full-clip/score conditions against Task 4A's existing full-clip/no-score
baseline. Real spend: **$0.1214** (9 calls) **+ $0.0064** (1 call lost to a
revoked key before the fix, see incident below). Full analysis:
`agent_workspace/TASK4B_GEMINI_PILOT_RESULTS.md`.

**Headline result: negative, with direct mechanical proof.** Full-length
clips with a score image reproduced Task 4A's no-score result almost
exactly for the same piece (204 issues, ~1/second, both conditions) and
produced a 200-entry intonation list that walks the circle of fifths one
step per measure without ever resolving enharmonic spelling — ending in
note names with 25+ stacked sharp signs, which is not music and cannot come
from genuine listening. Short clips reduced the severity of this pattern
but not the underlying unreliability: across both real injected mistakes
and all 4 conditions tested (Task 4A's + these 3 new ones), the hit rate
was 1 clear hit + 1 partial hit out of 8 opportunities.

**Security incident, resolved:** the Gemini test key was hardcoded in
Task 4A's committed script and pushed to a **public** GitHub repo
(`mbwmatthew-ux/Mediant_`); Google auto-revoked it mid-run via GitHub's
secret-scanning partnership. Confirmed test-only, no production impact.
Both pilot scripts now read the key from `GOOGLE_AI_API_KEY`, never
hardcoded.

**Recommendation:** stop pursuing Gemini as the primary mistake detector
in this configuration; evaluate specialized score-conditioned alternatives.
Per the owner's explicit instruction, no further Track B work has started
pending their review of this result.

## 2026-10-30 — Task 4A: Gemini-only mistake-recognition pilot (negative result)

Owner-approved, budget-capped ($2.00/9 calls) pilot testing whether the
real, unmodified `evaluate_with_gemini` correctly identifies synthetically
injected pitch/rhythm mistakes, independent of CREPE/DTW and Claude
coaching. Real spend: **$0.2450** (well under cap; worst-case pre-call
estimates were ~4x the real cost, confirming the budget gate was safely
conservative). Full analysis: `agent_workspace/TASK4A_GEMINI_PILOT_RESULTS.md`.

**Headline result: negative.** 5 of 6 injected mistakes were missed (2 as
confident false negatives — "no wrong notes" stated despite a real
injected mistake). More importantly, **issue-output volume scales almost
exactly 1/second with clip DURATION, not content** — true on injected AND
control audio alike, across three different instruments and completely
different real pieces (two different Violin pieces independently produced
near-identical 200+ item descending-scale intonation lists). This mirrors
Track B's own Task 3 finding (CREPE/DTW's "detection" metric firing 100% on
control audio too) at the Gemini flag-authoring stage.

Pre-work: added a 10ms crossfade at every splice boundary
`inject_audio_mistakes.py` had previously identified as a hard digital
click, so injected mistakes don't carry an obvious editing artifact.
Confirmed via `measure_injection_boundary_artifacts.py`: the two fixable
discontinuities now measure exactly 0.0 (down from 12.4x and 1.4x the
baseline in-tone delta). One real bug caught and fixed in the first draft
(duplicated_note's crossfade anchor was computed from the wrong sample).

**Recommendation:** do not proceed to the full fused pipeline on this
design (whole 2-5 minute clips, no score image). If continuing, redesign
around short clips and/or a real score image before concluding anything
final about Gemini's actual capability — this pilot's specific shape may
have triggered a formulaic/templated degeneration mode rather than
representative behavior.

No production code touched. No CREPE/DTW tuning reopened.

## 2026-10-30 — Audio-pipeline mistake-injection benchmark (Track B, Tasks 1-3): real results in, free-leg bug fixed in final review

Closed out Track B's free/read-only work: a synthetic mistake-injection
benchmark for the audio pipeline (CREPE pitch detection + DTW score
alignment), run against real MusicNet data, no paid API calls anywhere.

**Real numbers** (18 held-out real MusicNet pieces, 72 runs): detection
accuracy 96.3% (52/54), localization accuracy 57.7% (30/52), control
false-positive rate 100% (18/18, 44.4% of those also mislocalized). Full
breakdown (per mistake type, per instrument) and methodology now committed
in `agent_workspace/AUDIO_PIPELINE_AUDIT.md`'s new "Results" section —
previously these numbers existed only in a gitignored report and a scratch
log, nowhere durable in the repo.

**Key finding:** "detection," as the benchmark defines it (any aligned event
within 0.3s of the probed timestamp), fires just as often on ordinary,
uninjected audio as on injected audio (100% control false-positive rate) —
it mostly measures audio event density, not mistake-specific anomaly
detection. **Localization accuracy is the metric with real signal** for
deciding whether a case is worth sending to Task 4's paid Gemini/Claude leg.

**Final whole-branch review fix (this entry):** `benchmark_full_pipeline.run_free_legs`
called `load_ground_truth` (rows have no `end_sec`) and fed that straight into
`inject_mistake` (which requires `target["end_sec"]`) — this raised `KeyError`
on any real piece, and hardcoded `instrument="Violin"` regardless of the
piece's real instrument; it had never actually been run against real data.
Fixed to use `load_ground_truth_with_end_sec` and the real per-piece
instrument (both via the same MusicNet-metadata mechanism
`run_task3_benchmark.py` already used), then made `run_task3_benchmark.py`'s
`run_one_condition` call `run_free_legs` directly for the 3 injected
conditions instead of duplicating the same chain inline. Re-ran the real
18-piece benchmark after the refactor and confirmed every reported number
is unchanged. Updated `test_benchmark_full_pipeline.py`'s mock to patch the
corrected function names and to assert the real per-piece instrument reaches
`run_pitch_tracking` (mocked to a non-"Violin" value), so the test can no
longer hide either bug. Also updated `agent_workspace/AGENT_TASKS.md`'s
Track B entry (moved to Needs Review — Task 4's paid-leg budget is the
owner's next decision, not approved here).

## 2026-10-30 — Compound-meter beat-convention fix deployed; Track A production-accuracy benchmark underway

**Deployed to production** (`modal deploy modal_worker/worker.py`): the
score-reading prompt now defines the compound-meter (6/8, 9/8, 12/8) beat
convention explicitly — one beat = one dotted quarter note, not a plain
quarter note. Fixes a real, confirmed bug (Claude was defaulting to the
simple-time convention even in compound meters), measured via a real
production probe on piece 2243: duration-sum false positives in
`validate_measure` went 11→0, unresolved-measure count 18→5, across two
independent post-fix runs. **This is a validation-reliability fix only —
it does not move measured pitch-transcription accuracy**, which stayed at
0/20 exact-measure both before and after.

Added `modal_worker/test_analysis.py::test_validate_measure_duration_sum_compound_meter`
(4 meters covered: 12/8, 9/8, 6/8, 4/4-unaffected). Full suite: 913/913.

**New tooling, both zero-marginal-cost (reuse already-collected probe data,
no new API calls):**
- `modal_worker/score_detailed_metrics.py` — note-level Levenshtein alignment
  scoring (pitch accuracy / rhythm accuracy / substitution-insertion-deletion
  breakdown) on top of the existing binary exact-measure-match metric, which
  was hiding real signal (piece 2243: 0/20 exact-measure but 30.7% pitch
  accuracy, 21.6% rhythm accuracy at note level).
- `modal_worker/experiment_crop_tightness.py` — tests whether tight
  single-measure crops (vs. the whole-row fallback) change pitch accuracy on
  the worst measures. Written and dry-run verified; blocked on exhausted
  Anthropic API credit before any real call ran (zero cost incurred). Paused
  per owner's explicit choice, not for a technical reason.

**Real finding surfaced while verifying the experiment's premise (before
spending anything):** the deterministic row-segmentation step that's
supposed to supply `resolve_measure_disagreement`'s tight crops has
confidence 0.21–0.36 (its own gate requires ≥0.6) on piece 2243's dense
rows — so resolution has been silently falling back to whole-row crops on
exactly the measures this investigation cares about. Previously
undiagnosed; not yet root-caused further.

See `agent_workspace/AGENT_TASKS.md` ("Track A" entry, In Progress) and the
Obsidian vault's Fixes/Gotchas/Decisions for the full diagnostic history.

## 2026-10-23 — Visual score-reading validation harness: final-branch-review fix wave (2 Critical, 3 Important, 1 Minor)

Fixed every finding from the final whole-branch review of the visual
score-reading validation harness (spec:
`.superpowers/sdd/2026-10-23-visual-score-reading-validation-harness/`),
both independently confirmed by the controller before any fix landed.

**C1 (Critical):** `validate_score_reading_against_corpus.py`'s
`score_measures` was comparing Claude's vision-read measures against
music21 ground truth using `w._measure_fingerprint` — a SAME-SOURCE
comparison function that compares raw pitch strings and raw duration
units. Across independent sources this silently breaks on every
flat-spelled note ("Bb4" vs music21's "B-4" — never equal as raw
strings) and every compound-time measure (Claude reports notated beats;
music21 reports quarterLengths — they diverge in 6/8, 12/8, etc.).
Switched to `w._cross_source_measure_match(predicted, ground_truth,
time_sig)`, which normalizes both before comparing. This required adding
a `"time_signature"` field (music21's `ratioString`) to every ground-truth
entry in `build_visual_validation_corpus.py`, threaded through every call
site. Confirmed this isn't academic: piece 2243 in the real corpus is
genuinely in 12/8.

**C2 (Critical):** `render_musicxml_to_pngs`'s raw `resvg_py.svg_to_bytes`
output is RGBA with a fully transparent background whose underlying RGB
is `(0,0,0)`. `read_score_notes_claude`'s own pipeline drops alpha via a
plain `.convert()`, so every clean-tier page and the anchor's page1.png
would have been read as solid black. Confirmed directly:
`Image.open(...).convert("L")` on the old clean/2191_page1.png gave mean
pixel value 0.0. Fixed by flattening RGBA onto a white canvas (same
pattern Task 6 already used for the degraded tiers) before writing to
disk. Post-fix spot check: mean pixel value 236.25.

**I1 (Important):** ground truth was extracted from the pre-write
`measured` stream, but `measured.write('musicxml', ...)` runs music21's
own export clean-up, which can change measure content afterward (72/2421
measures differed in the real corpus). Fixed by re-parsing the written
file and extracting ground truth (and the time signature) from that
re-parsed stream instead.

**I2/I3/I4/M1** (bundled, same files): corrected a false docstring claim
("zero simultaneous-offset Note pairs" — actually 116 measures have
them); fixed stale `GEMINI_API_KEY`/`--subset` usage docs and the
"deployed Modal app" wording (`with w.app.run()` is an ephemeral local
run); replaced `FAST_ITERATION_SUBSET` (was ~10 pages) with the 4
confirmed single-page pieces plus one more for instrument breadth (6
pages total); made `_call_read_score_notes_with_one_retry` also retry on
an error-shaped (non-raising) result, not just a raised exception.

Rebuilt the real corpus and anchor from scratch after the C2/I1 fixes
(both change what gets written to disk): 24 pieces built/0 skipped, 54
mild + 54 severe degraded pages (unchanged counts), anchor regenerated
with a `time_signature` field. `test_visual_validation.py`: 46/46 checks
passing. `test_analysis.py`: 697/697 (unaffected, worker.py untouched).
Full report:
`.superpowers/sdd/2026-10-23-visual-score-reading-validation-harness/final-fix-report.md`.

## 2026-10-23 — Visual score-reading validation harness, Task 6: degradation tiers + CLI, real-run RGBA bug found and fixed

Task 6 of the visual-score-reading validation harness (spec:
`.superpowers/sdd/2026-10-23-visual-score-reading-validation-harness/`).
Added `degrade_mild`/`degrade_severe` to `modal_worker/degrade_visual_corpus.py`,
composing Task 5's 5 pixel-transform primitives (rotation, perspective warp,
lighting gradient, blur, JPEG recompression) into two severity tiers, plus a
`main()` CLI that runs them against Task 4's real clean corpus on disk.

**Real bug found only by running the CLI for real, not by unit tests:** the
clean corpus's rendered PNGs are RGBA with a fully transparent background whose
underlying RGB channel data is `(0, 0, 0)` — it only *looks* white because
viewers composite transparency onto white by default. A plain
`Image.open(path).convert("RGB")` drops the alpha channel and keeps that raw
black RGB, which turned the degraded output into a solid black rectangle on the
first real run (confirmed: every background pixel sampled was `(0,0,0,0)` RGBA
→ `(0,0,0)` after a naive convert). Invisible to unit tests because the existing
test fixture (`_make_test_image()`) is plain RGB with no alpha channel. Fixed by
flattening RGBA onto an actual white canvas using the alpha channel as a paste
mask before degrading. Re-verified by eye after the fix: both `degraded/mild/`
and `degraded/severe/` pages are legible sheet-music photos with the intended
degradation visible, not black squares.

31/31 checks passing. Real run: 54 mild + 54 severe pages written (matches the
clean corpus's real PNG count — the brief's prose said "78 PNGs" but `clean/`
is actually 54 PNGs + 24 `.musicxml` files = 78 total entries; the glob pattern
`*.png` was correct regardless). See the full report for exact output:
`.superpowers/sdd/2026-10-23-visual-score-reading-validation-harness/task-6-report.md`.
Commit `8dcedca`.

## 2026-10-15 — Pitch-tracker fix: within-segment jump detection (two CREPE model/decoder swaps tried and reverted first)

Follow-up to the DTW alignment work below. After rest-anchored
segmentation took real-corpus (MusicNet) alignment accuracy to 60.1%,
the remaining weak pieces were root-caused to the pitch tracker itself:
under-detection in sustained low-register legato (CREPE's voicing never
dips between two genuinely different notes, so no onset fires) and
over-counting from vibrato/pitch noise in other pieces.

**Two CREPE model/decoder changes tried and reverted** — both explicit
speed-for-accuracy compromises already in `run_pitch_tracking`
(`model="tiny"`, `decoder=weighted_argmax`), tempting to flip back:
Viterbi decoding returns a near-degenerate periodicity value (median 0.0
on a real piece vs 0.8+ under the current decoder) incompatible with
every voicing threshold — dropped accuracy from 60.1% to 39.1%, reverted
immediately. The full model alone gave a healthy confidence distribution
but only +1.8pt overall with one real regression, at a ~17x CREPE
latency/cost increase (4.7 hours to validate the 24-piece corpus) — the
user explicitly rejected this trade ahead of production launch.

**Shipped instead (commit `25dd6ef`): `_detect_within_segment_pitch_jumps`.**
Stays on CREPE "tiny" entirely — a cheap post-processing pass over its
EXISTING pitch output. Confirmed on real audio (MusicNet piece 2217)
that a single CREPE voiced segment can span 19 semitones across 3+
distinct sustained pitch levels, because neither CREPE's confidence nor
librosa's onset detector registers the transition. The new function
median-filters each voiced segment (kills CREPE's characteristic
lone-frame octave glitches) and flags a real attack wherever pitch steps
≥2.5 semitones and HOLDS for several frames (ruling out vibrato, which
oscillates back). Negligible added compute: confirmed 118s for the full
24-piece validation corpus, matching the original tiny-model baseline.

**Validated against the real 20-piece MusicNet corpus:** overall 60.1%
→ 63.7%. Two large gains: 2186 +53.1pts (15.8%→68.9%), 2217 +24.4pts
(21.4%→45.8%). Smaller gains: 2242/2293/2297. One honest, bounded
regression: 2220 -6.2pts (6.6%→0.4%) — traced directly to this detector
adding candidate events to an already over-counting piece; the other
over-counting pieces held flat.

## 2026-10-13 — Score-alignment fix, third round: rest-anchored DTW segmentation

Same-day follow-up to the provenance-collapse fix below, targeting the
residual gap it left documented: `dtw_align_to_score`'s pure-pitch DTW has
no way to recover once a missed onset shifts the path off the true
diagonal — confirmed on real MusicNet audio, the predicted/true measure
offset grows monotonically for the rest of the piece once it starts (e.g.
piece 2297: -2 to -107 measures).

**Three "time-anchor" variants tried and abandoned first** (bias the DTW
cost toward a modeled tempo line) — each validated against real audio,
each failed differently: a global 2-point secant was net NEGATIVE overall
(55.7%→52.9% correct) while badly breaking previously-good pieces 2219/2293;
a full-path robust fit no-op'd on exactly the catastrophic pieces it
targeted (drifted notes become the outlier-trimming's statistical
majority); an early-window fit broke almost everything. All reverted,
nothing shipped from that line.

**Shipped instead: rest-anchored segmentation (commit `c25e332`).** Matches
written score rests (`collect_rest_windows`, already used by the
rest-violation detector) to real silence in the detected audio within a
tight beat-based window, uses confident matches as hard resync checkpoints,
and runs DTW as independent bounded sub-problems between them instead of
one long path — no tempo model, only activates where score and audio
independently agree a rest happened, and falls back to exactly the old
single whole-piece DTW otherwise (the common case for rest-sparse pieces).
Two false-positive matching bugs were found and fixed via real-data
diagnosis before this passed the full-corpus gate (see Obsidian session
note for the tuning history).

**Validated against the real 20-piece MusicNet corpus:** overall
exact-measure-match correct 55.7%→60.1%. Six catastrophic pieces
meaningfully improved: 2204 +24.2pts (8.6%→32.8%), 2242 +35.9pts
(10.7%→46.6%), 2297 +12.5pts (0%→12.5%), 2220 +5.4pts, 2222 +5.3pts, 2296
+5.5pts. Every previously-good piece held within noise (worst: 2293
-1.1pt). Three pieces remain weak (2186, 2217, 2241) — too few usable
rest/audio-gap matches in those specific pieces; tracked in
`AGENT_TASKS.md`'s Backlog, not a regression.

## 2026-10-13 — Score-alignment fix, second attempt: provenance-gated event collapse (first attempt reverted after real-corpus validation)

Follow-up to the MusicNet score-alignment validation (2026-10-11 session,
below the pitch-detection entry) — that validation found `dtw_align_to_score`
catastrophically wrong (0-3% correct) on 9 of 20 real Bach solo pieces, all
slow/sustained movements, because `run_pitch_tracking` over-samples sustained
notes and the pure-pitch DTW has no way to recover once the audio-to-score
event ratio drifts from 1:1.

**First attempt (reverted):** clustered same-pitch events using `sound_end`
(the release-walk's own continuity signal). Passed every unit test, got
committed, and the real-corpus MusicNet re-run AFTER that commit found it
badly regressed 8 previously-good pieces (one dropped 67.8% → 0%) — the
tolerance that rides through vibrato wobble also rides across real half-step
melodic transitions (E-F, B-C, any neighbor-tone ornament), and a real
5-note ornament on piece 2202 got merged into one false cluster. Reverted
(commits `1e84878`/`d7dd909`).

**Second attempt (shipped):** `run_pitch_tracking` now tags each event with
`from_probe` — was it a deliberately-inserted dense mid-sustain sample, or a
believed real attack? `dtw_align_to_score`'s clustering only ever collapses
a `from_probe=True` event into a preceding cluster; a believed-real attack
never merges, regardless of pitch or timing. Validated against the full
MusicNet corpus via a throwaway, uncommitted spike **before** writing the
spec, and again on the real implementation **before** committing the wiring
(the one structural process fix from the first attempt): all 8
previously-good pieces land within 5 points of baseline (worst case -2.2
points), and 5 of 9 previously-catastrophic pieces improved substantially
(2221 0.8%→87.3%, 2222 0.1%→32.2%, 2242 1.5%→10.6%, 2288 2.3%→95.8%, 2293
1.9%→82.0%). A documented, scoped-out residual gap remains on 6 pieces
(2204, 2220, 2241, 2296, 2186, 2297) where onset detection misses the
transient between two real sustained low notes — see Backlog. 685/685
checks passing with the real audio stack, 680/680 without. Deployed.

See `docs/superpowers/specs/2026-10-13-dtw-provenance-based-collapse-design.md`
and the matching plan, and the Obsidian vault's Sessions notes for both
attempts (2026-10-12 reverted, 2026-10-13 shipped) for the full root-cause
narrative.

## 2026-10-11 (2) — Fixed the breath-noise gate: 60.7% → 95.6% pitch-detection accuracy on a real external corpus

Direct follow-up to the audit below. Owner asked specifically to close the
two weak points the TinySOL validation surfaced — quiet-note recall and a
strings-specific gap — and gave standing approval to implement and verify
without further check-ins.

**Root cause, found by instrumenting real failing clips directly:**
`run_pitch_tracking`'s breath-noise gate discarded any candidate note below
a FIXED absolute RMS floor (0.012, ~-45dBFS) — a number that silently
assumed every input recording sits at a similar overall loudness. A real,
correctly-played mf violin G3 from TinySOL measured `rms_attack=0.00196`,
six times below that floor, while CREPE itself tracked its pitch with
excellent confidence (mean periodicity 0.81) — the gate, not the pitch
detector, was discarding it. Checked at scale across a random sample of
150 real missed notes: 0 had no onset detected at all, but 98.7% measured
below the absolute floor despite being genuine sounding notes — TinySOL's
anechoic studio recordings are simply mastered quieter overall than
whatever recording the 0.012 constant was tuned against. This is also a
real robustness gap for actual users: a phone-mic recording can just as
easily sit at an unusually quiet absolute level (mic distance, room
acoustics, a naturally quiet instrument).

**Fix:** the gate is now relative to each take's OWN loud passages
(`take_loud_rms`, the mean RMS of its loudest 20% of 100ms windows,
computed once per take) instead of a fixed absolute number — same design
philosophy this file already uses for `take_flatness_median`. Calibrated
against the TinySOL corpus itself: real missed notes measured a median
37% and a 25th-percentile 24% of their take's own loud-window baseline, so
the new relative factor (15%) is a deliberately conservative cut below
where real signal actually sits. A small absolute backstop (0.0003) stays,
purely against literal digital silence.

**Measured, not assumed — re-ran the full 2,224-clip TinySOL validation
before and after:**

| | Before | After |
|---|---|---|
| Overall correct | 60.7% | **95.6%** |
| pp (quiet) correct | 18.1% | **96.2%** |
| Violin correct | 46.5% | **94.7%** |
| Viola correct | 38.5% | **96.8%** |
| Precision when a pitch IS detected | 96.4% | 96.4% (unchanged) |

Both of the owner's flagged weak points (quiet-note recall, the
strings-specific gap) turned out to be the SAME root cause — fixing one
fixed both. Precision-when-detected is identical before and after: this
rescues detections that were being thrown away wholesale, not a trade of
false positives for recall.

**Also fixed along the way:** `run_pitch_tracking` had zero prior unit
test coverage — two new regression tests ([179]/[180]) are the first in
this file to call it against real audio, using an embedded real TinySOL
fixture (`testdata/real_violin_note_tinysol_g3_mf.wav`, CC-BY 4.0) plus a
synthetic silence case for the safety backstop. Writing them surfaced a
second, independent bug: `test_analysis.py`'s module-stubbing (`for _n in
[...]: sys.modules.setdefault(_n, MagicMock())`) unconditionally stubs
torch/torchcrepe/librosa/soundfile the first time this file is imported in
a process where they aren't ALREADY imported — including inside worker.py's
own later, lazy real imports — which silently broke real audio processing
in any environment that actually has these packages installed, purely from
import ORDER. Fixed to check (via `importlib.util.find_spec`, no import
side effects) whether the whole real audio stack is actually available,
all-or-nothing — a partial mix crashes elsewhere with an unrelated-looking
`TypeError` (scipy internally checking `isinstance(x, torch.Tensor)`
against a MagicMock stub). The two new tests skip themselves cleanly (not
fail) in an environment without the real stack, preserving this file's
"runs anywhere, no audio needed" guarantee for the other 665.

**New tool:** `modal_worker/validate_pitch_against_tinysol.py` — reusable
offline validation harness (same category as `replay.py`), joined in
`modal_worker/testdata/` by the one embedded real fixture it needs for its
own regression tests.

668/668 checks passing (including the 2 new ones) in an environment with
the real audio stack installed; 665/665 unchanged in one without it.
Deployed.

## 2026-10-11 — Full-product audit: real findings, not reassurance

Owner asked for a full scrutiny of the product's accuracy and launch
readiness, with a direct verdict. Investigated against the live
database and current code rather than the (5-month-stale) planning
docs:

- **RLS is correctly configured** on every sensitive table (`takes`,
  `songs`, `profiles`, etc.), all scoped to `auth.uid()` — the old
  "unconfirmed" note in the product-state doc was wrong.
- **199 completed takes exist, across a real instrument mix** — Cello
  (60) and Violin (12) are actually the MOST real-world-tested
  instruments, more than Clarinet (40). Ran the accuracy-baseline
  harvesting query from `ACCURACY_BASELINE.md`: **zero teacher
  annotations exist on any of the 199 takes.** The entire precision/
  recall pipeline (`replay.py`, `score_against_annotations.py`,
  TeacherDashboard annotation UI) is built and tested and has never
  been fed one real data point — there is no measured accuracy number
  for this product, anywhere, only architecture and single-user spot
  checks.
- **Stripe code is deployed but not operational** —
  `create-checkout-session`/`stripe-webhook` exist but no
  `STRIPE_SECRET_KEY` or price IDs are set in Supabase secrets; they'd
  hard-fail if called. `RequireSubscription.jsx` still only checks
  login, not plan.
- **`cleanup-storage` is deployed but nothing schedules it** — no
  pg_cron (extension isn't even installed), no workflow calls it.
  Recordings accumulate forever right now. Deliberately NOT wired up
  as part of this pass — it permanently deletes user media, which is a
  retention-policy decision for the owner, not a code fix to make
  unilaterally.

**Fixed (no decision needed, zero risk):**
- Pinned `fastapi[standard]>=0.115,<1.0` in the Modal image — the last
  unpinned dependency from the audit the `anthropic` incident
  (2026-09-10) itself called for.
- Deleted `src/pages/Record.jsx` (930 lines, zero imports, `/record`
  already redirects without rendering it).
- Deleted the fully-dead teacher-annotation code path in
  `Analysis.jsx` (`submitAnnotation`/`deleteAnnotation` plus their
  state — `annotations`/`activeAnnot`/`annotLoading`/`rejectReason`) —
  confirmed zero live callers or reads before removing. The real
  annotation UI is `TeacherDashboard.jsx`; this path was dead weight
  that would have quietly corrupted the ground-truth pipeline if ever
  revived without a `flagKey`.

665/665 worker tests passing, build clean, lint net -8 problems (dead
code), zero regressions.

**Verdict: not yet launch-ready, and the biggest gap isn't a bug — it's
the absence of any measured accuracy number.** See the Completed entry
below (2026-10-11) and `AGENT_TASKS.md`'s "Current Goal" for the full
picture and the owner's remaining decisions.

## 2026-10-10 (2) — Whole-performance flags no longer pile up on the first measure

User noticed flag counts decreasing steadily from the first measure
onward ("first measure there's like 3-4 flags... less and less as you
progress") and didn't want that inconsistency. Checked whether it was
real or an artifact by pulling the flag-measure distribution across
several recent takes of DIFFERENT pieces, not just one — the smoking
gun was a take starting at measure 114 (not 20) showing the exact same
pile-up AT measure 114, which rules out "this piece's opening was
genuinely rough" and points at something keyed on `start_measure`
itself.

Root cause: the backend already tags several categories as whole-
performance observations with no single relevant measure — posture,
technique, overall intonation tendency, overall tempo vs. marking/
declared, overall timing drift (`global: true` in the flag JSON,
`worker.py`'s `_played_lo`/`measure_lo` anchoring). It anchors all of
them on the student's first played measure as a display convention,
with a `measure_end` spanning the full piece to mark them as whole-take
facts. `Analysis.jsx` and `FixThisSection.jsx` never read `global` at
all — every flag was counted, highlighted, and clustered identically,
so 5-8 whole-take notes visually stacked onto one measure's card every
single take, and `FixThisSection`'s "section to work on" picker (which
scores by flag count per measure-cluster) was systematically biased
toward recommending the opening measures regardless of where real
mistakes were.

**Shipped (frontend only — zero new analysis, applies retroactively to
every already-stored take):** `Analysis.jsx`'s "DETECTED ISSUES" list
now stable-sorts `global` flags to their own "Overall performance"
group below the per-measure list (original flag index preserved for
annotations/Loop/keyboard-nav, which key off it); the sheet-music
marker overlay no longer draws a pin for a `global` flag (it isn't
really "at" that measure); the header's flag-density waveform indicator
excludes them too. `FixThisSection.jsx`'s worst-section clustering now
filters `global` flags out before scoring. Build clean, lint unchanged
(67/67 pre-existing findings in both touched files, verified via
`git stash` diff) — no test suite covers this (frontend-only, no
worker.py change).

## 2026-10-10 — Resolution-call budget now prioritizes the student's own played range

User reported losing feedback on the final measure(s) of a take
("Procession of the Nobles", m.20-37) despite the visual read working
well overall. Root-caused with real evidence, not a guess: pulled the
take's `analysis_quality.coverage` and `pipeline_debug` from the DB,
found `measures_analysed: [20, 35]` (should have reached 37), then had
the user resubmit the identical take with live Modal logs capturing
the exact trace: `m.37: disagreement ... resolution call cap (25)
reached`. `read_score_notes_claude` reads the WHOLE photographed page
(here, 37 measures) and resolves Claude-disagreement in page-scan
order against a fixed cap — so disagreements in measures the student
never played (1-19) spent the entire budget before the scan reached
measure 37, the one measure the student's own report depended on.

**Shipped:** `read_score_notes_claude` takes a new optional
`end_measure` param (default `None`, so
`read_score_notes_for_reference_audio`'s call site — no declared range
— is byte-for-byte unchanged). When given, the resolution-call queue is
stable-sorted so measures inside `[start_measure, end_measure]` are
attempted first, within the SAME 25-call cap — zero added Claude-call
cost, explicitly chosen over raising the cap because the user flagged
wanting to avoid wasting credits on repeated resubmissions. Threaded
through from `run_full_analysis`'s existing `end_measure`. New
regression test ([178]) reuses the existing cap-fan-out fixture (30
measures, 28 disputed, cap 25) with a played range (28-30) chosen to
be exactly the tail page-scan order would otherwise starve — red
without the fix (`TypeError` on the missing kwarg, confirmed via
`git stash`), green with it. 665/665 tests passing. Deployed
(`modal deploy modal_worker/worker.py`).

## 2026-10-09 (2) — Parallelized score-reading: ~15min analyses should drop to roughly 5-7min

User pushback after the self-heal fix: "that single attempt took nearly
15 minutes, that is crazy." Used the real timing breakdown already in
hand (from root-causing the self-heal bug) to find the actual latency
drivers in `read_score_notes_claude`, rather than guessing: two
independent Claude score-reads ran sequentially (~6min) with a third
tie-break read only starting after that (~5min more, and on the real
take in question, always needed — it disagreed with the other two on
every single measure), then up to 25 individual measure-resolution
calls ran one at a time (~3min) despite being fully independent of each
other. None of this was sequential for a correctness reason — only
because the code happened to dispatch it that way.

Presented the two safe, zero-added-cost wins (parallelize the reads;
parallelize the resolution calls) plus one cost/latency tradeoff
(always fire the third read speculatively instead of waiting to see if
it's needed) as an explicit choice; owner approved all three.

**Shipped:** all three Claude score-reads now dispatch concurrently via
a ThreadPoolExecutor from the start of the function (previously two
sequential + a conditional third); the up-to-25-call resolution loop
now queues every measure needing resolution during its existing
row/measure walk and dispatches them all concurrently once the walk
completes, instead of one Claude call at a time. Both are safe: every
read is independent, and every resolution call creates its own
Anthropic client with no shared state. 660/660 tests passing (two
pre-existing mocks updated to supply a third response, since production
now always makes 3 read calls, not 2-then-conditionally-3). Deployed.

Estimated against the real take's own numbers: dispatch stage ~10m37s
summed -> ~4m47s (bounded by the slowest of the three, not their sum);
resolution stage ~3min summed -> bounded by the single slowest call.
**Not yet confirmed by a live run** — this is a wall-clock claim a test
suite can verify is functionally correct but cannot itself measure;
needs one real take submission to confirm actual savings.

## 2026-10-09 — Fixed a second, deeper "Analysis failed" bug: backend self-heal watchdog was stuck at 5 minutes

Same user-visible error as 2026-10-02's fix recurred, but a genuinely
different and more serious root cause. Checked the actual stuck take in
the DB: `job_status` was still `"processing"` 21+ minutes after it
started. Modal's own log for that run showed `run_full_analysis` hit
its 890s hard timeout and was forcibly cancelled mid-resolution-loop at
14m55s — the job was dead, not just slow, and was left orphaned in
`"processing"` forever because nothing ever polls `job-status` again
once the frontend's own poll loop gives up or the user navigates away
(self-heal logic lives only inside that endpoint).

The deeper bug: `job-status/index.ts`'s self-heal threshold was still 5
minutes — set before the score-reading pipeline started doing 2-3
sequential vision reads plus a per-measure resolution pass, and before
`run_full_analysis`'s own Modal timeout was raised to 890s. Any take
genuinely taking 5-14.8 minutes (confirmed real, not rare: 12m20s
success on Oct 2, 14m55s kill on Oct 9) would get self-healed to
"failed" by this watchdog while the backend was still correctly
working. `generate-reference-audio/index.ts` already hit and fixed this
exact inconsistency (`STUCK_JOB_MS = 950 * 1000`) — `job-status`'s
sibling self-heal never got the matching update. Applied the identical
value. Also manually marked the one real orphaned take as failed in the
DB (one-time cleanup). Deployed.

**Open question, not resolved here:** should `run_full_analysis`'s own
890s Modal timeout be raised further? The Oct 9 run was killed while
mid-resolution-loop, close to finishing — a higher ceiling might let
this class of job (long, disagreement-heavy scores) actually succeed
instead of failing more honestly. Left for the owner: raising it has a
real Modal compute-cost tradeoff this fix didn't decide unilaterally.

## 2026-10-02 — Home screen removed; fixed a false "Analysis failed" error on legitimately slow takes

**Home screen removed (commit `e5f0898`).** Deleted `Home.jsx`/
`Home.module.css`, the `/home` route, and AppShell's entire `isHome`
branch (the permanently-open 232px rail, no top bar, tip card, profile
row) — every route now uses the single standard layout the rest of the
app already runs. The Home nav item and icon are gone from both the
desktop sidebar and mobile bottom nav. `/sessions` is now the landing
destination everywhere `/home` used to be (post-auth redirects, logo/
brand links, the dead `/record` redirect).

**Fixed a false "Analysis failed: taking longer than expected" error
(commit `ef1d2cc`).** Root-caused against a real failed take: the
backend finished successfully in 12m20s — well within its own 890s/
14.8min Modal timeout — but `NewRecordingModal.jsx`'s polling loop gave
up after exactly 10 minutes (120 attempts x 5s) and showed the user a
false failure on a job that was still legitimately running and went on
to succeed. `useReferenceAudio.js` had already hit and fixed this exact
bug (120 -> 200 attempts, same reasoning) — this sibling loop just never
got the matching fix. Applied the identical change.

## 2026-10-01 — Universal root cause of broken visual analysis: EXIF orientation never applied

User reported visual analysis was "practically nonexistent" on a new real
take (a portrait iPhone photo of a clean, well-engraved clarinet part —
not a hard read for a human). Root-caused by direct reproduction against
the actual photo rather than theorizing: `split_page_into_rows`
fragmented the page's 9 real staff systems into 17 unusable slivers
(64-118px tall, several missing their own staff lines entirely), and
Audiveris returned zero measures on every one of the 17 rows.

Traced to the real cause: the downloaded JPEG carried EXIF
orientation=6. Phone cameras store portrait photos as sensor-native
landscape pixel data plus an orientation tag telling a viewer to rotate
for display — the pixels are never physically rotated. PIL's
`Image.open()` does not apply that tag, and nothing in `worker.py` ever
did either, so every pixel-axis-dependent algorithm (row splitting,
dewarping, readability scoring, Audiveris, even the whole-page image
sent to Claude/Gemini) was scanning along the wrong axis on an
uncorrected portrait photo — the overwhelming majority of real-world
uploads, not an edge case. Confirmed directly: applying
`ImageOps.exif_transpose` before `split_page_into_rows` turned 17
fragments into 8 properly-bounded rows with real, periodic staff-line
spacing detected on several.

**Fixed (commit `3c1832a`):** added `_normalize_page_orientation()`,
called once at download time in `run_full_analysis` before a page's
bytes enter the `pages` list — so every downstream consumer sees
correctly-oriented pixels without each needing its own fix. No-ops
(never re-encodes, never raises) when no correction is needed or the
bytes aren't a PIL-decodable image (a PDF page, for instance).

This was investigated as a brainstorming-skill architectural question
("should we switch to OMR-first or a different vision vendor?"). Deep
research (OMR state of the art, vision-LLM music-reading benchmarks,
hybrid approaches) found real, structural, cross-vendor limitations in
how well any current vision-LLM reads music notation — but also found
this specific failure was dominated by a concrete, fixable pipeline bug
rather than a model-capability ceiling. Recommendation: defer the larger
architecture pivot until the fixed system's real failure rate is known;
the research is preserved in this session's transcript for when that
question is revisited.

Verified red/green against a real fixture (`testdata/
real_photo_sideways_exif_portrait.jpg`, a downsampled copy of the actual
failing photo with its EXIF tag intact): unrotated, 0 of 11 fragmented
rows clear "poor" quality; corrected, row count drops to 8 with 4
reaching real periodic staff-line spacing. 660/660 tests passing (4 new).

## 2026-09-30 — Full pipeline audit: 5 real bugs fixed across visual/audio/reference-audio, 2 documented as deliberate non-fixes

Requested as a full audit of the analysis pipeline (visual, audio,
synthetic reference-audio generation) after a long live-debugging session.
Ran three independent, parallel code reviews (one per area), personally
re-verified every finding against the actual code before touching
anything, fixed what was real, and documented what wasn't fixed and why.

**Fixed (commit `4d91b50`):**
1. `dtw_align_to_reference` stamped only `"measure"` on aligned events —
   never `score_idx`/`score_beat`/`score_dur_beats`/`score_abs_beat`/
   `score_pitch`. `analyze_timing_vs_score` (placement/drift/duration —
   the whole objective-timing category) gates on `score_idx is not None`,
   so it was silently disabled outright whenever reference-MIDI alignment
   was used — which `run_full_analysis` treats as the MOST accurate
   alignment source and prefers over score DTW whenever a reference MIDI
   exists. Not a rare path. Fixed by stamping the same field set its
   sibling `dtw_align_to_score` already produces.
2. Same function also used a closed-end DTW traceback, reproducing a bug
   already fixed in that sibling (forcing a partial take's last events
   onto the reference's final note, smearing every later measure
   number). Ported the same open-end-traceback fix.
3. `useReferenceAudio`'s `generate()` had no in-flight lock, and the
   drag-to-select range's own "Play" button had no `disabled` state at
   all — two calls issued close together (e.g. the main Play button and
   the range button) could each independently trigger a full, separately
   paid Modal generation. Fixed with a shared in-flight promise plus the
   missing `disabled={isLoading}`.
4. `_generate_reference_audio`'s "never synthesize from an unvalidated
   read" refusal gate trusted a fallback score's shape, not its
   provenance — a score_cache row written before the validation pipeline
   existed carries no `unresolved_measure_count` at all and read as
   fully trustworthy by absence of a red flag. Fixed: a vision-sourced
   fallback missing its validation markers is now refused; deterministic
   MusicXML-sourced fallbacks (which never carry these markers and have
   no hallucination risk) are correctly still accepted.
5. The adjacent-duplicate-measure check (2026-09-29) risked
   false-positiving on legitimately repeated long passages. Narrowed to
   measures with ≤3 notes — the real bug it exists for (m.33/34) was a
   single held note — keeping full protection on the observed failure
   shape without risking real feedback on legitimate longer repeats.

**Documented, not fixed (deliberately):** `resolve_measure_disagreement`
discards the other two candidates in a genuine 3-way Claude disagreement,
showing the model only the single tie-broken winner rather than all
competing readings its own prompt describes. Real, but bounded severity
(the "transcribe fresh" fallback means it doesn't guarantee a wrong
answer) and the function's history shows a *deliberate* simplification to
single-target resolution — reversing that is a real design discussion,
not something to rush under audit time pressure.

653/653 checks (640 before — 13 new, all red/green verified by hand).
Frontend build and lint clean. Backend deployed to Modal; frontend pushed
to `main` (Vercel auto-deploy).

## 2026-09-29 — Two more real bugs found and fixed in production: a numpy import race, and adjacent-measure vision hallucination

**Numpy circular-import race (commit `c3d0e14`):** a real take
(`24294c2c-e0cd-40e0-aff5-6da5287b10f4`) lost its entire analysis to `"cannot
import name 'NDArray' from partially initialized module 'numpy._typing'"`.
Root cause: `run_full_analysis`'s `ThreadPoolExecutor` runs the audio pipeline
and the score-reading pipeline concurrently, and both do their own lazy
`import numpy as np`. On a cold container, two threads racing to import numpy
for the first time at nearly the same instant can crash — numpy's own
submodule imports aren't guaranteed thread-safe. Fixed by importing numpy
once, eagerly, in the main thread before the pool starts. Only one occurrence
in the last 5000 log entries — a rare race, not a systematic failure.

**Adjacent-measure vision hallucination (commit `e634508`):** user reported
two symptoms in the same take — a dynamics judgment that contradicted itself
within the same passage, and "wrong note" flags on notes that were actually
correct. Traced directly to real data: pulled the take's persisted
`measure_layout` and found measures 33 and 34 were byte-for-byte identical
(same single D5 dotted half, same duration) — a known Claude vision
hallucination pattern this codebase already documented (measures repeating
across a page, which splitting into per-row crops was built to reduce), still
possible *within* one row crop. The phantom duplicate measure shifts every
downstream measure-to-timestamp mapping — the log shows the real DTW
alignment being rejected as "untrustworthy" and falling back to a rough
even-distribution estimate for exactly this passage — which plausibly
explains both symptoms as one root cause: the wrong nominal measure getting
compared against the real audio.

Why the existing cross-read voting and Audiveris tie-break both missed it:
they check whether independent SOURCES agree with each other on one measure
number. Neither can catch a source that's wrong but internally consistent
with itself — if every independent read converges on the same
simplification, there's no disagreement to catch. Added a new, orthogonal
check: compare each finalized measure's content to its immediate numeric
neighbor (skipping numbering gaps, which are expected around multirests); an
exact content match marks both unresolved, feeding the same
suppression/coverage-caveat machinery already built tonight rather than
attempting an automatic re-read (which could just reproduce the same
hallucination). 640/640 checks (4 new, plus 2 pre-existing tests' unrealistic
"identical content across measures" fixtures fixed to vary per measure, since
they now correctly collide with the new check). Both fixes deployed.

## 2026-09-28 — Root-caused and fixed dewarp_row's curve-fit bug (real rows were still curved after "dewarping")

User pushed back on the Audiveris feature's real-world numbers (83-89%
measure resolution on the actual problem photo) and asked for a real fix,
not a lowered bar. A spike testing classical image sharpening/contrast
enhancement on the photo's worst rows showed no real improvement — and,
critically, visual inspection of the row crops during that spike revealed
`dewarp_row`'s output was STILL visibly curved on several rows, which is
what actually mattered: two rows (`row_00`, `row_01`) turned out to be
non-music content (background, title block) — expected and correct — but
several real music rows (`row_02`, `row_08`, `row_09`, `row_11`, `row_12`)
showed dramatic, uncorrected staff-line curvature after `dewarp_row` had
already run.

Root cause: `dewarp_row` picked each vertical strip's staff line by taking
the TOPMOST ink row that spans >70% of that strip's width, independently
per strip. Under severe curvature (or a sparse strip), "topmost" does not
reliably mean the same physical staff line in every strip — measured
per-strip picks on one row: `[144, 34, 93, 102, 67, 71, 125, 84, 122]`, not
a shape a physical page can bend into. Different strips were latching onto
different ink features entirely (a rehearsal-number box, a beam, page
text), so the quadratic fit was fitting noise, not the page's real
geometry.

Fix: track the SAME staff line across strips by nearest-neighbor proximity
— seed from the least-ambiguous strip, propagate outward picking each
neighbor's candidate closest to the last chosen y — plus a robust
two-round outlier-rejection refit for strips that still get hijacked.
Verified directly against the real photo: quality distribution across its
13 rows went from 9 poor/4 marginal/0 good to 5 poor/8 marginal/0 good, and
two rows that previously had NO detectable staff-line periodicity at all
now measure a real interline value. Confirmed red/green with a new
regression test (`test_analysis.py` [168]) using a real curved row fixture
(`testdata/real_photo_row_severe_curvature.png`): fails against the old
algorithm (reproduces its measured sharpness=0.179 "poor"), passes with
the fix (0.294 "marginal"). One existing test's now-stale precondition
(`[155]`) updated to match — the new algorithm is robust enough that
`dewarp_row` alone no longer reproduces the old total "undetectable"
failure a different fixture was pulled from. 634/634 checks. Deployed.
Commit `9ae8ccd`.

Also (earlier the same session): a smaller diagnostic-logging commit
(`f7c6611`) added success-path logging to the Audiveris dispatch/tie-break
path in `read_score_notes_claude` — it previously only logged on failure,
so a fully-successful (or fully-empty) Audiveris run was indistinguishable
in the logs. That's what made this investigation possible in the first
place.

## 2026-09-23 — Audiveris cross-validation, Task 5: use OMR to break genuine Claude-vs-Claude ties

`modal_worker/worker.py` `read_score_notes_claude`: when Claude's own three
independent reads disagree on a measure with no 2-of-3 majority, and the
Audiveris (OMR) reading aligned to that measure (via Task 4's
`_group_measure_numbers_by_row`/`_align_audiveris_measures`) matches exactly
one of the disagreeing candidates (via existing `_cross_source_measure_match`),
that candidate now wins instead of an arbitrary first pick, tagged
`claude_agreement[n] = "disagree_omr_broke_tie"` — which `fuse_measure_confidence`
(Task 3) already treats as resolved/high-confidence. Matching zero or multiple
candidates, or having no aligned OMR data for that measure, falls through to
today's exact prior behavior, unchanged. This is Task 5 of 6 in the Audiveris
cross-validation plan (`.superpowers/sdd/2026-09-23-audiveris-cross-validation/`)
— the task that makes the whole feature actually resolve the dominant
real-world failure mode (Claude disagreeing with itself) instead of just
detecting it. Two new tests added (`test_analysis.py` [164], [165]); full
suite 643/643 passing. Commit `a8b750825f72`.

## 2026-09-11/12 — Fixed the real "wrong music" bug (vision hallucination on dense pages), converted reference-audio to async, fixed 8 issues found in final review, deployed

### The real bug

Two more rounds of user pushback after 2026-09-10's "no bug found"
("it does not resemble any part of the song whatsoever", then "it sounds
like a clarinet and its playing real notes, just not the notes on the
sheet music at all, completely wrong") led to a rotation-corrected,
`librosa.pyin`-verified re-check that confirmed a real bug this time:
Claude's vision reads of the same dense, small-print photographed page
were genuinely inconsistent between separate calls, and showed a
hallucination signature — measures several bars apart coming back as
exact mirror images of each other, and adjacent measures byte-for-byte
identical (a plausible repeating pattern, not an accurate transcription).

### Fix: split pages into row crops before vision reading

`modal_worker/worker.py`: new `split_page_into_rows(page_bytes)` splits a
photographed page into per-system row crops using row-wise standard
deviation (local contrast), Otsu-adaptive thresholded, before handing
each row to Claude as a separate image — instead of one whole dense page.
A first attempt using a fixed brightness threshold (`< 200`) failed on
the real photo because the background wasn't uniformly near-white
(lighting/shadow); switched to contrast-based detection, which cleanly
separated content rows (~30-70 std) from gaps (~5-15 std). Applied to the
SHARED `read_score_notes_claude` function, so the main analysis pipeline
gets the same accuracy fix, not just reference-audio. Verified against
the real problematic photo: 12 clean, correctly-bounded row crops.

### Fix exposed a platform limit → async conversion

The row-split vision call (multiple images instead of one) is slow
enough to exceed Supabase Edge Functions' hard 150s wall-clock execution
limit when reference-audio generation called it synchronously. Converted
`generate-reference-audio` from sync request/response to async
spawn+webhook+poll, mirroring the main pipeline's proven
`analyze_async`/`analysis-webhook`/`job-status` pattern:
- New `takes` columns: `reference_audio_job_status`/`_job_error`/`_job_started_at`
- Worker: deleted the old synchronous `generate_reference_audio_endpoint`;
  added `generate_reference_audio_async` (thin, spawns and returns
  immediately) + `generate_reference_audio_background` (`.spawn()`-invoked,
  does the real work, POSTs to a webhook instead of returning)
- New edge function `generate-reference-audio-webhook` receives the
  worker's result and writes the DB
- `generate-reference-audio` edge function rewritten idempotent/pollable:
  cache-hit / in-flight (5-min stuck-job self-heal) / fresh-dispatch
- `useReferenceAudio.js`'s `generate()`: single fetch → poll loop (120
  attempts, 5s interval, mirrors `NewRecordingModal.jsx`'s existing pattern)

Full spec + plan + subagent-driven-development execution:
`docs/superpowers/{specs,plans}/2026-09-11-reference-audio-async.md`.

### Final whole-branch review found 8 issues — all fixed before merge

1 Critical: the `generate-reference-audio` edge function's `failed`-status
branch was an empty block that fell through to silently redispatching a
fresh paid Modal vision call on every 5-second poll, forever — the user
watched "Generating…" for the full 10-minute window and never saw the
real error. 3 Important: (a) webhook writes had no job fencing, so a late
webhook from a job superseded by the stuck-job self-heal could corrupt a
newer attempt's state — this exact race was hit live during the
deployment's own smoke test (see below); fixed by threading a
`job_token`/`jobToken` (the dispatch's own `job_started_at` timestamp)
through worker → webhook, fencing every DB write on it; (b) the frontend
poll loop had no per-attempt fault tolerance (one transient response
aborted the whole 10-minute wait) — fixed to mirror
`NewRecordingModal.jsx`'s tolerant pattern; (c) the poll loop wasn't
cancelled on a `takeId` change — could write one take's audio/timeline
into a different take's UI state after navigating away mid-generation.
4 Minor: self-heal logged "failing" but never wrote it; stale comments
naming the deleted sync endpoint; an unjustified always-on Modal
container copied from a different endpoint; dispatch only checked HTTP
status, not response body, for a spawn error.

### Deployed and live-verified

Migration applied, worker deployed, `MODAL_REFERENCE_AUDIO_URL` secret
(same name, new URL), both edge functions deployed, CI gap fixed
(`generate-reference-audio-webhook` added to `deploy-edge-functions.yml`).
Live smoke test against production hit a genuine Modal infra preemption
~70s into the first attempt — the 5-minute stuck-job self-heal correctly
detected it and auto-restarted a fresh attempt, which completed cleanly
(real signed audio URL, bpm=108 matching declared tempo, measureRange
{12,68}, 50-measure timeline). Cache-hit reload confirmed instant (~1s).
After the fix round: targeted live verification of the Critical fix by
simulating a real failure — confirmed the error surfaces correctly on
the first poll (not swallowed into another silent redispatch), the DB
state clears, and a subsequent call genuinely restarts generation rather
than looping on the same stale failure or getting permanently stuck.
Merged to `main`.

## 2026-09-10 — Investigated a fourth "wrong music" report; found no bug, found a flaw in how it was being checked

After the score_cache and SDK-pin fixes, the user reported the music was
still wrong. Manual pixel-position verification against a downloaded
score photo appeared to confirm a real bug — the first note of measure
12 rendering a full octave low. It wasn't real: the photo is measurably
rotated, and a staff-line reference measured near the clef doesn't hold
~150px further along the same row (drifts ~5-6px, more than half a
staff-line's spacing). Caught by sampling the staff-line position at
several x-offsets and finding they disagreed.

Re-verified properly: added logging of the exact note data Claude
reports, redeployed, regenerated, and checked that exact generation's
audio (confirmed by checksum, not assumed) against a real pitch tracker
(`librosa.pyin`, not hand-rolled FFT peak-picking). Every note matched
Claude's reported data, correctly transposed, note for note. That same
melodic shape also independently matches a separate Claude read of
measure 20 from a month earlier — two independent reads agreeing is real
evidence the reading is accurate.

Net finding: the reference-audio pipeline is working correctly as of
tonight's earlier fixes. No further code change made — kept the note-data
logging since it's what made real verification possible instead of
another round of guessing. See Gotchas: "a false 'octave bug' from an
uncorrected rotated photo."

## 2026-09-10 — Reference audio now reads the whole piece fresh; fixed a silent SDK regression that was breaking score reads everywhere

Built the real fix for 2026-09-09's partial-coverage bug: reference-audio
no longer trusts the shared `score_cache` table at all on a cache miss.
`generate_reference_audio_endpoint` now accepts `score_urls`, and a new
`read_score_notes_for_reference_audio` downloads the take's own score
page(s) fresh and reads them via Claude vision, hardcoding
`start_measure=1` — never any take's own played range. `score_cache` is
kept only as a fallback if the fresh read fails. Extracted the endpoint's
real logic into a plain `_generate_reference_audio` function so it's
actually unit-testable (Modal's decorators are mocked in the test
harness, which had made every Modal endpoint in this file untestable
directly until now).

**The first live test of this fix looked identical to the original bug**
— same 16-measure range, same audio. That was not the fix failing to
help; it was the fix never running. `anthropic` was pinned `>=0.30.0`
with no ceiling, and a routine image rebuild had silently resolved it to
`1.4.0` — a major version whose `.messages.stream()` no longer accepts
`temperature`, breaking `read_score_notes_claude` outright with zero
code change on this repo's side. The fresh-read call crashed, was caught,
and silently fell back to the exact same stale cached data — reproducing
the bug byte-for-byte and looking exactly like nothing had changed. Found
only by checking Modal's own function logs (`modal app logs mediant-worker
--since 10m`), which is not a step that would occur to anyone comparing
before/after JSON alone. **This broke vision-based score reading in the
main analysis pipeline too**, not just reference-audio — any take hitting
a cache miss on an image/PDF score had been silently failing to parse
notes, for however long this had been live. Pinned
`anthropic>=0.30.0,<1.0.0`, the same major-version-ceiling pattern this
file already uses for torch/torchaudio/torchcrepe.

Re-verified live against the real take that started this whole
investigation: before both fixes, `measureRange {start:20, end:35}` (16
measures, 27s); after, `measureRange {start:12, end:67}` (49 measures,
94s) — starting exactly where the photographed page's printed intro rest
ends. See Gotchas: "score_cache is shared per-image..." (updated with
this fix) and "when a fix that should obviously change the output
produces the exact same output, that is a reason to suspect the fix
never ran."

## 2026-09-09 — Reference audio played the wrong section of the piece; root-caused to a shared, partial score cache

User's second real test after the pyFluidSynth fix: "the reference isnt
playing the right song, its playing a random song that isn't the one from
the sheet music." Root-caused properly before touching anything — pulled
the actual take from the live DB, downloaded and listened to the actual
generated WAV's onset timing, and downloaded and viewed the actual
uploaded sheet-music image directly, rather than guessing from the
symptom.

The audio was not garbage: it's genuinely the Bb Clarinet 1 part of
"Procession of the Nobles" (Rimsky-Korsakov) — but only measures 20-35 of
a part that spans 1-58+, rendered and labelled as if it were the whole
piece. Cause: `score_cache` is keyed by the uploaded image's content
hash and shared by every take that reuses that exact photo. An earlier
take (2026-08-21) had played measures 20-35 specifically (confirmed in
that take's own flags — "head tilts left from m.20 through m.35"), and
the vision read that populated the cache for this image apparently
anchored on that take's own start measure and only reported that narrow
window — despite the prompt's own rule #5 explicitly warning against
exactly this ("Do NOT start counting from the student's starting
measure"). Today's take reused the same photo and inherited that stale,
partial cache untouched, since a cache hit skips any fresh vision read by
design.

**Fixed the part that's actually reference-audio's own responsibility,
not the deeper vision-pipeline issue:** `generate-reference-audio` now
derives the measure range the audio genuinely covers from its own
timeline and returns it; the UI shows "Covers m.X–Y" next to the
controls. A partial excerpt now reads as "this section of the piece", not
as unrelated content. Verified against the real live take that triggered
the report, via a real authenticated call (a magic-link token minted with
the service-role key for the user's own account, then exchanged for a
real session — not a synthetic/service-role bypass): `{"start": 20, "end":
35}`, exactly matching the diagnosis.

**Deliberately not fixed, and flagged separately:** the deeper cause —
Claude's vision read apparently not fully honoring its own anti-anchoring
instruction on this image — is a pre-existing issue in the core score
analysis pipeline (used by every take, not just reference audio), with a
much bigger blast radius and a documented history of fragile regressions
when touched carelessly (see the many Modal-worker entries in Gotchas).
Did not attempt a fix in the same pass as an unrelated feature's bug
report. See Gotchas: "`score_cache` is shared per-image and can silently
hold a PARTIAL parse, not the whole piece."

## 2026-09-09 — Reference-audio feature deployed live; caught a 13-hour production gap on the way

Completed the reference-audio feature's deploy checklist end-to-end:
applied `20260908020000_create_reference_audio.sql` (verified — `takes`
has all three new columns, `reference-audio` bucket exists with correct
RLS), deployed the Modal worker (confirmed `generate_reference_audio_endpoint`
live via direct request — real `audio_base64`/`timeline` back), set
`MODAL_REFERENCE_AUDIO_URL`, deployed `generate-reference-audio` (confirmed
live — correctly 401s a non-user token), and closed a gap found in the
process: `generate-reference-audio` was missing from
`deploy-edge-functions.yml`'s explicit per-function step list, so CI would
never have redeployed it on future changes — added.

**Found and fixed on the way, unrelated to this feature:** the declared-BPM
migration (`20260908_add_declared_bpm_to_takes.sql`) had never been applied
to production, despite `analyze-performance` having deployed code that
writes `declared_bpm` unconditionally into every `takes` insert roughly 13
hours earlier (CI deploy at `2026-09-09T00:49:40Z`). Every take submission
in that window would have hard-failed. `SELECT count(*) FROM takes WHERE
created_at > '2026-09-09T00:49:40Z'` came back 0 — no real user hit it,
since the app has no live traffic yet and the last real take predates the
broken deploy by two days. Applied the migration; verified the column now
exists. See Gotchas: "'Merged and pushed' is not 'migration applied'".

**Found and fixed the same day, from the user's own first real click:**
"Play reference" failed with `"fluidsynth() was called but pyfluidsynth is
not installed."` Root cause (confirmed against `pretty_midi` 0.2.10's own
source before fixing): `.fluidsynth()` does `import fluidsynth` internally
— that's a third, separate PyPI package (`pyFluidSynth`, ctypes bindings
to the shared library), never installed alongside the apt `fluidsynth`
binary/`fluid-soundfont-gm` soundfont and the `pretty_midi` pip package.
Added `pyFluidSynth==1.3.3`, redeployed, and verified with a real note
(not an empty score) that the response is genuine audio — peak amplitude,
93% nonzero samples — not just an error-free empty WAV. See Gotchas: "An
apt package and a pip package with overlapping names are not the same
dependency."

**Still needed:** a real browser-based smoke test of the full authenticated
flow (Task 8 Step 5) — everything above verifies the deployed pieces
respond correctly in isolation, not that the end-to-end student experience
works. Test against a multi-page score on a transposing instrument
specifically.

## 2026-09-08 — AI reference audio: hear how a piece (or a selected range) is supposed to sound

Students can generate and play an AI-synthesized reference recording of
their piece — correct notes/rhythm/timing, at their declared practice
tempo, adjustable client-side without a server round-trip — and drag-select
a measure range on the sheet-music image to isolate and hear just that
section, to compare directly against their own recording.

A new synchronous Modal endpoint (`generate_reference_audio_endpoint`, its
own distinct URL — see Gotchas "Modal URL has no path") builds MIDI from
the same note-list data the analysis pipeline already parses, renders it
via `pretty_midi`'s FluidSynth wrapper against the `fluid-soundfont-gm`
General MIDI soundfont, and returns audio + a per-measure time mapping. A
new edge function (`generate-reference-audio`) orchestrates lazy
generation, caching (once per take, forever after) via a new
`reference-audio` storage bucket and three new `takes` columns. The
frontend adds `useReferenceAudio` (playback/tempo hook) and reuses the
existing sheet-music overlay's per-measure position data for drag-to-select
range handles — no new geometry system.

Built via subagent-driven-development against
`docs/superpowers/specs/2026-09-08-reference-audio-design.md` and
`docs/superpowers/plans/2026-09-08-reference-audio.md`. Two genuine bugs in
the plan's own provided code were found and fixed during per-task review
(a rounding-precision/test-tolerance mismatch on 6/8-time-signature timing,
and a broken `setTimeout`-based pointer-listener "cleanup" that would have
made the drag handles non-functional — see the session note for detail).
The final whole-branch review then caught three Critical, cross-task-boundary
bugs no single task's scoped review could have seen:
- The edge function's `score_cache` lookup used `take.score_path` directly,
  but for multi-page scores the cache key is an *opaque* `|`-joined key
  built in `analyze-performance` — silently, permanently missing cache (and
  failing generation) for the spec's own named dominant case (multi-photo
  uploads). New Gotchas entry: "a citation that's almost the whole logic
  reads as more authoritative than one that's obviously partial."
- Reference audio played at *written* pitch with no call to the existing
  `transpose_for_instrument` — a clarinet reference played 2 semitones
  sharp of what the student is meant to compare it against. Fixed to
  transpose to sounding pitch, matching what CREPE (and the student's own
  ear) actually hears.
- `useReferenceAudio` had no cleanup tied to `takeId` changing, and
  `Analysis.jsx` never remounts across take switches — so switching takes
  and pressing Play played the *previous* take's cached audio.

Also fixed in the same pass: a drag-coordinate-frame bug adjacent to the
listener-lifecycle fix (measured against the wrapper instead of the
letterboxed `scoreImgBox`), no self-heal if a cached audio file's storage
object is deleted, a too-short cold-start timeout on the new (never-warm)
Modal endpoint, and no cap on how large a score's audio payload can get.

**Known, deliberately deferred gaps** (documented, not silently dropped):
range selection is confined to page 1 of multi-page scores (inherits an
existing limitation in the marker system this feature reuses); a take with
zero flags and no exact Gemini position data only exposes one selectable
measure in the drag-range fallback. Both flagged for a follow-up pass.

**Deploy order matters** (manual, cannot be automated from the repo):
apply `supabase/migrations/20260908020000_create_reference_audio.sql`
before redeploying `generate-reference-audio` — it queries the new `takes`
columns unconditionally. The new Modal endpoint gets its own distinct URL
(not `MODAL_WORKER_URL`) — capture it from the deploy output and set it as
the `MODAL_REFERENCE_AUDIO_URL` Supabase secret before the edge function can
work at all.

## 2026-09-08 — Declared BPM: required tempo on every submission, wired into timing analysis

Every recording submission now requires the student to declare the tempo
they intend to play at (20-300 BPM, validated client-side and server-side).
Threaded through `analyze-performance` the same way `time_sig` already is
("form wins over vision read"), into the Modal worker, where it (1) seeds
`run_beat_tracking`'s `start_bpm` — previously always a blind 120 BPM guess,
a documented source of octave-tempo errors on slow/fast pieces — and
(2) powers a new `check_tempo_vs_declared` coaching comparison (declared vs.
actually-measured tempo), independent of the existing marked-vs-measured
`check_tempo_vs_marking` comparison; both can now survive the same take.

Built via subagent-driven-development against
`docs/superpowers/specs/2026-09-08-declared-bpm-design.md` and
`docs/superpowers/plans/2026-09-08-declared-bpm.md`. Final whole-branch
review caught and fixed three real cross-task gaps no single task's review
could see on its own:
- The coaching-chat follow-up upload (`Analysis.jsx`'s `handleFileUpload`,
  a live path) never sent `declaredBpm` and would have 400'd against the
  now-required field — fixed by inheriting the parent take's `declared_bpm`.
- A dedup-collision fix from mid-implementation (letting `tempo_vs_marking`
  and `tempo_vs_declared` both survive per-measure dedup) initially widened
  behavior for unrelated global flags too (`overall` drift, global
  intonation/dynamics) even on takes with no `declared_bpm` at all — fixed
  by scoping the widened dedup key to `tempo_vs_declared` only, verified by
  a regression test that `overall` + `tempo_vs_marking` still collide
  exactly as before this branch.
- The pre-existing, previously-dead `tempo`/`safeTempo` field (feeds the
  measure timeline and the inline-fallback pipeline's prompts) now falls
  back to the declared BPM when a client doesn't send `tempo` directly,
  instead of silently staying 0 forever.

**Deploy order matters**: `supabase/migrations/20260908_add_declared_bpm_to_takes.sql`
must be applied before `analyze-performance` is redeployed — the edge
function now inserts `declared_bpm` unconditionally, so a missing column
would break every take insert, not just declared-BPM-related ones.

**Deferred, not blocking**: BPM field isn't visually distinguished from its
optional sibling fields in `NewRecordingModal` (no asterisk/styling cue);
`declaredBpm` isn't reset when the modal closes (matches existing pattern
for sibling fields, but more consequential here since the value is meant to
vary per take); placeholder text may clip in the 90px input.

## 2026-08-30 — Pushed Phase 1 + Plan A + Plan B to main; migrations applied; CI fixed

28 commits (Phase 1, Plan A, Plan B) pushed to `origin/main` for the first time,
after applying the three pending migrations (`flag_key` on `flag_annotations`,
the `analysis_evidence` table, and the non-unique index fix) directly to
production first — pushing without them would have made every teacher
annotation POST fail with a 500, since `annotate-flags` writes `flag_key`
unconditionally. Verified against the live schema before and after.

`analysis-ci.yml`'s first-ever real run on GitHub Actions failed: test `[0]`
shells out to `pyflakes` for a whole-module static check, and the install step
only pinned `numpy`. Added `pyflakes` to the install step; verified clean
(no undefined names in `worker.py`) before pushing the fix. All three CI jobs
and both deploy workflows (Modal worker, Supabase edge functions) are green.

## 2026-08-29 — Analysis accuracy, Plan B: rests, tempo vs marking, wedges

Three new detectors, closing the three blind spots identified in the launch-accuracy
design spec (Parts 3-5). Not pushed to `origin` yet — merged locally, held pending a
migration-sequencing check.

**Rests now survive the score model.** `parse_musicxml` used to drop them entirely;
`flatten_score_notes`'s existing `if not pitch: continue` guard already keeps them out
of DTW (a rest has no pitch), so keeping them was safe to add. Doing so exposed a
latent crash in `find_wrong_note_candidates`: `n.get("pitch", "")` never applied its
`""` default, because a rest's `pitch` key is present and `None` — `midi_from_name`
then called `.strip()` on `None`. Fixed to `n.get("pitch") or ""`.

**`find_rest_violations` catches playing through a written rest** — gated as strictly
as the wrong-note detector (confidence ≥65, a cents-spread cap, ≥150ms actually held,
and the onset must start >150ms past the rest's own start so a note ringing into the
rest is never mistaken for a new one). `collect_rest_windows` converts the rest's
`duration_beats` (a quarterLength) through the existing `quarter_lengths_per_beat`
helper before measuring it — a dotted-quarter rest in 6/8 is one beat, not 1.5, the
same beat/quarterLength trap the timing-duration check was fixed for earlier. Rest
violations are stamped `priority=3`, above the `priority=2` timing-fit findings
(placement/drift/duration) they compete with for the same `(measure, "timing")` dedup
slot — "you played through a written rest" is the more fundamental, rarer fault and
must survive when only one finding can.

**`check_tempo_vs_marking` compares the played tempo to the printed one**, reported as
fact rather than fault — deliberate slow practice is indistinguishable from error here,
so the wording states both numbers and judges neither. Silent inside ±15%; silent when
the marking is a tempo word ("Allegro") rather than a number, since inventing a BPM for
a word would be fabrication.

**`analyze_wedges` catches a crescendo or diminuendo that never happens.** Dynamic
wedges were never parsed at all, and the vision reader's `cresc`/`dim` per-note values
were silently discarded by `_DYNAMIC_RANK`. Both readers now populate `score["wedges"]`
(MusicXML via `DynamicWedge` spanners; vision via runs of consecutive measures sharing
one `dyn` marker). The check compares the medians of the first and second half of the
span's already-measured per-note loudness rather than fitting a slope, so one loud note
can't fake a trend.

`diagnose_coverage.py` gained six rows — one defect and one silent-on-clean-playing row
per detector; the silent rows are the ones that actually constrain the implementation.

`test_analysis.py` **283/283** (249 before), `diagnose_coverage.py` **36/36** (30
before), `test_evidence.py` 61/61 unchanged.

## 2026-08-29 — Plan A review pass: the "presented as complete" defect, found three more times inside its own fix

A whole-branch review of the work below found the same defect it exists to close,
surviving in three places inside the fix. All eight findings are closed.

**The caveat went silent exactly when nothing was read.** `assess_quality` tested
`if pages_total and pages_read and …`. `pages_read` is an int, so zero — the
value produced when the score read fails outright (oversized multi-image request,
a 429, unparseable JSON) — was treated as "unknown" and no caveat was produced at
all. The run then continued on synthesized skeleton measures and emitted flags
with nothing said. Now `pages_read is not None`. The worst coverage no longer
produces the quietest output.

**A degraded run claimed completeness and poisoned the cache.** When one
`createSignedUrl` fails, `analyze-performance` deliberately drops the whole set
and the worker falls back to page 1. `pages_total` was derived from
`score_urls`, so it evaluated to 1, and "1 of 1 pages" fired no caveat: a page-1
analysis presented as complete on exactly the run that most needed the warning.
The dispatch now sends **`score_pages_total`** as its own field (count of
uploaded paths), which the worker prefers, falling back to the old expression for
older dispatches. On that same path the page-1 parse was being written to
`score_cache` under the *multi-page* key, so every later re-analysis
short-circuited on it even once signing worked again — a durable row only a
manual delete would clear. The worker now suppresses `parsedScoreNotes` whenever
fewer pages were read than uploaded, with a comment saying why, because "don't
cache" reads as a missed optimisation.

**Gemini — the component that AUTHORS the flags — still saw page 1 only.** The
design spec asked for it; only the `get_measure_positions_gemini` half reached
the plan. So the reader could report 3 of 3 while the flag author had seen one
page. `_gemini_pipeline` now downloads every entry of `score_urls` (same fallback
rules as the reader) and `evaluate_with_gemini` inlines each page as its own
`inlineData` part, in order, with the multi-page numbering instruction added to
the prompt. The visual-only gate is unchanged — a MusicXML score is still never
inlined. Total inlined bytes are capped (12 MiB raw, ~16 MB base64); if the cap
is hit, as many whole pages as fit are sent **and** the shortfall is recorded, so
`coverage.caveats` states "the recording itself was compared against only N of M
uploaded score pages" rather than truncating silently.

**Every page inherited page 1's media type.** `score_mime` is the first uploaded
file's type; a mixed upload (JPEG photo + PNG screenshot, PDF + photos — the file
input allows all of them with `multiple`) declared every page under it. A PNG
labelled `image/jpeg` is a decode error and JPEG bytes in a `document` block is a
hard 400 — either kills the whole vision call. Each page's type now comes from
its own download's `content-type`, stripped of parameters and validated against
the accepted set, falling back to `score_mime` when absent or implausible.

**A lone multi-page PDF lost its measure positions on pages 2+.** The position
merge keyed by page index over *files*, which for one PDF is `{1: …}` only, while
the new reader prompt has Claude stamp `pg=2,3`. Those measures got no
`x_pct`/`y_pct` at all, and `Analysis.jsx` then took its exact-positions branch,
dropped them, and snapped their flags to the nearest page-1 measure. The merge
now branches on the count of **files**, not pages: one file → the single flat
position map applies to every measure (the pre-branch behaviour); several files →
each file is one page image and its coordinates only mean anything inside its own
page's frame.

**Highlights for one page were drawn over whichever page was showing.**
`layoutMeasures` in `Analysis.jsx` is now filtered to the visible page
(`lm.page == null || lm.page === currentScorePage + 1`). The null check keeps
everything analysed before this branch rendering, since those measures really
were page 1.

**Scope the boards should not overstate.** The **repeat caveat only fires for an
uploaded MusicXML/MXL score** — `has_repeats` is set only in `parse_musicxml`,
and the vision reader never emits it. The dominant upload path (photos, PDFs)
therefore produces **no repeat caveat at all**, even when the printed page plainly
contains a repeat. Markers are still drawn on page 1 only: every page is now
read, but the overlay's row/wrap geometry has only ever been exercised against
page 1, so pages 2+ stay reference-only rather than showing placements nobody has
verified.

**Verification.** `test_analysis.py` 249/249 (200 before, five new tests adding 49
checks), `diagnose_coverage.py` 30/30, `test_evidence.py` 61/61 unchanged.
`_score_pipeline` and `_gemini_pipeline` are closures nested inside
`run_full_analysis` and cannot be called from a test, so the changes that live
only inside them are held by source-level guards in the same shape as
`test_no_undefined_names` and the existing `_score_pipeline` return guard.

## 2026-08-29 — Plan A: read every uploaded score page, declare repeats instead of expanding them, tell the student what wasn't covered

Two ways the analysis pipeline was silently wrong, both now closed by making the
gap visible instead of hiding it.

**Only the first uploaded score file ever reached the pipeline.** Sheet music
uploaded as several separate files — phone photos of each page are the common
case — stored every file, but `analyze-performance` and `read_score_notes_claude`
only ever fed the first one to Claude. Pages 2+ existed only for the
Analysis-page viewer. Now the Modal payload signs and forwards every uploaded
score page (`score_urls`), `read_score_notes_claude` sends all of them to Claude
in one vision call, every parsed measure carries a `page` field, and
`score_cache` is keyed off the full joined path array instead of one path. To be
precise about what this fixes: for a single multi-page PDF **the reader path was
already correct** before this change — Claude reads every page inside a PDF
document block on its own. The bug was specific to multiple separate files, and
this is not "multi-page support" in the general sense. (The *position* half of
that same path did briefly regress for a lone multi-page PDF and was fixed in
the review pass below.)

**Repeats are now declared — not expanded.** `parse_musicxml` detects repeat
barlines and records `first_repeat_measure`. The analyser still cannot follow a
repeat (a repeated strain appears once in the note list and twice in the audio,
so alignment folds ~2x the events onto the written notes and everything after
the repeat drifts), but the student is now told: "This score contains a repeat
at measure N. Repeats are not expanded yet, so if you played it, measure numbers
after that point may be offset." Expansion is design-settled but blocked on a
real invariant — see Backlog in `AGENT_TASKS.md`.

**`assess_quality` gains a `coverage` object** naming the measure range examined
and pages read vs. uploaded, plus the two caveats above. `pages_read` is defined
as the count of distinct pages that actually produced measures, not files
downloaded — the first definition tried would have told a fully-analysed cache
hit "this analysis covers 0 of 3 uploaded score pages," a false partial-coverage
warning caught before it shipped. `Analysis.jsx` surfaces `coverage.caveats` in
the existing gold banner, ordered below the Modal-fallback check so a full Modal
run with unread pages still shows its own caveat.

**Verification.** `diagnose_coverage.py` gained the pair of rows that constrain
the caveat logic, in the file's existing behaviour-matrix style: a take whose
score reports fewer pages read than uploaded must produce a non-empty
`coverage.caveats` ("partial page coverage is declared"), and a take with every
page read and no repeat must produce `caveats == []` ("complete coverage
declares nothing"). The second is the row that actually matters — a caveat
builder that fires unconditionally would pass the first alone. `test_analysis.py`
200/200, `diagnose_coverage.py` 30/30, `test_evidence.py` 61/61.

## 2026-08-29 — Analysis accuracy Phase 1: instrumentation for measuring accuracy, baseline published unpopulated

Every flag emitted by the analysis pipeline already claimed a rule and a
measurement in the coaching prose. Nothing recorded WHICH measurement decided
WHICH flag, so a teacher rejecting a flag could not be tied back to the number
that produced it, and "is this threshold too tight?" had no evidence to
answer it with.

Phase 1 builds the **instrumentation** to answer that — durable flag identity, a
recorded evidence bundle, an offline replay harness, a scorer, and CI over the
unit suites — without changing what a student sees. It does **not** close the
measurement loop: no corpus has been read, so no precision or recall number
exists, and three of the plan's five Terminal State criteria are not yet met.
The honest per-criterion grade (two partly true, three not yet) is in
`agent_workspace/ACCURACY_BASELINE.md`; the short version is at the end of this
entry.

**Every flag now carries a `flag_key`** — `"{type}:{measure}"`, plus a `#N`
suffix on same-measure collisions — that survives re-analysis, so a teacher's
annotation stays pointed at the same logical flag even after the take is
re-scored and the flags array reorders.

**Every analysis run writes a full evidence bundle** to a new
`analysis_evidence` table: every flag's rule, its measured value, and the raw
per-note timing/dynamics/pitch data behind it, versioned and reset at the top
of `compare_and_coach_claude` so a warm Modal container can never leak one
take's evidence into the next take's bundle (caught in pre-flight review,
fixed before it shipped). `rule`/`measured` are stamped at flag creation, in
the sub-detector that actually produced them, rather than reconstructed
afterward by measure-number lookup — the reconstruction was tried first and a
review caught that it silently misattributed provenance whenever two timing
sub-issues landed on the same measure.

**`modal_worker/replay.py`** re-decides a bundle's flags under different
numeric thresholds (timing placement/drift/duration/overall, cents, dynamics
contrast) with no audio, network or API keys — milliseconds instead of a real
pipeline run. Two limits, stated plainly because they bound what Phase 2 can
use it for: it intentionally does not re-implement the detectors, so a change
to *how* something is measured still needs a real re-run; and it **filters the
flags that already shipped**, so it answers "which already-shipped flags
survive at threshold X?" rather than "what would this take have reported at
threshold X?". That means it can measure a threshold *tightening* (precision)
and **cannot measure a loosening — and therefore cannot measure recall**, which
is the direction Phase 2 most wants to move. The raw residuals to do that are
in the bundle (`timing_notes`, `events`); re-deriving flags from them is work
this harness does not do. It also raises rather than returning `[]` on a
malformed or version-0 bundle, so an errored analysis cannot be swept up as a
take that genuinely had no flags.

**`modal_worker/score_against_annotations.py`** computes precision and recall
per flag type from teacher verdicts: approve/edit → true positive, reject →
false positive, add → false negative, unlabelled excluded. Two extra columns
— `legacy_matched` (pre-`flag_key` annotations matched by array position,
trustworthy only if the take was never re-analysed since) and `disagreed`
(two teachers gave different verdicts on the same flag_key; dedup keeps the
later one and this counts how often that happened) — exist so a precision
number cannot be read as more confident than the evidence supports.

**The teacher annotation write path was found broken and fixed (Task 3b, not
in the original plan).** The scorer joins on `flag_key`, but
`TeacherDashboard.jsx` was posting only `flagIndex` — every future annotation
would have landed with `flag_key = NULL`, making the whole measurement loop
this phase exists to build compute precision over zero matched rows. Now
sends `flagKey` alongside `flagIndex`. The `annotate-flags` **conflict target
is unchanged** — still `onConflict: 'take_id,teacher_id,flag_index'` — because
targeting the key is not available: Supabase's `onConflict` takes a bare column
list and cannot express the `WHERE flag_key IS NOT NULL` predicate a partial
unique index needs as an inference target. Migration `20260829000003` therefore
dropped that unique index rather than trying to upsert against it, and the
scorer resolves the resulting duplicates by keeping the most recent row per
`flag_key`.

Note the counterpart on the Analysis page: `submitAnnotation`/`deleteAnnotation`
in `src/pages/Analysis.jsx` are dead (zero callers) and were **not** given
`flagKey`. Deleting or reviving them is its own change; it is now in the
Backlog.

**CI now runs the three worker suites plus the frontend build on every push
and PR** (new `.github/workflows/analysis-ci.yml`). That makes *unit-test*
regressions fail CI. It is **not** the plan's "no silent regression" criterion,
which is "a change that lowers precision **on the corpus** fails CI" — there is
no corpus, no scorer invocation in CI, and no gate (lint runs `|| true`). Real
and worth having, but a weaker claim than closing that criterion.

**`agent_workspace/ACCURACY_BASELINE.md` is published in its honest,
unpopulated form.** Producing real numbers requires service-role database
access this environment does not have, so no precision or recall figure
appears anywhere in the document — not even as an illustrative example. It
contains the exact harvesting query, a full explanation of how
`score_against_annotations.py` turns that query's output into numbers, the
counting rules, and an empty results table with every flag type listed and
marked not-yet-measured. It also records three limitations that bound any
future number: replay cannot measure recall (above); no threshold is stored in
the bundle, so `replay.py`'s `DEFAULT_THRESHOLDS` is a hand-maintained mirror
of `worker.py` that has drifted before; and re-analysing a take overwrites its
bundle while annotations persist by `flag_key`, so a stale reject can be
counted against a measurement that never produced it. Detecting that last one
needs a schema change (`created_at` is set on INSERT and is not refreshed by
the upsert, so it does not record when the *current* bundle was written) and is
Phase 2 work.

**The gate into Phase 2 is corpus size, not the scoring code** — the scorer and
the harvesting query are ready to run the moment there is service-role access
and enough teacher-annotated takes. That is not the same as "every tool Phase 2
needs already exists": measuring a threshold *loosening*, i.e. recall, needs a
re-derivation harness nobody has written.

**Per-criterion status against the plan's five Terminal State criteria:**
precision measured — **not yet** (no corpus); recall measured and chosen —
**not yet** (no corpus, no targets, and replay cannot measure it); every flag
traceable to measurement, rule *and threshold* — **partly** (threshold is not
recorded); everything unverifiable visibly marked — **not yet, not delivered at
all** (`evidence_class: "unverifiable"` lives only in a service-role-only JSONB
column; nothing in `src/` reads it, so nothing is visible to any user);
regression impossible to ship silently — **partly** (unit tests, not the
corpus). Full table in `ACCURACY_BASELINE.md`.

**Final whole-branch review fixes, folded in.** The `analysis_evidence` upsert
in `analysis-webhook` is now **awaited** — it was fire-and-forget in a function
with no `EdgeRuntime.waitUntil`, and it is by far the largest write there
(~300-400 KB), so the isolate could tear down mid-write and leave the table
sparse while every analysis still looked green; the `takes` update has already
committed by then, so awaiting only delays the 200 to the Modal worker.
`replay.py` gained the missing `"overall" → drift_pct` mapping (those flags were
passing a drift sweep unfiltered), matched production's strict
`spread < _DYN_MIN_DB` on `contrast` (replay used `<=`, so at exactly 3.0 dB it
kept a flag production never emitted — and sweeps land on round numbers by
construction), and now rejects malformed bundles loudly. `evidence.py` no longer
discards a legitimately stamped `rule` when the flag carries no number — the
crack "noise" variant stamps `rule="crack", measured=None` by design and was
coming out of the bundle as `rule: None`. The scorer no longer counts a
missing `action` as a distinct verdict, which could inflate `disagreed`, the
column that exists to keep the headline number honest. And `test_evidence.py`'s
`main()` now wraps each test in `try/except` like `test_analysis.py` does: one
raising test used to abort the run, masking every check after it — the same
self-blinding this phase exists to remove.

182/182 unit checks (`test_analysis.py`), 28/28 coverage behaviours
(`diagnose_coverage.py`), 61/61 evidence/scoring checks (`test_evidence.py`).
Every review round in this phase caught at least one real defect in the
plan or the implementation before it shipped — see
`.superpowers/sdd/2026-08-28-measured-analysis-accuracy/progress.md` for the
full ledger.

## 2026-08-28 — the fallback pipeline no longer ships what the main path refuses

The Modal pipeline's whole stance is *state it as fact or say nothing*: anything
it cannot corroborate is deleted before Claude is even called, and the coaching
prompt bans hedging outright. `analyze-performance` falls through to a second,
inline pipeline whenever the Modal dispatch fails — and that pipeline had the
opposite stance. It capped confidence instead of deleting, and nothing in the UI
said which one a student was reading.

**The sharp end was `runClaudeCoaching`.** It never heard or saw the recording.
It read the score, predicted likely practice risks, and wrote them into
`takes.flags` with `timestamp_start/end = 0` — then the completion email said
"Mediant found N areas to work on". Its own prompt says *"these are NOT
performance errors."* PD-005 requires every flag to carry a measure **and** a
timestamp range in the recording; a score-only guess has neither. So this was not
a confidence problem that a lower number could fix — it was content about a
performance nobody had listened to, presented as findings about that
performance.

That path no longer runs. When neither Gemini (audio+video) nor Claude vision
(frames) produces anything, the take is marked `failed` with a plain message:
*"We could not analyse this recording. Nothing was wrong with your upload —
please try again in a moment."* Traced end to end — `job-status` returns
`job_error` as `error`, and `NewRecordingModal` throws it verbatim — so the
student reads that sentence, not a generic failure.

`runClaudeCoaching` is left in the file, marked **DELIBERATELY NOT CALLED** with
the reasoning above it. Deleting it outright was the other option; leaving it
undocumented was not, because an uncalled, well-commented function that reads as
architecture is exactly the trap already recorded twice in the Gotchas file.

**The surviving fallbacks are now visible.** `Analysis.jsx` renders a gold
"Reduced" / "Video only" banner whenever `analysis_backend` does not start with
`modal`, distinguishing "analysed by listening alone, no cent-level intonation or
note-by-note timing" from "audio could not be processed, frames only". The data
was already there: the backend has been writing `analysis_quality` with trust,
evidence and limitations all along, and the frontend read it into a variable it
never rendered. Banner reuses the existing `.demoBanner` structure and the gold
token — cautionary, not error-red, which stays reserved for flags per
DESIGN_RULES.

Build passes; lint on `Analysis.jsx` goes 60 → 59 errors (all pre-existing dead
variables, one of which this change consumed). `worker.py` untouched — 174/174
unit checks and 28/28 coverage behaviours still pass.

## 2026-08-23 (accuracy, part 2) — the rest of the backlog

**Rhythm corroboration, resolved.** The previous attempt was abandoned because an
isolating probe contradicted a bisect. The contradiction was in the
instrumentation: `diagnose_coverage.py` calls `compare_and_coach_claude` ~24
times and 13 of those runs legitimately have all-zero residuals — the probe had
sampled the wrong invocation. The real profile of the swung bar is
`[0, 75, 0, 75]`.

That number settles the design. A bar's median deviation is 37.5 ms there, below
any defensible floor — but "the eighths are uneven" IS alternating displacement,
so the median is the wrong statistic for it. Corroboration now takes the larger
of the bar's median deviation (for "this bar is behind the beat") and its
note-to-note roughness (for "this bar is uneven"), both against a tempo-scaled
floor of 70 ms / 12% of a beat — above the pipeline's own onset noise, where 55 ms
sat. A 75 ms swing confirms; a 20 ms jitter does not. Both directions are pinned
by test.

**`midi_from_name` distance vs the note it names.** `dist` was the minimum over
the whole measure's pitch set while `expected` was the DTW-matched note, so flags
printed arithmetic a student can check and find wrong — "detected G#4, score has
D4 (5 semitones away)"; it is 6. Gate on the set, report against the named note.

**Articulation.** Only `el.articulations[0]` was read and only three classes
recognised, so accent+staccato reported "accent" and lost the staccato — the
duration check then judged a deliberately short note against its full value. All
articulations are now joined from music21's own class names. The exemption list
also tested for "marcato"/"wedge"/"portato", which that parser could never emit:
three dead strings that read as coverage.

**Part selection.** `parse_musicxml` took the first part with notes. On a full
score or piano+solo PDF the entire comparison could run against another player's
line with nothing in the output to explain it. It now matches the student's
declared instrument against part names and instrument labels, warns loudly when
several parts exist and none match, and falls back to the old behaviour.

**Release detection.** The walk stopped at the first bad CREPE frame, so any
mid-note confidence dip — vibrato, a slur, a scoop, a bow change — truncated
`held_sec` and biased the duration ratio toward "you clipped this short". It now
tolerates a brief interruption (2 frames / 80 ms) and stops only on a sustained
one.

**Drift reference.** Fitted from the opening ~8 notes, with a sound musical
rationale (rushing means departing from the tempo you set). But a rubato or
fermata'd opening made that reference meaningless and then flagged the entire
rest of the piece at a 7% threshold. The opening is now checked for coherence
with the same roughness statistic as the main fit, falling back to the piece-wide
fit when the opening is not a tempo at all.

**Ambiguous instrument names.** The profile list offers a plain "Saxophone",
which resolved to -9 — alto. A tenor player (-14) choosing it got a 5-semitone
error on every note: a whole score of wrong-note flags on correct playing. The
bare entry is removed so `declared` is None and the measured offset is used,
which is right far more often than a guess between four instruments a fifth
apart.

**Dead code deleted** — `build_gemini_block`, `_cross_check_gemini_tier_b`,
`_group_similar_flags`, `_UNCONFIRMED_MULT` and the unreachable
grouped/occurrences branch of `_flag_penalty`. 108 net lines. These were the
best-commented description of tier gating in the file while having no callers,
and had already produced one confidently wrong account of how the pipeline works.

**Dropped findings are now recorded.** The confirmed-only filter deleted every
`confirmed=False` row before anything was written, which made the standing plan
to tune corroboration thresholds from accumulated data impossible by
construction — the query could only ever return 100% confirmed. They now go to
`pipeline_debug`. Not shown to the student.

**Repeats: detected, not expanded.** A repeated strain appears once in the note
list but twice in the audio, so DTW folds ~2x the events onto the written notes
and everything after the repeat is offset. Expanding is viable — verified that
music21's `expandRepeats()` preserves printed measure numbers (1,2,3,4 with a
repeat over 1-2 becomes 1,2,1,2,3,4) — but a measure number then appears twice at
different times, which the measure timeline and Loop windows assume cannot
happen. Detected and warned rather than silently producing confident nonsense;
full expansion is in Backlog with the design recorded.

**Test fixtures gained accidentals.** Every fixture pitch was a natural, which is
why a parser destroying every flat passed 121/121 for months. There is now a
flat-key score in music21's own "-" spelling exercised end to end: parse, DTW
labelling, no false wrong notes, and a real wrong note still caught.

Deliberately NOT changed: the placement 2-note tempo-sanity bypass and the
`_spread` admission rule. Both are threshold judgements, not unambiguous defects,
and adjusting them without real-take data is how the first two attempts at the
rhythm gate went wrong.

171/171 unit checks, 28/28 coverage behaviours. Every fix red-green verified.

## 2026-08-23 (accuracy) — flats parsed as negative octaves, and five more

Three reported symptoms — phantom rests, wrong-note false positives, bad
dragging/timing flags — investigated to root cause before any fix. They were not
three bugs.

**1. `midi_from_name` mis-parsed every flat in every MusicXML score.** music21
writes a flat as `-`, so B♭4 is the string `"B-4"`. The pattern was
`([#b♯♭]?)(-?\d+)` — `-` is not in that accidental set, so the accidental matched
EMPTY and `(-?\d+)` swallowed `-4` as the octave. `midi_from_name("B-4")`
returned **-25** for a note whose real MIDI is 70.

Confirmed against real music21 9.1.0. In flat-key repertoire — most clarinet
writing — that is most of the score. Those values sit in the DTW cost matrix, so
a real note scores ~86 against them and alignment warps *around* every flat note:
wrong measure labels (→ wrong notes), holes in the beat axis (→ phantom rests),
and meaningless residuals (→ bad timing). One defect, all three symptoms.

Invisible in output because `midi_to_scientific(-25)` renders as `"A-4"`, which
reads as A-flat. Zero test coverage: music21 is stubbed and every fixture pitch
was a natural. Accidentals now parse as a run, so `"F##4"`/`"C--4"` work too —
they previously returned `None` and were dropped from the expectation set, which
alone let a correctly-played double-accidental note be reported wrong.

**2. The placement "median" was not a median.** `sv[len(sv)//2]` takes the UPPER
element on even-length lists, and the rule admits as few as two notes — so a
2-note bar returned `max(v1, v2)`, precisely the single worst onset the "two
notes must agree" guard exists to exclude. Asymmetric, and visible to the user:
`[40,120]` flagged late (true median 80, under threshold) while `[-100,-120]` did
not flag early (true median -110, over it). Over-reports dragging, under-reports
rushing. New `median()` helper applied wherever a small even sample moves a
user-visible threshold — placement, dynamics contrast (`_DYN_MIN_NOTES = 4`), and
the squeak flatness baseline.

**3. Squeaks reached the wrong-note detector.** Regression from 2026-08-22: once
clarinet register-break events stopped being deleted, an event kept on TIMBRE
alone can still be confidently tracked and stable in pitch, clearing every
wrong-note gate. It then looks exactly like a deliberate note a 12th up. Now
skipped there; cracks are reported by the crack detector, which is what it is for.

**4. Gemini wrong-note claims were confirmed by crack evidence.** The union
introduced on 2026-08-22 was too loose: crack evidence says a note broke and says
nothing about which pitch was played, so any brief airy note in measure N
confirmed "you played F instead of E in measure N" — surfaced as Gemini's
unverified prose at confidence 92. A pitch claim now needs pitch evidence.
Cracks are not lost: `find_crack_candidates` emits its own confirmed flag for the
same measure carrying CREPE's evidence, and wins the dedup.

**5. The phantom rest.** `rest_beats = gap_beats - written_beats` was rendered as
"plus the N-beat rest after it". But `parse_musicxml` discards rests deliberately
("False rest detection creates bad coaching"), so nothing has rest data — the gap
is only "distance to the next note we could READ", equally produced by a vision
reader returning `"p": null`, a skipped measure (its prompt says numbering gaps
"are correct and expected"), or a metre mismatch. In a passage with no rests, any
dropped note manufactured one. Field renamed `gap_after_beats`, kept as a
diagnostic, never stated. The coach prompt also gains an explicit ban on
introducing notation not present in `observed` — it had none, and "release it on
the following beat" is idiomatically paraphrased as "you ran into the rest".

**6. A goodness-of-fit gate on the tempo fit.** The only validation was "is the
slope between 20 and 500 BPM"; a fit with 400 ms of scatter emitted
`confirmed=True` timing flags as readily as a clean one. The gate measures
note-to-note ROUGHNESS, not spread — the first draft used spread and broke the
"note held past its value" test, because a player who holds one note long
displaces everything after it, so half the piece sits off the line legitimately.
A coherent displacement is a step (one big jump, small median); a grid that does
not describe the performance is rough everywhere.

**Not shipped — fix 7, the 55 ms rhythm corroboration.** Gemini rhythm claims are
corroborated by any single note over 55 ms of raw residual, which is below this
pipeline's own onset noise (23 ms grid, 50 ms dedupe, synthetic probes every
350 ms) and reads un-de-trended residuals whose anchor makes the first note's
error a global constant. Three attempts at a better statistic each broke the
coverage matrix in a way the evidence did not predict, and the isolating probe
contradicted the bisect. **Reverted rather than shipped half-understood** — see
Backlog. The threshold is still too low; the replacement needs a real take.

151/151 unit checks (2 new suites), 28/28 coverage behaviours.

## 2026-08-23 (dynamics) — loudness measured the attack, not the note

Every note's loudness and timbre were measured over a **fixed 100 ms window
starting at the onset**. For a half note held two seconds, that described the
first twentieth of it — the attack transient, not the note.

The consequence was specific and bad: **articulation was inside the dynamics
measurement.** `analyze_dynamics_vs_score` compares the median dB of notes under
each marked dynamic level and flags a spread under 3 dB as "no contrast". A
hard-tongued note marked *p* can out-peak a gently slurred note marked *f*, so
two passages played at plainly different volumes could be reported as having no
contrast — or as inverted. The attack says how a note was STARTED; the body says
how loud it was PLAYED.

`note_body_window()` now returns the sustained span: attack trimmed (30 ms),
capped at 500 ms, taken from the middle of the note for the same reason
`measure_note_pitch` uses the middle 60%, and never allowed to run into the next
onset. Release detection moved above the measurement block so `sound_end` is
known when the window is chosen.

**Event selection is deliberately unchanged.** The breath-noise gate still reads
the original 100 ms attack window, because its 0.012 threshold is tuned against
that window and it decides which events *exist*. Improving how a kept note is
measured is a different change from changing which notes are kept, and mixing
them would have made a regression impossible to attribute.

Also fixed while testing: a note starting within ~30 ms of the end of the buffer
produced a **one-sample** window — a garbage dB value feeding straight into the
dynamics comparison. The window now slides backwards to keep a usable length.
The last note of a take is exactly where this would have hit.

`torch`, `torchaudio` and `torchcrepe` gain major-version ceilings. They were the
only unpinned audio deps and they are the ones running pitch tracking, while
numpy is held `<2.0` — a future torch requiring numpy 2.x would have broken the
image build with nothing in the source to blame. The ceilings exclude no current
release.

142/142 unit checks (11 new), 28/28 coverage behaviours. The new test builds two
synthetic notes — loud attack/quiet body vs quiet attack/loud body — and asserts
that the old window ranks them **backwards** while the body window ranks them
correctly, so the defect itself is pinned, not just the fix.

**Not covered by tests:** the change inside `run_pitch_tracking` needs real audio
to exercise end-to-end. `note_body_window` is tested directly.

## 2026-08-22 (timbre) — the pipeline can finally hear tone, and clarinet squeaks exist again

The worker had **no spectral analysis of any kind**. Every `librosa` call was
load / resample / onset_detect / beat_track / duration / frames_to_time; the
only non-pitch acoustic quantity computed anywhere was scalar RMS. Squeaks were
therefore inferred purely from pitch geometry — "did it leap up briefly and come
back" — which cannot separate a squeak from a written leap that happens to be
short.

Three defects, each below the one above it:

1. **Clarinet squeaks were deleted before any detector saw them.** CREPE can
   track the 3rd harmonic instead of the fundamental, so `run_pitch_tracking`
   discarded any clarinet event a 12th (±2 semitones) above a neighbour within
   400ms. A register-break squeak has *exactly that* pitch signature — it is
   what breaking to the clarion register is. On the one instrument where cracks
   matter most, the most common mistake was suppressed as noise. Suppression now
   consults timbre: brief + unstable + noisy is kept and tagged `squeak_suspect`;
   sustained, stable and tonal is still discarded as a harmonic artifact.

2. **Crack-vs-wrong-note routing was substring-matching Gemini's prose** for
   nine keywords. Survival of a true finding depended on the LLM's word choice:
   "the tone splinters on the high F" matched nothing, was sent to the wrong-note
   detector, failed there and was deleted — while "breaks the phrase" matched
   `"break"` and sent a genuine wrong note to the crack detector. Gemini is only
   claiming *something went wrong with the notes here*, so that claim is now
   confirmed against **both** detectors.

3. **The crack detector read no timbre**, though `db`, `confidence` and
   `cents_spread` were already on every event it iterated.

Events now carry `centroid_hz`, `flatness` and `centroid_ratio` (brightness
relative to the note's own fundamental, so the number is comparable across
registers). `find_crack_candidates` gains a second signature that needs no pitch
jump at all — an airy, noise-like burst where a tone should be, which no
pitch-based test can see.

`looks_like_squeak` returns **None** when timbre is unmeasurable, never False.
Collapsing unknown into False is how a missing field silently disables a
detector — the same failure that once turned off the wrong-note detector via an
absent `end_sec`. Where timbre cannot be measured, the geometric test still
stands alone, and a test asserts it.

131/131 unit checks (10 new), 28/28 coverage behaviours.

**Not covered by tests:** the clarinet suppression change is inside
`run_pitch_tracking` and needs real audio to exercise end-to-end. Its decision
function is tested; its integration is not.

## 2026-08-21 (fragility) — the evidence bail-out is gone, not just patched

Last commit added cracks and dynamics to `compare_and_coach_claude`'s early
"do we have any evidence?" return. That fixed the instance and left the cause:
a hand-written list of evidence sources that every future detector would have to
be remembered in, with silent deletion of a whole category as the penalty for
forgetting.

**The bail-out is removed entirely.** The authoritative check is `if not
canonical:` further down, which runs *after* every section has had its say — it
asks what was actually found rather than what someone remembered to list.
Nothing between the two points costs an API call, so the short-circuit bought
nothing. `crepe_has_data` and `has_gemini_data` are deleted with it so there is
no scaffolding left to wire a new short-circuit onto.

`diagnose_coverage.py` gains an **ALONE** block: each evidence source is
exercised in isolation with every other source clean, so a re-introduced
short-circuit fails loudly there instead of silently deleting a category.
27/27 behaviours, 121/121 unit checks.

## 2026-08-21 (dynamics) — the last uncorroborated category is closed

Dynamics was believed on Gemini's word because nothing could check it. Three
things were missing, not one:

1. **Raw loudness was thrown away.** Events kept only a three-way bucket
   (loud/medium/soft) — a player with no range and a player with full range
   produce the same string. Events now carry `db` (dBFS).
2. **The score had no markings.** `parse_musicxml` hard-coded every note's
   `dynamic` to `None`. It now reads `m21.dynamics.Dynamic` and carries the
   prevailing marking forward, since a `p` applies until the next marking rather
   than only to the note beneath it.
3. **Nothing compared them.** `analyze_dynamics_vs_score` checks the two
   checkable things: **contrast** (marked levels coming out at the same volume,
   <3dB apart) and **inverted** (a louder marking played softer than a quieter
   one).

Deliberately relative — absolute dBFS depends on mic distance and gain, so only
differences within one take mean anything. It needs ≥4 notes at each of ≥2
distinct markings before saying anything. Gemini's dynamics claims are now gated
on it, **but only when the score carries markings**: with none, we cannot
contradict Gemini, so demanding corroboration would delete real observations.

**The bug that hid it, and will hide the next detector too.** The early bail-out
in `compare_and_coach_claude` lists its evidence sources by hand. Cracks and
dynamics were both missing from it, so a take whose *only* problem was one of
them returned nothing — the function exited before the section that would have
reported it. Neither showed up in unit tests; only the end-to-end coverage
matrix caught it. Every new detector must be added there.

121/121 unit checks, 21/21 coverage behaviours.

## 2026-08-21 (audit) — Coverage diagnostic, and four bugs it found

Added `modal_worker/diagnose_coverage.py`: it drives the real pipeline with
synthetic performances containing one deliberate defect each and prints a
matrix of what actually comes out. Now 18/18.

**Why these bugs existed at all:** unconfirmed Tier B issues are *deleted, not
hedged*. So whatever gates a category decides whether that category exists.
Every gap below was a gate problem, not a detector problem.

**1. Squeaks were undetectable.** `wrong_notes_cracks` holds two different
phenomena, and both were gated on `find_wrong_note_candidates` — which was
hardened to require ≥65 confidence, ≥80ms and a stable pitch, i.e. precisely
what a squeak is not. Every crack Gemini reported was silently dropped. New
`find_crack_candidates` detects the real signature: pitch leaping ≥7 semitones
above the surrounding line, briefly (≤280ms), then returning. It reads
neighbouring notes rather than the score, so it survives a failed score read.
The Tier B gate now picks its corroborator from the wording.

**2. Gemini's rhythm observations were dropped.** They were corroborated only by
measures that already produced a full timing flag, but CREPE's timing findings
are deliberately conservative — audible unevenness under those thresholds had
nothing to confirm it. Now corroborated against raw note residuals ≥55ms.

**3. Intonation died when the score read failed.** Requiring a DTW match is right
when there is one, but when the read fails *no* event has a match, so the
requirement deleted intonation entirely — a take 34¢ flat throughout reported
nothing. Now falls back to judging tuning without naming the note.

**4. A crash on the no-score path.** `timing_report` is `None` when score-DTW
never ran, and the new corroboration code called `.get` on it. Found only by
exercising that path on purpose.

**Known gap, by design:** dynamics has no objective corroboration. Events carry
RMS-derived loudness but nothing compares it to the score's markings, so
dynamics stays Tier A. That is the obvious next detector.

121/121 unit checks, 18/18 coverage behaviours.

## 2026-08-21 (second pass) — Hold length, pitch, lateness and wording

**Note duration now measures the hold.** Nothing in the pipeline knew when a note
*stopped*: `end_sec` is the next onset, so "held too long/short" was inferred
from note spacing. `run_pitch_tracking` now walks CREPE forward from each onset
while the frame stays voiced and stays within a semitone of the note's centre;
the first frame that fails is the release (`sound_end` / `held_sec`).

What each direction can be measured from, which constrains the design:
- **Too short** is measurable *only* from the hold — a note released early while
  the next arrives on time is invisible in note spacing.
- **Too long** cannot be sounded past the next attack on a monophonic
  instrument; over-holding displaces the *next note later*, so it shows in the
  gap. A test modelling it as "sounds past the next on-time note" described
  something a clarinet cannot do — the test was wrong, not the code.

The hold is therefore trusted both ways, the gap only for "too long", and the
hold is clamped to the next attack. **Staccato** is carried through from the
score and never reported as clipped.

**Pitch.** Intonation now only judges notes that are DTW-matched (so the note can
be named) and lasted ≥120ms — a passing sixteenth is mostly attack transient, and
an unmatched event cannot be tied to a written note. The flag names the note.

**Downbeat lateness.** A fixed 110ms is a ninth of a beat at 60bpm and over a
third at 200bpm. The threshold is now `max(110ms, 16% of a beat)`, and a measure
needs **two** agreeing notes with a tight spread, so one mis-matched onset cannot
produce a downbeat flag.

**Wording.** Gemini counts notes by eye — "a reed crack on the first note" when
it was the third. The ordinal is now derived from the verified timestamp and the
DTW match and rewritten, when a note is identifiable within 1s.

Every fix is paired with a test that it did not simply mute the finding.
121/121.

## 2026-08-21 — The duration check now understands note values

Two bugs, both of which flagged correct playing as wrong. The duration finding
compared the inter-onset gap against the note's written length.

**1. Rests were invisible.** `parse_musicxml` drops rests, so a quarter followed
by a quarter rest left a 2-beat gap against a 1-beat value — reported as "held
about 2x its written length" on a perfectly played bar. Any piece with rests
produced these. It now compares against the score's own **beat gap**
(`next.abs_beat - this.abs_beat`), which already accounts for the rest because
`abs_beat` comes from the measure number and the beat within it.

**2. Beats and quarterLengths were mixed.** `beat`/`abs_beat` are in the time
signature's notated beat; `duration_beats` is a music21 quarterLength. They agree
only when the beat is a quarter, and `spb` is seconds per notated beat:

| Metre | Beat | ql/beat | Old behaviour |
|---|---|---|---|
| 4/4, 3/4 | quarter | 1.0 | correct by luck |
| 6/8, 9/8, 12/8 | dotted quarter | 1.5 | every note ~33% "too short" |
| 2/2 | half | 2.0 | every note 2× "too long" |

`quarter_lengths_per_beat()` now converts written values into notated beats.
Tests assert `beats_per_measure × ql_per_beat` equals the measure's total length
in every metre, so the two helpers cannot drift apart.

**The feedback names the value.** `note_value_name()` maps quarterLengths to
"dotted half note", "eighth note" and so on, so a flag reads *"the half note
(F♯4) on beat 3 is written for 2 beats but got 2.6 — 300 ms too long"*. That is
checkable against the page; "held 1.3× its written length" was not. Unrecognised
values name nothing rather than guessing.

**Guard:** a note written *longer* than the gap before the next note is a tie, a
second voice, or a parse slip — skipped rather than judged.

`test_analysis.py` [22] and [23] cover rests, 6/8, 2/2, value naming and metre
conversion, plus **a note genuinely given too much time still being flagged**.
112/112.

## 2026-08-20 — The first note played is the downbeat

The pause before playing was being reported as a late downbeat. In
unaccompanied playing there is no external clock: the grid starts when the
player starts, so a soloist cannot be late to their own opening.

**Why it happened.** `analyze_timing_vs_score()` fits a line through every
matched onset and calls a measure late above a 110ms median residual. Run-up
onsets — settling, a breath, a key click — were entering that fit (DTW matches
whatever it can), dragging the intercept earlier so the real first note measured
as late. The intercept was also free, so least squares had no reason to put the
line through the opening note.

**Now:**
- **Run-up discarded.** Music starts at the first matched onset with two more
  inside the next two seconds — a phrase arrives in a cluster, a knock does not.
- **Grid anchored on the first note played.** The fitted slope (the tempo the
  playing establishes) is kept, but the line is slid to pass exactly through the
  first matched onset, so its residual is zero by construction.
- **The first played measure is never flagged late.** It is the reference.
- **Cross-referenced with the note comparison**, as asked: the anchor is the
  earliest note *of the piece* the player actually played, taken from the
  DTW-matched pair ordered on the score's own beat axis — so pickups and entries
  after a rest work, since `abs_beat` encodes where in the bar the note sits. The
  measure timeline's `music_t0` now uses the first *matched* note as well.

**Two traps caught by tests:**
- Anchoring makes residuals trend, so a gradual slowdown would have flagged
  every later measure as late. Placement is now judged against the median
  residual — "this bar sits off relative to the rest" — while drift keeps
  reporting the tempo change. Without it the fix trades one false flag for many.
- Being DTW-matched is not proof of being music: a click 2.4s before the entry
  got matched to a score note and opened the piece there. The density
  requirement has to apply to matched notes too.

`test_analysis.py` [20] and [21] cover the clean-take-after-a-pause case, the
stray-click case, **a genuinely late measure mid-piece still being flagged**, and
no Loop window opening before the first matched note. 87/87.

## 2026-08-20 — Home rebuilt to the new design (no hero, sidebar, no top bar)

The user supplied a **different** design, saved as
`agent_workspace/reference/home-v2-2026-08-20.jpeg`. It is not a revision of the
previous one — the whole hero is gone.

**Removed:** the greeting, the "Let's level up your music" headline and squiggle,
both CTAs, the green blob, the mascot, the floating notes and sparkles, and the
decorative wash. The page now opens straight onto the cards.

**Added, on `/home` only:** a permanently open 232px rail — logo, five nav items
(Home / Sessions / Progress / Library / Insights) with icon tiles and a pale
green active pill, a "Tip of the day" card carrying the mascot, and a profile
row — and **no top bar**. Every other route keeps the 72px hover rail and the
bar, so nothing else in the app is restyled.

**Measured, not guessed.** Row 1 and row 2 use *different* column splits in the
design — 595 / 302 / 436 and 836 / 510 within the same 1368px band — so they are
two grid containers rather than one grid with spans. Every colour was sampled:
page `#FDFAF5`, card `#FEFDFB`, dark card `#034A3C`, lavender `#F3E8F9`, ring arc
`#49B79A`, bars `#00A172`, and the chip and score pill tints.

Recent sessions now lists **four** takes, as the design shows.

**Two deviations, both flagged rather than silently invented:** the design's
*Library* and *Insights* have no page of their own, so they point at the nearest
existing route (`/sessions`, `/reports`) instead of being dead links.

## 2026-08-18 (sixth pass) — Home content measured against the reference

Stopped eyeballing the layout and measured it. Anchored on features the mockup
makes findable — the dark "Most improved" card, the coral CTA, and the strong
vertical edges at x=220/782/1073 — then compared every block numerically against
the running page.

| Block | Reference | Was | Now |
|---|---|---|---|
| Middle card width | 289 | 340 | 290 |
| Progress card width | ~479 | 466 | 483 |
| Progress card height | ~241 | 309 | 265 |
| CTA height | 63 | 56 | 62 |

The grid columns are now `1.20 / 0.72 / 1.10`, matching the reference's measured
479 / 289 / 439 within its 1246px content band. Card padding, ring diameter,
metric spacing, sparkline height and the hero's vertical rhythm were all trimmed
— the cards had been running ~28% taller than the design.

**Two differences remain, both in shared AppShell chrome rather than Home:** the
design shows a 220px labelled sidebar (Home/Sessions/Progress/Library/Insights,
tip card, profile) where the app has a 72px hover rail, and it has **no top bar**
where the app has a 56px one. Those are the same components the sidebar work was
reverted from, so they are left alone pending a call on whether to change them
app-wide.

## 2026-08-18 (fifth pass) — Mascot rebuilt with the image-to-svg skill

Installed `image-to-svg` (shhac/skills) plus the toolchain it needs —
ImageMagick 7, librsvg, xmllint, and vtracer in a shared skill venv — and used
its workflow on the mascot: crop at 4×, posterise, auto-trace, rebuild each
feature, then **render → diff → iterate**.

**Auto-tracing revealed construction the eye had missed**, notably that the two
arms are *different*: a thumbs-up on the left and a dark crescent arm on the
right. Both had been drawn as matching limbs. It also confirmed the pear body
and the large angled ear cups with pale inner pads.

**The measurement trap, which cost two iterations:** the RMSE would not move —
0.408 → 0.402 across a full rebuild. The fault was the comparison, not the SVG.
A cut-out mascot was being diffed against a flat background, so the score was
dominated by background pixels. Compositing the render onto the reference's own
backdrop and diffing against the untouched original made it meaningful at once:
**0.402 → 0.108 → 0.096**, converging under the skill's 0.15 target. *If a diff
score refuses to move while the image visibly changes, suspect the harness
before the artwork.*

**What the tracer could not do:** isolate the character. The mascot's body and
the blob behind it are nearly the same colour, so no colour mask separates them
and vtracer traced them as one region — a property of the source image, not a
tool gap. The final mascot is therefore traced-*informed* but hand-built, and
verified by diff rather than by eye.

Also fixed: the headband was invisible because it was drawn behind the body with
its apex below the crown. The viewBox now carries headroom above y=0 so it arcs
over the head as the reference shows.

## 2026-08-18 (fourth pass) — Asset shapes traced from the reference

The shapes were still wrong, because they were drawn by eye from a full-page
view where the mascot is 200px inside a 1672px image. Two fixes, plus a tool so
this does not recur.

**`agent_workspace/trace_asset.py`** — masks a flat-coloured region of a
reference image, walks its boundary, simplifies (RDP) and smooths into cubic
béziers. The hero blob is now the reference's actual silhouette: hand-drawing it
had produced an ellipse and lost the deep concave sweep along the bottom-left,
which is the shape's entire character.

**The mascot was redrawn from a 4× crop.** At that magnification it is plainly
not what was implemented: a pear body (narrow crown, broad base), large angled
oval ear cups with a lighter inner face, closed content eyes, an **open mouth
with a tongue**, soft cheeks, a thumbs-up and an arm sweeping down the right. It
had been a circle with a thin band and small rectangular cups. Proportions were
then measured against the reference — the first redraw was ~30% oversized, which
made the ear cups dominate.

**Three traps worth recording:**
- **RDP collapses a closed contour.** First and last vertices coincide, so the
  baseline has zero length and every distance measures ~0 — the ring simplified
  to one point. Split at the vertex farthest from the start, simplify each half
  as an open polyline, rejoin.
- **Segmentation needs two axes.** Mascot and blob share a hue; saturation alone
  selected both. Body is darker *and* more saturated.
- **Always render the mask.** The first blob trace used light morphological
  closing, a sparkle broke the silhouette, and the walk traced a visible spike
  through the notch.

Tracing works for flat shapes on contrasting ground. It could **not** separate
the mascot from the blob's gradient, so that one is a hand redraw guided by the
zoom — an interpretation, not a reproduction. For exact fidelity the right input
is a vector export of the assets, not a screenshot.

Method written up in the vault: *Working from a design mockup — the accurate
workflow*.

## 2026-08-18 (third pass) — Home matched against the actual reference file

**Sidebar reverted.** The 232px Home rail is gone; every route is back to the
72px hover rail it had before.

**The real change: the reference image is now a file on disk.** Pasted images are
visible to the agent in-conversation but are not files, so they cannot be
colour-picked or measured — which is why the first two passes guessed the palette
and got it wrong. `agent_workspace/extract_pasted_images.py` recovers them from
the session transcript, and the mockup now lives at
`agent_workspace/reference/home-redesign-2026-08.jpeg`.

Sampling it changed real decisions:

| Element | Guessed | Sampled |
|---|---|---|
| "Up next" card | `#EAE4F8` (purple) | `#F1EAF6` (pale mauve) |
| Dark card | `#2E6349` (olive) | `#1D5C51` (teal) |
| Hero blob | `#6FB295` (saturated) | `#85B5A5` (muted sage) |
| Page background | `#F5F0E8` | `#FCF9F4` |
| Bar/ring track | green tint | `#F1EAE1` warm cream |

Structural corrections that only became visible by cropping and zooming the
reference:
- **All three progress bars are the same green.** I had invented a
  green/gold/coral gradient per row.
- **The streak icon is lavender, not coral**, and the flame sits at the end of
  the bar rather than beside the value.
- **Values are split**: bold achieved number, muted target — "**18** / 25".
- **Chip icons sit beside the text**, not above it, and the leading chip gets a
  solid coral fill while the rest stay tinted.
- The "Up next" heading is near-black, not purple; the clipboard is a character
  with a face and motion ticks, sized to sit inside the card.

"Most improved" now computes its delta over the **current calendar month**, so
the reference's short "+N points this month" wording is actually true. The
sparkline still shows the last 8 takes regardless of date — two different
windows, kept deliberately separate.

## 2026-08-18 (second pass) — Home screen: sidebar + decorative layer

First pass shipped the layout but not the things that actually make the mockup
look like the mockup. Two gaps, both mine:

**The sidebar.** I had scoped it out as "shared, therefore not a home-screen
change". Wrong call — it is the largest thing on screen. `/home` now renders the
rail expanded at 232px with labels, icon tiles, a green active pill, a "Tip of
the day" card with the mascot, and a profile row. Gated on `isHome`, so every
other route keeps the 72px hover rail and this cannot restyle the app.

**The decorative layer** — a warm radial wash top-right, a dot field bottom-left,
hand-drawn ticks by the CTA, floating music notes, sparkles, and the sun/mint
shapes tucked behind the blob's lower-left edge. Notes and sparkles drift on
different cycles so they never pulse in lockstep. The whole layer is
`aria-hidden` and `pointer-events: none`, and is hidden below 760px where it
would land on top of text rather than beside it. The hero blob was also redrawn
asymmetric — the first path was effectively an ellipse and read as a stock shape.

Chip icons are now coloured **by issue type** (intonation coral, rhythm blue,
dynamics green, articulation purple) with the frequency pill keeping its own
scale. Keying both to frequency had made three of four chips identical coral.

**Two CSS bugs worth remembering:**
- `radial-gradient(circle at 40% 45%, …)` defaults to `farthest-corner` sizing,
  so with an off-centre origin the paint was still part-opaque when it reached
  the near box edge — the browser cut it there and left a hard vertical seam down
  the page. `circle closest-side at 50% 50%` guarantees transparency by every
  edge. Found by cropping the corner, not by reading the code.
- The rail's collapsed state hides labels with `max-width: 0`, so setting
  `opacity: 1` alone left the Record CTA as a bare icon. Both properties must be
  released.

**Known deviation:** nav labels stay Overview / Analysis / Sessions / Reports.
The mockup shows Home / Sessions / Progress / Library / Insights; those last two
are not real routes, and inventing dead links would be worse than the mismatch.

## 2026-08-18 — New Home screen (design exploration, shipped as final)

`/home` rebuilt from the user's mockup: sage green + lavender palette, serif
display headline with a hand-drawn underline, illustrated mascot, and a card
grid (progress ring / most improved / up next, then "what Mediant is hearing" +
recent sessions). Every number is real — sessions this month, average score,
streak, score trend, and recurring flag types come from `useTakes`, nothing is
hard-coded from the mockup.

**The new palette is scoped to `.page` in `Home.module.css`, not `index.css`.**
This is an exploration; putting sage/lavender in `:root` would silently restyle
every other screen with no clean way back. The diff is two files plus one new
hook — the rest of the app is provably untouched. `DESIGN_RULES.md` now carries
a note explaining that Home knowingly breaks its "no purple" and "one accent per
screen" rules, so a future agent does not "fix" it back.

**Scope held:** the mockup's 220px labelled sidebar (with tip card and profile
block) was NOT built. The real sidebar is a 72px rail shared by every page, so
changing it is a global change rather than a home-screen one.

**Animation:** one shared `riseIn` keyframe staggered via a `--d` custom
property; dynamic values (ring sweep, bar fills, sparkline draw-in) use CSS
transitions driven by a `useMounted()` flag rather than keyframes. `useMounted`
waits **two** animation frames — with one, React can batch the "from" and "to"
into a single paint and the transition silently never runs.

`prefers-reduced-motion` renders the **finished** state, not a frozen one —
verified the ring reads its real percentage, bars have real width, and cards are
visible. Disabling the animation alone would have left the ring at 0%.

**Mobile bug caught by screenshotting, not building:** the organic blob is a
background SVG behind the help panel. Once the hero stacked, the panel outgrew
the blob's safe area and white text spilled onto the cream page, unreadable.
Below 760px the panel now carries its own gradient background and the SVG is
hidden. Verified no horizontal overflow at 430px.

## 2026-08-16 — "Explain" screen on every flagged issue

An **Explain** button at the bottom of each flagged issue (single-flag and
grouped multi-occurrence cards both), opening a focused screen: a deeper
explanation of that one flag, then a box for follow-up questions. Back button
top-left, Escape also returns. The analysis keeps its scroll position and open
card underneath.

**Depth without length.** A button like this invites a wall of text, so the
prompt states the budget up front: three labelled parts (What happened / Why it
happens / How to fix it), **120 words hard cap**, no preamble, no closing
summary, no praise. "Why it happens" gets the most room — it is the reason the
student tapped — and must be concrete about embouchure, air, fingers, bow or
hands rather than generic.

`activeFlag` now carries the flag's `detail` plus an instruction that the
analysis is measured fact, so the coach can never ask the student what they
played. That is a standing product rule that had only been enforced for the main
chat.

**Implementation notes.** The screen is `position: absolute` inside `.page`, not
`fixed` — a fixed layer slides under AppShell's 72px sidebar, and `/#/demo`
renders outside AppShell so that bug would not show up in the demo. The
animation uses `fill-mode: backwards`, never `both`, because `both` leaves a
permanent transform that would trap any `position: fixed` descendant.

**Three bugs the build could not catch, found by running it:**
- `placeholder="…"` — a `\u` escape in a JSX string *attribute* is not an
  escape and printed literally. It works inside `{}` template literals, which is
  why only the placeholder broke and the header's `·`/`–` were fine.
- The floating orange section-nav arrow rendered on top of the Explain screen.
- Content sat flush against the window edge instead of lining up with the page.

## 2026-08-16 (later still) — Wrong notes: the B♭ transposition, and making it visible

User's diagnosis was right. A take reported "2 semitones away" at m.29 — exactly
the B♭ clarinet interval. CREPE hears *sounding* pitch, the score shows *written*
pitch, and on a B♭ instrument those differ by −2.

The instrument field itself was fine (recent takes hold `Clarinet (B♭)`, the
lookup resolves it to −2, codepoints match). The problem was that **the
transposition decision was invisible**, so diagnosing this meant guessing.

- `pipeline_debug` now carries a `transposition:` line — `declared=… measured=…
  applied=…`, or `CONFLICT …`. Anything that silently rewrites pitches must say
  what it did.
- **The declared instrument now wins** over the DTW-measured offset. The
  declaration is a required, stated fact; the measurement is inferred from an
  alignment that may itself be wrong. Previously the measurement won.
- **Declared vs measured disagreeing by >1 semitone suppresses wrong-note
  detection entirely.** A B♭ player reading a concert score is indistinguishable
  from a broken alignment, and guessing means accusing someone of mistakes they
  did not make.
- A note *exactly* right under the untransposed reading is skipped — that is the
  fingerprint of a transposition artifact, not a mistake.
- Fixed a bug I introduced in the previous pass: `ev["score_pitch"]` is the
  WRITTEN pitch and was not transposed, so evidence could name a note the student
  never saw with a distance that did not match it.

11 new checks in `test_analysis.py` [19]; 82/82 pass.

**Note on the investigation:** I first queried `instrument` on takes, saw NULLs,
and concluded the field was broken. Those were older rows predating the required
instrument box — recent takes were fine. Read the timestamps.

## 2026-08-16 (later) — Wrong-note flags: conservative, and silent when unsure

`find_wrong_note_candidates()` authors its own `error` flags with
`confirmed=True`, so the UI states them as fact. A false "you played the wrong
note" against correct playing costs far more trust than a missed one, so the
detector is now tuned to be conservative and to stay silent when it cannot tell.

**Was wrong:** a single event could flag a measure (no duration floor, no
stability check, confidence ≥50) — so a key click, breath, reverb tail or one
CREPE octave slip became a confident flag. There was no global sanity check, so
a bad score read or alignment made *every* note mismatch and filled the page
with false accusations. Alignment slop was blamed on the student. Evidence named
the nearest note in the bar rather than the note DTW matched.

**Now** a candidate must pass all of: confidence ≥65, `cents_spread` ≤40¢,
inter-onset duration ≥80ms, ≥2 semitones from every pitch in its bar,
pitch-class distance ≥2 (octave displacement is not a wrong note), with
transposition already applied. Then the **global sanity gate**: if ≥12 notes
qualified and >25% look wrong, report nothing and log why — a student does not
play a quarter of their notes wrong, so the detector is what's broken. Output is
capped at 6, ranked by confidence × duration.

**Three design errors the tests caught**, each a plausible idea measurement
killed:
- Judging every note against its bar *plus both neighbours* was far too
  permissive — on scale writing, three bars of pitches cover most of the scale
  and nothing could ever be wrong. Only the first/last onset of a measure gets
  the neighbours now; alignment slop is a boundary phenomenon.
- The duration gate silently disabled the whole detector, because `end_sec` is
  absent on some paths so `dur` computed as 0. Unknown duration now skips the
  gate, not the note. Only caught because a test asserted real wrong notes ARE
  still found.
- `end_sec` is the *next onset*, not note length, so my first 120ms floor would
  have blinded anything faster than a 16th at 120bpm.

10 new checks in `test_analysis.py` [18]; 71/71 pass.

## 2026-08-16 — Concise flag bodies, descriptive sharp/flat titles, real intonation accuracy

### Intonation accuracy (the substantive one)
`cents_offset` was absolute against A=440, so an instrument tuned to A=442 — or
a player sitting a few cents sharp throughout — produced one intonation flag per
measure for a single tuning problem.

- Cents are now measured **relative to the take's own reference pitch** (median
  of confident, stable notes). The overall offset is reported **once**, as a
  tuning matter, when it exceeds 10¢. A note genuinely out of tune against the
  player's own centre still flags — verified by test.
- Pitch is read on the note's **sustained core** (middle 60%), not the whole
  window; attacks scoop and releases sag, worth ~6¢ of false flatness.
- **Median** instead of mean, so one CREPE octave-error frame (~22¢ of drag on a
  mean) cannot move the note.
- Confidence gate 25 → **50**, plus a new spread gate: a note whose pitch travels
  >35¢ has no centre to be sharp or flat of, so it is not flagged.
- `measure_note_pitch()` and `apply_tuning_center()` extracted as pure functions
  so this is testable without audio. 11 new checks, 59/59 passing.

Noted for honesty: the log-vs-Hz averaging correction is in here too, but
measurement showed it is worth ~0.2¢, not the flag-source I first claimed in the
comment. The test failed on my overstatement and both are now corrected.

### Flag bodies are tighter
Coaching bodies were 3 sentences including "why it matters musically" — reliable
filler. Now 2 sentences, 40 words max: what went wrong specifically, then the
fix. The prompt explicitly bans the why-this-matters sentence, restating the
issue type, and opening praise, while requiring that specifics (note names,
beats, cents, hand, direction) are kept — concise means fewer words, not vaguer.

### Sharp/flat titles say what, never how much
Titles were hard-overwritten to bare "Sharp"/"Flat". They now read like "Flat on
the sustained high notes" — direction first, then 2-5 words naming where. Claude's
title is accepted only if it leads with the correct direction word, carries no
number or cents value, and is 2-8 words; otherwise it falls back to the bare word.

## 2026-08-16 (hotfix) — Settings/Signup/Record/AppShell crashed: I overwrote an existing module

`Minified React error #31 ... object with keys {name, family, transpose}` on
Settings. Straightforwardly my fault: `src/lib/instruments.js` **already
existed**, exporting `INSTRUMENTS` as a flat array of name strings, and four
screens (Settings, Signup, Record, and AppShell's profile prompt) render those
directly with `INSTRUMENTS.map(i => <option key={i}>{i}</option>)`. I replaced
the file wholesale with an array of objects, so every one of them tried to render
an object as a React child.

The build passed and the analysis form worked, because this is a runtime type
mismatch in screens I had not opened. I should have checked who imported the
module before rewriting it — the editor even reported the file as *updated*
rather than created, which was the signal I missed.

Fixed by keeping both, with the reason written into the file so the next person
does not repeat it:
- `INSTRUMENTS` — restored verbatim to the original strings. Shape is
  load-bearing; the four screens above map it straight into children.
- `INSTRUMENT_OPTIONS` — the detailed list (name/family/transpose) behind the
  analysis form's type-ahead. It has to be separate because the flat list cannot
  express transposition: "Clarinet" alone does not say B♭, A or E♭, and that
  interval is the difference between a correct reading and a page of false
  wrong-note flags.

Verified all four consumers use the value as a string, and that the public pages
(including Signup, which uses `INSTRUMENTS` identically to Settings) render with
no page errors.

## 2026-08-16 — Required instrument field with type-ahead; fixes wrong-note flags at the source

The submission form never sent an instrument at all. The analysis therefore had
no idea what was being played — which matters twice over: it sets CREPE's
expected pitch range, and it determines whether the part is **transposing**. A
B♭ clarinet sounds a major 2nd below what is printed, so a correctly-played part
read as a page full of wrong notes.

**Form.** New required Instrument combobox, `src/lib/instruments.js` (46
instruments across woodwind/brass/strings/keyboard/voice/percussion, each with
its written→sounding offset):
- Ranked type-ahead: names that START with the query come first, then a match on
  any word, then a substring, then the family. So "c" gives Cello and the three
  clarinets before Bass Clarinet; "clarinet" gives all four; "sax" gives all four
  saxophones; "horn" finds English Horn and Flugelhorn.
- Plain "b" matches "♭", so nobody has to hunt for the flat sign.
- Full keyboard support (up/down/enter/escape), click-to-select, outside-click to
  dismiss, family shown on the right, tick when set. Analyze stays disabled until
  an instrument is chosen. Free text is still allowed for anything not listed.

**Worker.** `INSTRUMENT_TRANSPOSE` + `transpose_for_instrument()`, matched against
the same names the form sends and tolerant of free text ("Bb Clarinet 1" → -2).
The declared instrument is used as a **prior**, not an override: the measured
offset (median difference against the DTW-matched note) still wins when there is
enough evidence, since a student may be reading a concert-pitch part on a
transposing instrument. The declared value fills in when the measurement cannot
be made, and a disagreement between the two is logged rather than hidden.

Verified: search ranking across nine queries, transposition lookup across twelve
instruments including free text and unknowns, and the form end-to-end in a
browser (Analyze correctly disabled until an instrument is picked; keyboard
selection sets the value). Suite: 48 checks.

## 2026-08-16 (hotfix) — NameError shipped; added a static check that would have caught it

`Analysis failed: name 'time_sig_hint' is not defined`. My time-signature change
used a variable belonging to a **different function** (`analyze`), not to
`run_full_analysis`. Syntax was valid and all 47 tests passed, because no test
executes `run_full_analysis` — it needs real audio and API keys. So the crash
went straight to production.

Ran pyflakes over the whole module and it found **two more landmines I had
introduced in the same session**, neither of which any test would have reached:
- `tempo_bpm` used inside `_timeline()` — that name does not exist there; the
  function receives a `tempo` dict. Would have crashed whenever the tempo could
  not be derived from the anchors.
- `re.match` in `run_full_analysis` — `re` is imported inside other functions,
  not at module level. Replaced with a plain split/isdigit check rather than
  adding an import, since the validation is trivial.

Added **test [0]: a static undefined-name check** over the entire worker, wired
into the suite ahead of everything else. Unit tests only cover code they execute;
a NameError in an unexercised branch is invisible to them but fatal in
production. This reads the whole module, including paths no test touches.

Suite: 48 checks. Requires `pyflakes` (the test reports clearly if it is missing
rather than silently passing).

## 2026-08-16 (four fixes) — form wins, transposition, run-up in timing, hand naming

**1. The form's time signature and measure range now win over the vision read.**
The reader is a probabilistic look at a photo and had returned 2/4 for a page
that plainly reads 3/4; a wrong beats-per-measure corrupts the beat axis, the
timeline and every derived measure number. The typed value is used whenever it
parses, the read only fills in when nothing usable was supplied, and a
disagreement is logged. The score is also windowed to the typed measure range, so
a read that invents measures outside what was played cannot widen what DTW aligns
against.

**2. Wrong-note flags on a transposing part.** `find_wrong_note_candidates`
compared CREPE's SOUNDING pitch against the score's WRITTEN pitch. This part is
"B♭ CLARINET 1" — written pitch sounds a major 2nd lower — so essentially every
correctly-played note read as ~2 semitones wrong. Rather than hard-code an
instrument table (which breaks on octave choices, capos, or a student reading a
concert-pitch part), the offset is now measured: the median semitone difference
between each played note and the score note DTW matched it to. A real
transposition is a tight cluster; scattered wrong notes leave the median at 0,
and it only applies when ≥60% of notes agree, so genuine mistakes are not masked.

*Worth remembering:* the first version compared against the NEAREST note in the
bar and silently failed — on stepwise writing a 2-semitone shift lands on a
neighbouring scale degree that is also in that measure, so the difference reads 0
and the transposition stays invisible (diffs split evenly between -2 and 0,
median 0). Using the DTW-matched note gives a clean -2. The test caught this.

**3. "Late arrival" on the opening downbeat.** The timing analysis was fed events
captured while the player was still getting ready; they sit before the first note
but still match a score note, so the tempo fit began early and the opening was
judged late against the run-up rather than against the playing. It now receives
only events at or after where `_timeline()` says the music starts — reusing that
one definition rather than inventing a second.

**4. Naming the wrong hand.** Gemini reported tension in the "right hand" when
only the left was in frame. Screen position cannot settle this — a camera facing
the player mirrors them, and phone front cameras often mirror again. The prompt
now requires the hand to be identified by its position ON THE INSTRUMENT, which
is invariant to camera angle (for clarinet/sax/flute/oboe/recorder the upper hand
is the left), to say left/right from the player's own perspective, never to
describe a hand that is not visible, and to say "the visible hand" rather than
guess a side.

Suite: 47 checks.

## 2026-08-16 (run-up) — the loop still opened on the preparation. Root cause found in the logs.

The lead-in trim shipped earlier today did not take effect, and the reason was
not the trim — it was the safety net I added alongside it. Modal logs:

    [measure_timeline] REJECTED tier=dtw_onsets: measure spans range
    0.35-15.12s against a median of 0.84s — alignment is untrustworthy
    [measure_timeline] tier=dtw_onsets+rejected_uneven m.20-37

The score read is still poor (18 of 62 measures covered), so DTW came out
lopsided, the sanity gate correctly rejected it — **and the even-distribution
fallback then spread measures from t=0**, putting the entire run-up inside m.20.
The trim was applied to the anchors it discarded. A take shipped with m.20's
loop starting at 0.00s.

Three fixes, all on the "measures begin at a note" rule:
1. **The even fallback now starts at the first note**, not at zero: it spreads
   measures across the part of the recording that actually has music.
2. **Anchors require a confident event.** A measure was anchored on its first
   event of any kind, so a low-periodicity blip (breath, key noise, stand knock)
   inside a bar pulled its start earlier than anything audible. Now `confidence
   >= 50`, falling back to any event only if a take has nothing confident.
3. **A hard floor on every path**: whatever tier produced the timeline, if the
   first measure starts before the first note the whole timeline is shifted so it
   does not. Logged when it happens.

Two new tests, both from this failure rather than invented: a run-up combined
with a *rejected* alignment (the exact production shape — the earlier lead-in
test passed because its alignment was healthy), and a measure whose first event
is a blip rather than a note. Suite: 41 checks.

**Still outstanding:** the score read remains the weak link — 62 measures for
this page, DTW covering only 18. Measure *placement* is now correct and
guaranteed against the audio, but placement can only be as good as the numbering
underneath it.

## 2026-08-16 (hotfix) — score upload broke on the second upload of the same photo

`Analysis failed: Sheet music upload failed: new row violates row-level security
policy`. Self-inflicted by the content-hash change earlier today.

Naming score objects by their content hash means uploading the same photo twice
targets the same path — and I paired that with `upsert: true`. Upsert issues an
**UPDATE** when the object exists, but the storage policies grant INSERT, SELECT
and DELETE only (confirmed: zero UPDATE policies on `storage.objects`). So the
first upload of a photo succeeded and every subsequent one failed RLS. The
content-hash change is what made a repeat path possible at all, so this could not
have happened before it.

Fixed by dropping back to `upsert: false` and treating a duplicate as success —
which is not a workaround but the correct semantics here: the path *is* the
file's content hash, so an object already at that path is byte-identical and
there is nothing to re-upload. Matches both shapes Storage returns (`statusCode`
409 as string or number, and the "already exists"/"Duplicate" message), while a
genuine RLS or network error still fails loudly. Verified the guard against all
four error shapes, including that it does NOT swallow a real RLS message.

Deliberately did not add an UPDATE policy: that would widen write permissions on
every user's stored files to fix a case that should never write at all.

## 2026-08-16 (hard invariant) — the Loop is now guaranteed to play the flagged measure

Found the remaining guaranteed-mismatch path and then made the whole class of
bug unshippable rather than fixing one more instance of it.

**The path.** `measure_to_time_range()` did `idx.get(int(m0)) or tl[0]`. Any flag
whose measure was not in the timeline — Gemini's own printed number, or a number
parsed out of free text, neither of which is bounded by anything — silently
resolved to **the first measure's window**. So the flag said m.30 and the Loop
played bar one. Now clamped into the timeline instead of falling back.

**The guarantee.** A final pass runs over every flag before it is returned. It
asks the canonical timeline which measure the flag's Loop window *actually*
plays, and if that disagrees with the label, **the label is corrected** — never
the other way round. The Loop window is authoritative because it is what the user
hears; a flag pointing at the bar you can hear is useful, a flag pointing at a
bar that never plays is not. Any correction is logged with both values.

This means no future upstream change — a new flag source, a different score
reader, another alignment tier — can reintroduce a label/audio mismatch. It is
checked at the exit, not trusted along the way.

**Adversarial test.** Test 11 feeds deliberately corrupt measure numbers (999, 0,
41, 12345) and asserts that every emitted flag's Loop window really is the
measure(s) it claims, using a timeline rebuilt the same way the worker builds it.
Suite is 38 checks.

## 2026-08-16 (final) — Measures start at the music; measure = the matched note

Two requests: the first measure was being labelled over the seconds spent
preparing to play, and issue measures should come from actually reading the
notes rather than from elapsed time.

**Run-up no longer counts as the first measure.** CREPE emits low-periodicity
events while the player settles, breathes and adjusts, and whichever measure they
landed on absorbed the whole lead-in — so m.20 started seconds before a note was
played. The timeline now ignores everything before the music starts, defined as
the first confident event with **at least three** confident events in the
following two seconds. Density is the point: a phrase opens with several notes in
quick succession, a key click does not. The first rule tried ("followed by
another within 2s") was caught by its own test — an isolated click 1.6s before
the real entry still qualified and opened the piece early.

**Measures now come from the notes.** DTW already matched each played note to a
note in the score, but that answer was being discarded:
- intonation resolved its measure with `time_to_measure(t)` and only fell back to
  the event's own matched note — backwards, since the event *is* a matched note
- Gemini's findings were placed purely by timestamp

Both now use the note correspondence first. New `measure_from_notes(t)` snaps a
moment to the measure of the nearest DTW-matched note (within 1.5s, else it
declines and the timeline answers). Time lookup says "what should be sounding if
the tempo held"; the note match says "which written note *was* sounding" — which
is what a teacher means by "the issue is in bar 24". They agree in steady playing
and diverge exactly where it matters: after a hesitation, a dropped note, or any
rubato.

Test suite is 35 checks, adding lead-in trimming (with the isolated-click case
that broke the first attempt) and note-derived measures across a hesitation.

## 2026-08-16 (later) — The score read was non-deterministic; that was corrupting everything

Reported: flag measure still not matching the Loop clip. Pulled the take apart
rather than guessing, and the timeline rework was working correctly — it was
being fed garbage.

**Evidence from the take.** Flag m.20 carried a Loop window of **2.00-19.28s**, a
seventeen-second "measure", while m.21, m.22, m.23 were each about one second.
The score read for that run reported **54 measures** and a **2/4** time
signature, with numbering `12…35, 40…51, 55…72`. Downloaded the actual page to
check: it is plainly **3/4**, opens with an 11-bar multirest, first sounded bar
is boxed **12**. Earlier runs of the SAME image read 64 and 68 measures, and 3/4.

**Root cause.** Two compounding problems:
1. `read_score_notes_claude` ran at the API's default `temperature` (1.0).
   Reading a score is deterministic extraction, not a creative task — at 1.0 the
   same photo parses differently every run, and every wrong measure count / time
   signature flows straight into numbering and alignment.
2. `score_cache` is keyed on `score_path`, but the upload named objects
   `${Date.now()}-${filename}` — so a re-uploaded photo got a new path every
   time and the cache could **never** hit. Each run paid for a fresh, differently
   wrong read.

**Fixes.**
- `temperature=0` on the score read.
- Score uploads are now named by **SHA-256 of the file content**, so an identical
  photo reuses one cached parse: consistent measure numbers run to run, and no
  repeated vision cost or latency. (The cache read/write machinery was already
  correct; it just had a key that could never match.)
- Logs the parsed time signature next to the hint, so a misread is visible in the
  take record instead of only in Modal logs.
- **Sanity gate on the timeline.** Anchors are only as good as the alignment
  behind them. If any measure's span exceeds 4x the median, the alignment is
  rejected and an even distribution is used instead. A Loop that plays seventeen
  seconds labelled as one bar is never musically real, and the user should not be
  shown it even when the score read fails.

Test suite is now 32 checks, including the exact lopsided-timeline shape from
this take. Deployed (worker + frontend).

## 2026-08-16 — Reworked the measure/time model onto one canonical timeline

Asked to stop patching symptoms and rebuild this properly. Architecture note:
`Knowledge/Analysis — measure timeline architecture.md`.

**The actual defect.** `time_to_measure()` and `measure_to_time_range()` were two
~70-line functions, each walking the same seven-tier ladder (DTW ranges → scaled
beats → two-point map → uniform tempo → raw beats → …), kept mirrored by hand,
with comments asserting they could never disagree. They disagreed constantly,
because **each resolved its tier independently per call** — a flag could be
labelled from the DTW tier while its Loop window came from the beat-grid tier.
Every symptom this week was that one defect: wrong measure numbers, Loop not
matching the label, Loop not cutting off correctly, posture on the wrong bar.
Patching them one at a time never converged, and two of those patches each
introduced a fresh off-by-one.

**The rework.** `build_measure_timeline()` produces ONE contiguous,
non-overlapping array of `{measure, start, end}` covering the played range,
where every `end` is the next measure's `start`. The tier is chosen once, turned
into anchors, and everything — labels, Loop windows, posture, span merging —
reads that array. Disagreement is now structurally impossible rather than
something to keep re-fixing. ~180 lines of duplicated ladder became ~120 lines
with one source of truth.

Measures with no anchor (rest bars, multirests, missed detections) are
interpolated **on the measure-number axis** between neighbours, so they get real
bounds instead of falling through to a different model — and an 11-bar multirest
occupies eleven bars of time instead of collapsing.

**The three reported issues, fixed via the framework rather than around it:**
- *Loop not cutting off at the right measure* — a measure used to end on its last
  note's ONSET, truncating that note and leaving a gap before the next measure.
  It now ends exactly where the next begins; the final measure runs past its last
  note.
- *Posture flags on the wrong measure* — posture and technique are body
  observations, not events; you do not slouch for one bar. Pinning them to
  whichever measure held a timestamp (or to `measure_lo` when there was none) was
  arbitrary by construction. They now span the passage, or an explicit range when
  Gemini gives two timestamps.
- *Multi-measure flags for continuous issues* — a strictly consecutive run of the
  same type AND direction merges into one span carrying the worst magnitude in
  the run. Deliberately conservative: an isolated measure stays separate, the
  same fault recurring with gaps stays separate, and a flag with no direction
  (Gemini free text) never merges — a wrong merge invents a span that was never
  observed.

**Stopped flying blind.** Added `modal_worker/test_analysis.py`: 29 ground-truth
checks over a synthetic performance shaped like the real clarinet part (printed
numbering from 12, a 2-bar multirest at 37→40). No audio, no API keys, no
network. It asserts the contract the UI depends on — spans tile the timeline;
every flag's Loop window lies inside its own measures; Loop covers the measure
through its final note without spilling past it; printed numbering and multirests
survive; continuous runs merge and unlike ones do not — plus degenerate anchor
inputs (dense/sparse/single/none/inverted). **Run it before touching anything
measure-related.** The two off-by-ones from earlier this week would each have
been caught in seconds.

Verified: 29/29 checks pass, and the seven timing scenarios (clean, late entry,
rushed/dragged half, held note, gradual accelerando, human jitter) all still
report the same correct root cause. Deployed to Modal.

## 2026-08-15 (final) — Score reader was overwriting the printed measure numbers

Reported: "it says measure 30 while the clip shows measure 20". Diagnosed by
dumping the take's stored measure numbers, which came back as
`20,21,22,…,87` — a perfectly consecutive run starting at exactly
`start_measure`. That is not what the page says.

**Cause:** `read_score_notes_claude` ended with

    if measures and measures[0].get("number") != start_measure:
        for i, m in enumerate(measures):
            m["number"] = start_measure + i

so every measure number Claude read off the page was thrown away and replaced
with a consecutive run from the student's start measure. Two independent things
break:

- `start_measure` is where the **student began playing**, not where the
  **photo** begins. Downloaded the actual score image to confirm: it is the full
  first page, and the first sounded bar is printed **12**. Renumbering it to 20
  shifts every label by 8 immediately.
- Consecutive numbering cannot represent **multirests**, and this part is full of
  them — it opens with an 11-bar rest and has 2-, 2- and 4-bar rests later. Rest
  measures consume numbers but are (correctly) not emitted, so true numbering has
  gaps and the offset *grows* through the piece. Hence m.20 reading as m.30.

Fixes:
- Removed the renumbering. Printed numbers are kept as read; only entries that
  are missing or non-monotonic get repaired, and only to the smallest sensible
  value.
- Rewrote the numbering section of the prompt: printed numbers are the sole
  source of truth, a multirest consumes N measure numbers, gaps in the output are
  expected and correct, and a perfectly consecutive run is the signature of the
  bug. The no-printed-numbers fallback now starts at 1 rather than at
  `start_measure`.
- `flatten_score_notes` now derives `abs_beat` from the measure **number** rather
  than order of appearance. With real numbering gaps, counting appearances would
  collapse an 11-bar rest to zero beats and make the timing fit think the player
  jumped ahead.
- Logs the measure range and gap count, and warns explicitly when numbering comes
  back perfectly consecutive from `start_measure` — the exact signature of this
  bug, so it can never again be invisible in the take record.

Verified: printed numbering with a multirest gap (…37, 40…) survives intact;
malformed and non-monotonic entries are repaired; `abs_beat` advances 9 beats
across a 2-bar rest in 3/4 as it should; DTW still labels a windowed take 54/54
exactly. Deployed.

## 2026-08-15 (later still) — Flag measure numbers disagreed with the Loop clip

Reported: "the clip played in Loop does not match the measure number". Both come
from `alignment_ranges`, so the ranges' shape had to be wrong twice over — and it
was, for two separate reasons.

`alignment_ranges` were built as the min/max of detected note ONSETS in each
measure, then padded to `start + 0.9 * nominal measure`. That gives ranges which
are neither contiguous nor reliably non-overlapping:

- The padding could **overlap** into the next measure. `time_to_measure` returns
  the FIRST range containing the timestamp, so notes belonging to m+1 were
  labelled m — the number and the clip disagreed.
- Onset min/max ends a measure on its **last note's onset**, so the loop cut that
  note off, and the space before the next measure's first onset was a **gap**.
  Timestamps landing in a gap fell through to the beat-grid tier, a completely
  different measure model from the one the Loop window uses. Measured on a
  representative 18-measure take: **17 gaps, ~25% of sampled timestamps
  mislabelled**.

Ranges are now chained — each measure ends exactly where the next one's first
onset begins — so they are contiguous and non-overlapping, the loop includes the
measure's final note, and nothing can fall through to a different tier. A gap in
measure *numbers* (measures where nothing was detected) is capped at one nominal
measure so a single range can't swallow the rest.

**Caught while verifying:** making the ranges contiguous introduced an
off-by-one. With `end == next start` and an inclusive `<=` on both bounds, every
downbeat matched the *previous* measure first. Test injected sharp notes in m.25
and m.33 and got flags on m.24 and m.32. `time_to_measure`'s DTW lookup is now
half-open `[start, end)`, with the final range left inclusive so the last note of
the piece still lands. Re-tested: flags land on exactly m.25 and m.33, and zero
flags have a timestamp outside their own measure's Loop window.

## 2026-08-15 (later) — Measure numbers were wrong: DTW ignored the played range

The streaming fix worked — this take shows `score_parse: 64 measures` and
`alignment: score_dtw` for the first time. That immediately exposed the next
bug: **`start_measure` was declared as a `dtw_align_to_score` parameter and never
used in the body.**

DTW warps the whole audio onto the whole note sequence it is handed. The photo
of two pages contained 64 measures; the take covered 18 of them (m.20–37). So
those 18 measures were stretched across all 64, and the traceback additionally
forced the path onto the score's final note. Reproduced exactly: a performance
of m.20–37 came out labelled **m.1–19, 0/54 measure numbers correct**. With the
fix it is m.20–37, **54/54 correct**.

Three changes:
- `flatten_score_notes` takes a `start_measure`/`end_measure` window, so DTW only
  ever sees the measures the student said they played.
- Open-**end** traceback: start from the best-scoring column of the last row
  instead of the score's final note, so a take that stops partway (or one where
  we could not determine an end measure) is not stretched to fill the score.
  Verified identical results with and without an `end_measure`.
- DTW now stamps the matched score note's own data (`score_beat`,
  `score_dur_beats`, `score_abs_beat`, `score_pitch`) directly onto each event,
  and `analyze_timing_vs_score` reads those instead of re-deriving the note list.
  It previously re-flattened the score itself — which, the moment windowing was
  introduced, would have produced a *differently filtered* list and misattributed
  every timing residual to the wrong note. Removing the index coupling makes that
  class of bug impossible rather than merely fixed.

Re-verified end to end afterwards: a take with m.30 entered late and m.36–37
rushed produces timing flags on exactly those measures, all inside the played
window, and a clean take with ±20 ms jitter still produces none. Deployed.

## 2026-08-15 — Retry transient Gemini failures instead of losing the take

Reported: `Analysis failed: All Gemini models failed. Last error: gemini-2.5-pro
→ HTTP 503 ... "This model is currently experiencing high demand."`

A capacity spike on Google's side, not our bug — but the handling was brittle.
`evaluate_with_gemini` attempted each model/config **exactly once with no
backoff**, so a momentary 503 (the error text literally says "spikes in demand
are usually temporary") failed the whole analysis and threw away the upload,
making the student re-record for nothing.

Added bounded retry around the Gemini POST:
- retries only genuinely transient statuses (408/429/500/502/503/504); a 400 or
  401 still fails immediately rather than burning the budget on a request that
  will never succeed
- exponential backoff with jitter (~1.5s, 3s), max 3 attempts per model/config,
  honouring `Retry-After` when the server sends one
- a global 100s sleep budget so retries can't run past the 300s Modal function
  timeout — worst case adds ~20s across all models/configs

Also replaced the user-facing message for 429/503 with a plain-language one
saying the provider is temporarily at capacity and the recording uploaded fine.
The old text surfaced a raw provider JSON blob, which reads like the upload was
broken and invites a pointless re-record.

Verified the retry logic against a mocked transport: 503→200 retries once and
succeeds; persistent 503 stops at 3 attempts with growing backoff; a
non-transient 400 is not retried at all; 429 is retried. Deployed to Modal.

## 2026-08-14 (later) — Score read: my own max_tokens fix broke it harder

The previous entry raised `read_score_notes_claude` to `max_tokens=32000` to
stop long scores truncating. That made things worse: above roughly 20k the
Anthropic SDK **refuses a non-streaming request client-side**, before it is even
sent —

    ValueError: Streaming is required for operations that may take longer than
    10 minutes.

So the score read went from "truncated, parse fails" to "never runs at all", and
`score_parse: 0 measures` persisted for the same downstream reason (no
`score_idx` → no DTW → objective timing skipped entirely).

Reproduced the guard directly against the installed SDK: `max_tokens` 8192 and
16000 send fine (fail only on auth with a fake key); 32000 raises the ValueError
without any network call.

Fix: the score read now uses `client.messages.stream(...)` +
`get_final_message()`, which is the supported way to request a long generation.
Verified `messages.stream` / `get_final_message` exist in the SDK before
deploying. The truncation salvage from the previous entry stays as a safety net.

**Also made this class of failure diagnosable from the DB.** A failed score read
silently disables DTW, objective timing and wrong-note corroboration, but
`pipeline_debug` only said `score_parse: 0 measures` with no reason — which cost
a round trip to Modal logs both times. `read_score_notes_claude` now returns an
`error` field and the debug line reads
`score_parse: 0 measures — FAILED: <reason>`.

## 2026-08-14 — Score reads were failing silently; end of piece was unreachable

Reported as "still fails to capture timing flags, and it skipped the flags at
the end of the piece". Diagnosed from the take row + Modal logs rather than by
guessing, and both turned out to be upstream of the timing work shipped
yesterday.

**Root cause 1 — the sheet music was never being read.** `pipeline_debug`
showed `score_parse: 0 measures` and `alignment: beat_grid`, and the Modal log
showed `[read_score_notes_claude] no JSON`. `read_score_notes_claude` asks for
one JSON object *per note*, but ran with `max_tokens=8192` — a couple of pages
overflows that, the reply is cut off mid-object, and the resulting unbalanced
JSON fails to parse. The whole score was then discarded (not just the tail),
which cascaded:
- no score notes → DTW declines → `beat_grid` alignment → **no `score_idx` → the
  entire new timing analysis is skipped**, so zero timing flags;
- no score → no wrong-note corroboration, so Gemini's 8 wrong-note findings were
  culled too (the take had 15 Gemini rhythm issues and 0 survived).

Fixes: `max_tokens` 8192 → 32000, and `extract_json_object` now falls back to
`repair_truncated_json`, which walks the text tracking string/escape state,
truncates at the last cleanly-closed element and re-closes the open brackets —
so a truncated read salvages the measures it did complete instead of losing
everything. Also logs `stop_reason` and the response **tail** (head-only logging
is useless for truncation — the head always looks fine).

**Root cause 2 — the end of the piece was outside the measure map.**
`anchor_end` was estimated only from the beat grid and Gemini's issue span, and
never from the parsed score. Both of those are really "as far as I noticed", so
they systematically under-shoot; measures past that point fall outside the
two-point map and cannot be flagged at all. The score — which literally lists
its measures — was never consulted. It is now one of three estimators, and the
combiner takes the **largest**: all three are lower bounds, under-shooting
silently truncates the report, while over-shooting only adds empty measures
nobody flags. Deliberately not "prefer the score", because a salvaged partial
read can itself under-shoot.

Verified: `repair_truncated_json` unit-tested at four truncation points (7/12/16/19
measures salvaged), on garbage, on fenced input, and on brackets inside string
literals; pipeline test confirms a flag now lands on the final measure (m.38)
and the end estimate reads `score=38`. Clean take with jitter still yields 0
flags. Deployed to Modal.

## 2026-08-13 — Objective timing analysis: CREPE+DTW now owns timing

Reported as "almost nothing on timing". It wasn't under-tuned — timing was
structurally unable to fire. Full write-up in
`Fixes/Fix — Objective timing analysis (DTW residuals).md`.

**Root cause.** Timing flags were only ever *authored* by Gemini's subjective
`rhythm_issues`; the only corroborating signal was a hesitation detector that
fires on a `>0.8 s` gap; and unconfirmed issues are dropped outright. So a
timing flag survived **only if the player paused for over 0.8 s**. Rushing,
dragging, a note 120 ms late, wrong note lengths — detected by nobody.

**Fix.** `analyze_timing_vs_score` diffs performed onsets against the score's
expected beat positions using the DTW note correspondence that already existed
(`dtw_align_to_score` was resolving the matching score note and then discarding
everything but its measure number). No transcription-to-notation: alignment is
a solved problem, transcription isn't. Emits placement (early/late ≥110 ms),
drift (local vs established tempo ≥7%), duration (≥1.65x / ≤0.60x written
length) and a piece-level accelerando/rit. — all with measured numbers, so they
are `confirmed=True` by construction and survive the cull.

Three findings worth remembering, all caught while testing:
- **Drift is measured against the tempo the player established, not the global
  average.** With a steady first half and a rushed second half the global fit
  lands between them, so the *steady* half got reported as "dragging".
- **One explanation per measure, placement > duration > drift.** A late entry
  compresses the preceding note (spurious "too short"); a held note skews its
  measure's tempo fit (spurious "rushing"). Reporting the side-effect sends the
  student after the wrong fix.
- **The no-evidence guard had to move.** `compare_and_coach_claude` bailed early
  when CREPE and Gemini both found nothing — but an in-tune, right-notes,
  un-commented-on take can still be rhythmically wrong, which was exactly the
  reported bug. Timing now counts as evidence in its own right.

Also: measured timing findings now outrank Gemini's for the same measure in
dedup (`_priority`), and `evidence_candidates[:8]` — which truncated in measure
order, intonation first, so it meant "the first couple of measures only" — is
now sorted by magnitude and raised to 16.

Verified by unit-testing the math against 7 synthetic performances and running
`compare_and_coach_claude` end-to-end with `anthropic` mocked: a take with zero
intonation/note/Gemini evidence now produces 4 timing flags where it previously
produced 0, and a clean take with ±25 ms human jitter still produces none.
**Thresholds are first-guess conservative and should be revisited once real
analyses accumulate.** Deployed to Modal.

## 2026-08-13 — New-recording modal: removable uploads, no tags, everything required

- **Removed the Piece / Warm-up / Sight-read chips** and the `tag` state behind
  them. That state fed `notes: "Session type: …"` into the analyze request, so
  that line is gone too — no other consumer referenced it.
- **Removed the REQUIRED / OPTIONAL BUT RECOMMENDED badges** and their CSS.
- **Sheet music is now genuinely required**, matching "everything is required":
  `readyToAnalyze` is `performanceFile && scoreFiles.length > 0`, so Analyze
  stays disabled until both a performance and at least one score page are
  attached. *This is a real behaviour change* — takes could previously be
  analysed with no score at all.
- **Uploads are now removable.** `UploadCard` takes an optional `onRemove` and
  layers a trash control on the card, so the video/audio can be cleared rather
  than only replaced. Sheet music gets a numbered row per page, each with its
  own delete — and the card itself now *adds* pages instead of replacing the
  selection (its hint copy is overridden via a new `activeHint` prop, since the
  default "Click to replace" contradicted that).

Two details worth keeping:
- Clearing a file also resets `input.value`. Without that, re-picking the *same
  file* fires no `change` event and the upload silently appears to do nothing —
  verified by removing and re-adding the identical video in the test.
- The remove control on a card is a `<span role="button">`, not a `<button>`:
  the card is itself a `<button>`, and nesting interactive elements is invalid
  HTML that React warns about and browsers recover from inconsistently. Clicks
  are `stopPropagation`'d so removing doesn't also reopen the file picker.

Verified end-to-end against an isolated instance of the modal: chips and badges
gone, Analyze disabled with nothing / with video-but-no-score / after removing
either, pages append rather than replace across successive picks, removing a
middle page renumbers the rest, and the same file is re-addable after removal.

## 2026-08-13 — Nav arrow centred against the whole viewport

The arrow is positioned against `.page`, which starts *below* AppShell's 56px
sticky top bar — so `top: 50%` centred it within that box, leaving it 28px
(half the bar) below the true middle of the window. Changed to
`top: calc(50vh - var(--topbar-h))`, which puts its centre on 50vh exactly.

Introduced `--topbar-h: 56px` on `.page` and switched its own
`height: calc(100vh - 56px)` to use it, so the arrow's offset and the page
height can't drift apart if the bar height ever changes.

Kept `position: absolute` rather than switching to `fixed` (which would centre
trivially) — `fixed` measures from the window edge and tucks the left-hand
arrow under the sidebar, the bug fixed in the previous entry.

Verified inside a real AppShell at three viewport heights (720/900/1100): the
arrow's centre matches the viewport centre exactly (delta 0 in all six
analysis + summary cases), stays clickable, and stays clear of the sidebar.
The ≤960px bottom-corner FAB is unchanged — a centred floating button would
cover content on a phone.

## 2026-08-13 — Fix: summary nav arrow was hidden behind the sidebar

The previous change made the summary-view nav arrow `position: fixed` so it
wouldn't scroll away. But `fixed` resolves against the **viewport**, so
`left: 16px` put it at 16px from the window edge — directly underneath
AppShell's 72px sidebar (`z-index: 200`), which covered it completely. The
arrow simply vanished on the summary view.

Reworked so the arrow never needs `position: fixed` on desktop:
- `.pageSummary` no longer unlocks `.page`'s height. `.page` stays fixed-height
  with `overflow: hidden`, so the arrow stays `position: absolute` against it —
  and because `.page` starts *after* the sidebar, `left: 16px` is measured from
  the main column, safely clear of it.
- Instead, `.pageSummary` makes `.page` full-bleed (`max-width: none`, no side
  padding) so `.lockedBodyScroll` spans the whole main column and its scrollbar
  still lands on the window's right edge. The gutters moved onto the scroller
  (`padding: 0 80px` — padding sits *inside* the scrollbar, so it doesn't push
  it inward) and the 1280px content cap onto its children, which reproduces the
  analysis view's content box exactly. Measured: identical 176px gutters either
  side, matching the analysis view.
- The ≤960px FAB still uses `position: fixed`, and had the same defect between
  761–960px where the sidebar is still on screen — `.sectionNavArrowLeft` is
  now `left: 88px` there, reset to `16px` below 760px where the sidebar is
  replaced by the bottom nav.

**Testing note worth remembering:** `/#/demo` renders *outside* AppShell, so it
has no sidebar and no `.pageIn` — it cannot catch this class of bug, and it
reported everything green while the real page was broken. Verified this time by
temporarily adding a throwaway route that mounts `<AppShell>` around the demo
Analysis (auth bypassed), checking `elementFromPoint` hit-testing at the arrow's
centre, then removing the route. Note such a route also triggers the "what
instrument do you play?" onboarding modal (`z-index: 1000`), which blocks clicks
and must be dismissed in the test — that overlay is a bypass artifact, not a bug.

## 2026-08-12 — Summary scrollbar moved to the window edge (+ a latent position:fixed bug)

The summary's scrollbar was hugging the cards because the scroller was
`.lockedBody`, nested inside `.page`'s centered, 80px-padded box — so its thumb
rendered at that inner edge. Fixed by handing scrolling all the way up: in the
summary view `.page` drops its fixed-height/no-scroll lock (`.pageSummary`:
`height: auto; min-height: calc(100vh - 56px); overflow: visible`) and AppShell's
`.main` — full width, sidebar to window edge — does the scrolling. Analysis view
is untouched and still fully locked.

**Found and fixed a latent bug this depended on.** With `.page` no longer a
fixed-height box, the floating nav arrow has to be `position: fixed` or it
scrolls away. But AppShell's `.pageIn` used `animation: … both`, and
`fill-mode: both` keeps the final keyframe applied forever — including its
`transform: translateY(0)`. A non-`none` transform makes an element a
containing block for `position: fixed` descendants, silently pinning them to
that box instead of the viewport. Confirmed in an isolated repro: under
`both` the ancestor keeps `matrix(1,0,0,1,0,0)` and a fixed child renders at
the ancestor's offset (top 8) rather than the viewport (top 0); under
`backwards` the transform is `none` and the child pins correctly.

Changed `.pageIn` to `animation-fill-mode: backwards`. The final keyframe's
values (`opacity: 1`, `translateY(0)`) are the natural defaults, so this is a
visual no-op and the entrance animation is unchanged — `backwards` still
applies the `from` state up front.

Worth flagging because **the demo route would never have caught this**:
`/#/demo` renders outside AppShell, so there's no `.pageIn` there and the arrow
tested fine while the real logged-in page would have been broken. It also
silently repairs the ≤960px mobile FAB, which had the same defect.

Verified: summary uses the document scroller with no nested scroller, arrow
stays put at scrollTop 300 on both desktop and mobile, analysis view still
locked with a pinned header, landing page unaffected.

## 2026-08-12 — Header is part of the scrolling page in the summary view

Replaces the mask-fade patch from earlier today. That treated the symptom (a
hard clip line under a pinned header); the actual ask was for the header to be
part of the page rather than something content slides beneath.

Restructured so the scroll boundary moves up instead of being disguised: the
demo banner, piece chips, and session header all moved *inside* `.lockedBody`,
and `.lockedBody` became the flex-column scroller (`.lockedBodyScroll`,
applied only when `inSummaryView`). Consequences:
- **Summary view:** `.lockedBody` scrolls, so banner/chips/title/date scroll
  away with the content — one continuous page, nothing pinned above it for
  content to be sliced under. `.summarySection` is no longer a scroller itself
  (`flex: none; height: auto; overflow: visible`) and the mask/`padding-top`
  fade pair is gone entirely.
- **Analysis view:** `.lockedBody` doesn't scroll, so everything stays exactly
  where it was — verified the title doesn't move while the issues list scrolls,
  and nothing overflows the box.
- `.twoPanel` switched from `height: 100%` to `flex: 1; min-height: 0` — it's
  now a flex child *below* the header, so it has to claim the leftover space,
  not the parent's full height (which would have overflowed by exactly the
  header's height).

The nav arrow stays absolute against `.page` (still fixed-height, still
`overflow: hidden`), so it doesn't scroll away with the content — verified
on-screen at scrollTop 200.

## 2026-08-12 — Summary content no longer looks like it collides with the header

Reported as "the header goes on top of the other texts". It never actually
overlapped — measured a 10px gap between `.sessionHeader`'s bottom and
`.lockedBody`'s top, and `.sessionHeader` has no background to paint over
anything. The real problem was that `.summarySection` is a scroll container
whose top edge sat only 10px under the header, so scrolled content was
guillotined mid-glyph right beneath the date (half-height "45", "18", "28"…),
which reads as the header sitting on top of it.

Fixed with a top fade instead of a hard cut: `.summarySection` gets
`padding-top: 20px` plus a matching `mask-image: linear-gradient(to bottom,
transparent 0, #000 20px)`. The two sizes are a pair and must stay in sync —
because the first 20px is padding, nothing is visibly dimmed at rest
(scrollTop 0 still shows "SUMMARY" / "Your progress at a glance" at full
opacity); the fade only bites once content scrolls up into that band, which is
exactly when it's wanted. Also nudged `.sessionHeader` margin-bottom 10 → 14px
for a bit more separation.

The mask is explicitly disabled in the ≤960px block: there's no scroll
container there (the page scrolls as a whole), so it would have permanently
dimmed the section heading instead of only affecting scrolled-away content.

## 2026-08-12 — "All sessions" back link onto the title row, compact hover

- Moved the back link into `.sessionHeader` and positioned it absolutely at the row's left edge (`.sessionHeader` is now `position: relative`), so it sits on the same line as the piece title instead of stacked above it. Absolute rather than a flex sibling on purpose: the title stays centered on the *page*, not on the leftover space next to a variable-width button — and stays centered when the back link isn't rendered at all (it only shows for `?from=sessions`).
- Reverted the full-bleed row hover to a compact rounded box around the text (`display: inline-flex`, `border-radius: 8px`, `padding: 7px 12px`, no negative margins). I had this backwards when it was first raised — the earlier request was describing the full-row highlight as the bug, not asking for it.
- Below 760px the back link drops back into normal flow above the title (`position: static`, `display: flex`, `width: fit-content` so it stays left-aligned and tight despite the parent's `text-align: center`) — absolute positioning would have collided with the centered title once it wraps to two lines at that width.

Verified: back link is 114px wide vs. the 1280px header (compact, not a row), vertically centered on the header row, title still exactly page-centered, and no back-link/title overlap at 500px.

## 2026-08-12 — Analysis header/gutter cleanup, page arrows moved inside the score card

Four fixes:
- **Equal left/right gutters.** `.page` padding `24px` → `80px` (symmetric) and it's still `margin: 0 auto` inside AppShell's `.main`, so the sidebar→left-panel gap now always equals the right-panel→window-edge gap. Measured at 1700/1300/1050px: 210/210, 80/80, 80/80.
- **Header stripped to title + date, centered.** Removed the "Analysis" and "Jump to summary" buttons (and their now-dead `.analysisTabBtn` / `.jumpSummaryBtn` / `.sessionHeaderLeft` / `.sessionHeaderRight` rules); `.sessionHeader` is a plain centered block instead of a space-between flex row.
- **Page arrows moved inside the score card.** They were siblings flanking the card; they're now absolutely positioned within the card's own left/right padding. `.scorePanelBody` horizontal padding `30px` → `62px`, sized so the 40px circle (11px in from the card edge) clears the sheet music by another 11px on each side. Because the JS width-fit math reads the padding back via `getComputedStyle`, the score auto-resizes to the remaining space with no extra wiring. Bonus: reclaiming the old flanking space made the score *wider* (650 → 674px) despite the bigger gutters.
- **Nav arrow no longer overlaps the issues panel.** It was `position: fixed` (anchored to the window edge), so at narrower viewports it sat on top of the panel. Now `position: absolute` against `.page`, living in the new 80px gutter — a measured 16px clear of the panel at every width tested.

**Watch out:** removing the header buttons made the floating arrow the *only* Analysis↔Summary control, and it was previously `display: none` below 760px — which would have left mobile with no way to reach the summary at all. Below 960px it's now a `position: fixed` bottom-corner FAB instead of hidden (an absolutely-positioned arrow would scroll away with the page there, since that breakpoint uses normal document scrolling). Verified on a 500px viewport that the summary is reachable and returnable.

## 2026-08-12 — Restore the larger sheet-music size (without the horizontal cut)

The width-fit change fixed the horizontal cropping but shrank the score ~20%
in the process (it was previously oversized *because* it was overflowing). Got
the old size back by giving the score more room rather than reintroducing a
zoom multiplier — so it still fits the width exactly, still never scrolls
horizontally:
- `.page` max-width `1200px` → `1440px`.
- Score grid column `minmax(440px, 620px)` → up to `800px`.
- `.scorePanelBody` padding `14px` → `14px 30px`, so there's a real white
  gutter either side of the score for the page arrows to sit against.

Net: rendered score width 530px → 650px (back to roughly the pre-fix size),
with the issues panel still *wider* than it was before today at 576px.

**Caught a regression while verifying at multiple widths:** the first attempt
used `minmax(520px, 800px)` for the score column, putting the hard floor on
the wrong track — at a ~1000px viewport the score column hogged its 800px max
and starved the issues panel down to ~140px, truncating every title to two or
three characters. Fixed by moving the floor to the issues column instead
(`minmax(0, 800px) minmax(340px, 1fr)`), so the score column is the one that
yields when space is tight. Verified at 1700 / 1200 / 1000px: equal 30px
padding and zero horizontal overflow at every width, score column shrinking
gracefully (650 → 646 → 446px) while the issues panel holds its floor.

## 2026-08-12 — Score panel: fit width exactly, scroll vertically only

Per feedback, dropped `SCORE_ZOOM` and the `min(width-fit, height-fit)` sizing
entirely — the image now scales to `panelContentWidth / naturalWidth` and
nothing else, so its rendered width always exactly equals the panel's content
box (`clientWidth` minus its own left/right padding, read via
`getComputedStyle` so it can't drift out of sync with the CSS). That
guarantees equal padding on both sides and zero horizontal scrollbar, ever —
`.scorePanelBody` also now sets `overflow-x: hidden` explicitly rather than
relying on the math to land exactly at zero. Height just follows from the
image's own aspect ratio: for a typical portrait score it now exceeds the
panel and the panel scrolls vertically only, which was the actual goal (bigger
sheet music) — horizontal scrolling was a side effect of the old uniform
zoom-both-axes approach, not something anyone wanted.

Verified the same way as the clipping fix earlier today — intercepted the demo
image request and served a synthetic tall SVG in its place — confirming zero
horizontal overflow, exactly equal left/right padding (measured, not just
visually eyeballed), and the vertical centering/scroll-to-top/scroll-to-bottom
behavior from the previous fix still holds with the new sizing math.

## 2026-08-12 — Fix score panel clipping a tall image with no way to scroll to it

Real bug, not just sizing: a tall (portrait) sheet-music photo — the actual use
case, unlike the wide demo clarinet asset used in most of today's earlier
testing — rendered squished/clipped at the bottom with no way to scroll down
to see the rest. Root cause: `.scorePanelBody` centered its content via
`display:flex; align-items:center; justify-content:center`. That's "unsafe" CSS
box alignment — per spec, when centered content overflows, browsers are
allowed to make the portion that falls *before* the visual center unreachable
by scrolling, rather than guaranteeing the full scrollable range. That's
exactly what this looked like: content simply cut off at the container's
edge, no scrollbar movement reaching the rest.

Fixed by centering via the child's own `margin: auto` instead of the
container's `align-items`/`justify-content` — a flex item's own auto margins
resolve differently (clamp to 0 when negative, matching normal box-model
behavior) and don't have the unsafe-overflow problem. `scoreImgWrap` is now
`margin: auto` on a plain `display:flex` container (no `align-items`/
`justify-content` at all). Verified by intercepting the demo image request and
serving a synthetic 800×3000 portrait SVG in its place — confirmed both the
top and bottom of the tall image are now reachable by scrolling, and the
initial view still lands centered.

While in there, per feedback that the score panel looked "squished": widened
the score grid column (`minmax(360px,460px)` → `minmax(440px,620px)`) and
bumped `SCORE_ZOOM` back up slightly (`1.3` → `1.4`).

## 2026-08-12 — Score panel smaller + centered, issues panel wider

Follow-up sizing/spacing pass on the score panel:
- `SCORE_ZOOM` down from `1.5` to `1.3` (a little smaller, per feedback).
- `.twoPanel` grid flipped: score column is now `minmax(360px, 460px)` (capped) instead of `1fr`, and the issues column gets `1fr` (was a fixed `340px`) — issues panel is now noticeably wider so titles truncate less.
- Sheet music is properly centered in its card with equal space on both sides now, including when it doesn't need to scroll at all: `.scoreImgWrap` switched from `display:inline-block` to `display:block; width:fit-content; margin:0 auto`, and `.scorePanelBody` is a `flex column` with `align-items:center; justify-content:center`. (Confirmed the earlier flex-centering concern doesn't apply anymore — that bug was the debounce/resize-race fixed last time, not flex itself; re-added it for the vertical axis without reintroducing the original bug.)
- The page-arrow slots (`.scoreSideArrow`) are now always rendered (previously conditionally, `{scorePageCount > 1 && ...}`) and just `visibility:hidden` for single-page takes, so the card's width and centering stay identical whether or not a take has multiple pages — no more layout jump when pagination does show up.
- `scorePanelBody` padding up from `4px` to `14px` for a bit of breathing room around the image inside the card.

Verified via Playwright: `.scoreImgWrap`'s rendered box sits symmetrically inside `.scorePanelBody` on both axes (confirmed CSS auto-margins DO center correctly even when the content overflows — negative auto-margins split the overflow evenly rather than clamping to 0 as I'd assumed last time), scroll-centering math still lands exactly on `(scrollWidth-clientWidth)/2`, issues panel measurably wider, no console errors, mobile fallback (<960px, arrows hidden entirely there) unaffected.

## 2026-08-12 — Sheet music now zooms in + scrolls instead of shrinking to fit

Reversed the earlier "must fit without scrolling" design for the score panel specifically — user wants it bigger and legible, scrolling to see the rest. `scorePanelBody` is now the scroll viewport (`overflow: auto`, minimal 4px padding so the scrollbar sits close to the image, not out at the card's edge); the image renders at `1.5x` its "fits the panel" size (`SCORE_ZOOM` in Analysis.jsx), computed from `img.naturalWidth/Height` vs. the panel's `clientWidth/Height` and set as an explicit inline pixel `width`/`height` (not CSS `max-width`, since the zoom target is a multiple of the fit size — only JS can compute that). View starts scrolled to the middle of the zoomed score rather than the top-left corner.

Hit a real bug getting the initial centering right: applying the new (larger) image size makes scrollbars appear, which shrinks `scorePanelBody`'s own `clientWidth`/`clientHeight` (scrollbar reserves space) — that resize re-fires the same `ResizeObserver` watching the panel, which recomputes a *smaller* target image size to compensate, shrinking the image again just after the first centering pass already ran against the larger, pre-scrollbar size. The already-set `scrollLeft` then gets silently clamped to the new (smaller) max by the browser, landing at the far edge instead of centered. Fixed by debouncing the "center once" step (80ms of no further resize) instead of firing on the very first `ResizeObserver` callback — confirmed via Playwright that `scrollLeft`/`scrollTop` land exactly at `(scrollWidth - clientWidth) / 2` / `(scrollHeight - clientHeight) / 2` after settling.

Also switched `.scoreImgWrap`/`scorePanelBody` off flexbox for this (was `display:flex; align-items:center; justify-content:center`) — flexbox's centering combined with scrollable overflow has inconsistent, browser-dependent scroll-range semantics (`scrollLeft: 0` doesn't reliably mean the content's true left edge once it's centered *and* overflowing). Plain block layout keeps `scrollLeft`/`scrollTop` unambiguous, which the centering math depends on.

Below 960px the zoom is off entirely — `computeSize()` checks `matchMedia('(max-width: 960px)')` and clears the inline size (falls back to the mobile stylesheet's normal responsive `width:100%` image), since an inline style would otherwise override that CSS outright (inline always wins) regardless of viewport.

## 2026-08-12 — Multi-page sheet music, Analysis page layout cleanup

**Multi-page sheet music** (new feature, scoped deliberately — see `Fixes/Fix — Multi-page sheet music (score_paths).md`):
- `takes.score_paths JSONB` migration (additive; `score_path` singular unchanged, still page 0).
- Upload modal accepts multiple score images (`multiple` file input), with a removable page-chip list.
- `analyze-performance` edge function accepts/validates/stores `scorePaths` (IDOR-checked same as the existing singular path); **deployed**.
- Analysis page: `scoreUrls`/`currentScorePage` state, flanking prev/next page arrows (only rendered for >1 page), "Page X of Y" label.
- **Scope limit, on purpose:** only page 0 is ever fed to the AI (Modal worker, `score_cache`, Claude vision) — that pipeline is untouched. Pages 1+ are stored/viewable with no measure markers. Extending measure-detection across pages is flagged as follow-up work, not attempted blind against a tuned production pipeline I can't fully test here.

**Layout cleanup** (user feedback: sheet music still looked small, wanted the "SESSION" label gone, and the back-button hover looked like a floating box instead of a full row):
- Removed the "SESSION" eyebrow label above the piece title.
- Score panel (`.scorePanel`) capped at `max-width: 620px` instead of stretching the full grid column — was leaving big empty gutters beside portrait-oriented images; that freed space is now where the page arrows live.
- `.backBtn` ("← All sessions") now breaks out of `.page`'s horizontal padding via a matching negative margin, so its hover fill is one continuous full-bleed row flush with the page edges instead of a rounded box inset from them.
- Full regression pass via Playwright against `/#/demo` (including a temporary synthetic 2-page take to exercise the new pager, reverted after verifying) — no console errors, page-lock/summary-toggle/mobile-fallback from earlier today all still intact.

## 2026-08-12 — Analysis page: sheet music no longer clipped, wider score panel

Root cause of "still too small": the score image was being scaled by HEIGHT only
(`.scoreImg { height:100%; width:auto }`), which for a wide-aspect image (the demo
route's clarinet photo, ~1.8:1) meant the rendered image was WIDER than its panel —
the `overflow-x:auto` fallback then silently cropped ~15% off each side rather than
showing the whole thing. That's what looked "small": you were only ever seeing the
cropped middle of it.

Fixed properly instead of just tuning numbers: the image now uses real "contain"
sizing (`max-width/max-height:100%` + auto) so it always shows in full, scaled by
whichever axis is more restrictive — for a typical portrait sheet-music image this
still fills the panel edge-to-edge exactly as before, only an unusually wide image
would ever letterbox. The catch: `.scoreImgWrap` now fills the whole panel (not
shrink-wrapped to the image), which used to be required so the marker/span overlay's
percentage positions lined up with the image — with a wrapper bigger than a
letterboxed image, they'd land in the letterbox gap instead. Fixed by measuring the
image's actual rendered box via a `ResizeObserver` (`scoreImgBox` state in
Analysis.jsx) and rendering the marker/span overlay as its own absolutely-positioned
layer sized to that measured box, not the wrapper — so markers stay correctly
aligned regardless of letterboxing, on any viewport.

Also gave the score panel more width (twoPanel: `400px` issues column → `340px`,
gap `20px` → `16px`, page max-width `1160` → `1200`, padding `32px` → `24px`
horizontal) since a wider panel needs to letterbox less often in practice.

Verified via Playwright: image bounding box sits fully inside its panel on both
axes now (previously overflowed left/right by ~150px combined), markers still land
on the correct spots, marker click still works, window scroll still locked, mobile
(<960px) fallback unaffected — confirmed by screenshot.

## 2026-08-12 — Analysis page: bigger sheet music, remove take dropdown, fix summary scrollbar gutter

Two more follow-ups on today's locked-layout work:

1. **Sheet music was fitting but rendering smaller than it needed to.** Removed the take-selector dropdown ("Take 5 · 72") from the session header per user decision (it let you switch between takes of the same piece from this page — that's still possible via Sessions/Takes, which deep-link into `/analysis?takeId=...`). Since it's gone, clicking a thread chip or deleting a take now auto-selects that thread's newest take (`setSelectedTakeId(thread.takes[0].id)`) instead of clearing to `null` — previously that null was fine because the dropdown let you immediately pick a take, but without it, clearing to null would've dead-ended on the "No session selected" empty state. Also shaved down `.page` padding, `.sessionHeader`/`.threadStrip`/`.demoBanner` margins, `.sessionTitle` font size, and `.panelHead`/`.scorePanelBody` padding — reclaimed enough height that the demo score image grew from ~491px to ~557px tall in an 900px-viewport test.
2. **Summary view's scrollbar was rendering flush against the score/strength cards' right edge** (`.scoreBreakdownRow` / `.strWeakRow` had zero right padding on their container, so the scrollbar thumb had nowhere to sit but on top of the cards). Added a 14px right-padding gutter to `.summarySection` — verified via Playwright that the container's right edge now sits 14px outside the cards' right edge instead of flush with it.

Follow-up on the locked-layout change earlier today. Two real bugs, one CSS tightening:

1. **The page could still scroll when the cursor wasn't over the sheet music or issues panel.** Root cause: `.page` was set to `height: 100vh`, but it renders inside AppShell's `#main-content` (`.main` in AppShell.module.css), which is ALSO `height: 100vh` with `overflow-y: auto` — and `.main` also contains a 56px sticky top bar above the page content. So actual content height inside `.main` was `56px + 100vh`, 56px taller than `.main` itself, and that 56px surplus is exactly what let you scroll from anywhere outside the two inner scroll regions. Fixed by changing `.page` to `height: calc(100vh - 56px)` so it exactly fills what's left after the top bar — verified via Playwright: `window.scrollY` no longer moves no matter where on the page you wheel.
2. **Sheet music was taller than its panel and needed a scrollbar to see all of it.** Root cause was two-fold: (a) `.twoPanel`'s implicit grid row had no `grid-template-rows`, so it auto-sized to its tallest child's *natural* content height (the full-res score image) instead of being capped at the available viewport height — added `grid-template-rows: minmax(0, 1fr)` to force the row (and both panels) to the container's actual height; (b) the JSX had an unstyled wrapper `<div>` between `.scorePanelBody` (flex container, definite height) and `.scoreImgWrap` (which needs `height: 100%` to scale the image to fit) — that extra div's own height was `auto`, breaking the percentage-height chain (a `height: 100%` against an indefinite/auto containing block resolves to `auto`, not a real constraint), so the image rendered at its full intrinsic size regardless. Fixed by giving that wrapper `style={{ display: 'contents' }}` so it doesn't generate a box and `.scoreImgWrap` becomes a direct flex item of `.scorePanelBody` again. Also caught and fixed a self-inflicted regression from the same edit pass: an earlier find-and-replace had accidentally deleted the `.scorePanel` rule itself.
3. Tightened header/thread-strip/banner spacing (smaller margins and padding) to reclaim vertical room for the sheet music, since it now has to fit entirely within the viewport with no scroll fallback.

All verified via a Playwright pass against `/#/demo`: sheet music image bounding box now sits fully inside its panel's bounding box (no clipping, no scrollbar needed), `window.scrollY` stays at 0 when wheeling over any part of the page, the issues list still scrolls independently, the summary view-toggle still works both directions, and the mobile (<960px) fallback still renders and scrolls normally.

## 2026-08-12 — Remove "Fix This Section", lock the Analysis page layout

Two requests:
- Dropped the "Fix This Section" card (component left in place, unused, in case it comes back) — removed its render block and the now-dead `FixThisSection` import, plus the `useRecordModal`/`setOpenRecord` wiring that only existed to feed it.
- The Analysis page no longer scrolls as a whole. `.page` is now a fixed `height: 100vh` flex column; everything above the two-panel body (demo banner, thread strip, session header) sits at natural height and never moves. A new `.lockedBody` wrapper fills the remaining space, and only the issues list inside it scrolls (`.issuesList { overflow-y: auto }` under a `.panelHead` that stays put) — the sheet music panel and session header are simply never in a scrolling container, so they can't move.
- Because the page can't scroll to `#summary-section` anymore, the nav arrow and the two session-header buttons ("Analysis" / "Jump to summary") now toggle an `inSummaryView` view-swap (inline `display:none` on whichever panel isn't active) instead of `scrollIntoView`. Dropped the `IntersectionObserver` that used to track scroll position for the arrow — it's a direct click-driven toggle now, reset to the analysis view whenever the selected take changes.
- Below 960px the locked/pinned layout is disabled entirely (`.page { height: auto }`, panels back to `position: static` / normal overflow) — falls back to the old scrolling single-column layout, since pinning doesn't make sense once the two panels stack.
- Verified via Playwright against `/#/demo`: window-level `mouse.wheel` no longer moves the session title or score panel; wheeling over the issues list scrolls only that list; the summary toggle swaps views correctly in both directions with the arrow icon flipping; no console errors.

## 2026-07-26 — Fix TDZ crash on Analysis page; require explicit session selection

The previous nav-arrow change ("Cannot access 'D' before initialization" in prod, minified) had a `useEffect` referencing `take?.id` in its dependency array before `const take = useMemo(...)` was declared later in the component — a temporal-dead-zone bug. Moved the effect to right after `take` is declared (next to the existing "must be after `take`" annotation comment pattern already used for the teacher-annotations effect).

Also changed take-selection: previously `take` always fell back to `takesForActiveThread[0]` even with no explicit selection, so bare `nav('/analysis')` (sidebar icon, Calendar, ProgressFeedback) silently showed your latest take with no way to tell it wasn't the one you meant to view. Now non-demo users must land via an explicit `?takeId=` (from Sessions/Takes/Home/Record) or pick one from the take dropdown; landing with no selection shows a "No session selected" prompt with "Select a session" / "Record a new take" actions instead. Demo mode (`isDemo`) is unaffected — it still auto-selects its sample take. Verified via Playwright against `/#/demo` (unauthenticated route, same Analysis component with `demo` prop) — arrow toggles direction on scroll, sheet music panel sticks at `top: 20px` while the issues panel scrolls past it, no console errors.

## 2026-07-26 — Analysis page: nav arrow to Summary, sticky sheet music panel

Three UI requests on the Analysis page:
- Added a floating circular orange arrow button, fixed to the viewport edge. Right-pointing (right edge) while viewing the analysis — click scrolls smoothly to `#summary-section`. Left-pointing (left edge) while viewing the summary — click scrolls back to `#analysis-top` (the session header, now given that id). A single toggling button driven by an `IntersectionObserver` on `#summary-section` (`inSummaryView` state), not two separately-rendered buttons — keeps "only one arrow visible at a time" trivially true. Hidden below 760px (no room on mobile).
- `.scorePanel` (sheet music) is now `position: sticky; top: 20px; align-self: start;`. Since `.twoPanel` already uses CSS Grid with `align-items: start`, the sticky panel's containing block is exactly as tall as the issues column next to it, so the sheet music stays pinned in place for the full duration of the issues panel scrolling past it — no nested scroll container needed, just one continuous page scroll with one column pinned. Reset to `position: static` under the existing `@media (max-width: 960px)` breakpoint (matches the existing `.issuesPanel` mobile reset), since a single-column mobile layout has nothing to pin against.

## 2026-07-26 — Cache the AI session summary (stop regenerating it on every page load)

Investigated cutting Claude API cost without touching analysis quality. Findings:
- Measured the two Sonnet calls' static instructional text directly (`read_score_notes_claude` ~250 tokens, `compare_and_coach_claude`'s coach_prompt ~280 tokens) — both are well under Sonnet 4.6's 2048-token minimum cacheable prefix, so adding `cache_control` there would not actually reduce cost today (would silently just not cache). Not implemented, to avoid selling a change with zero real effect.
- Score parsing (`read_score_notes_claude`) already only runs once per NEW piece thanks to existing DB-level score caching — already optimal, no further action.
- The practice plan (`analysis-webhook` → Haiku) was already generated once server-side and persisted to `takes.practice_plan` — already optimal.
- **Found the real leak:** the session summary (`analysis-summary` edge function → Haiku) had no persistence at all — it re-called Claude with identical inputs every single time a take's Analysis page was opened or reloaded, producing the same content over and over for zero benefit. This was pure waste, not a needed-for-accuracy call.

Fix: added `takes.ai_summary JSONB` (migration `20260726_add_ai_summary_to_takes.sql`, applied directly via `supabase db query` — the full `db push` is blocked by a pre-existing unrelated migration-history drift, not touched). Frontend now reads `take.ai_summary` first and skips the Claude call entirely if present; on a fresh generation, persists the result back to the take row so every subsequent open of that take is free. Same exact content as before — this only removes redundant regeneration.

## 2026-07-24 — Drop hedged issues, intonation titles = "Sharp"/"Flat", first-measure loop refinement

User feedback after DTW rollout: loop is much better, just a tiny miss at measure 20 (the piece's first measure) with a missing opening note. Plus two display requests.

### Loop: first-measure margin fix
The inward-shrink margin added earlier (2026-07-23c) delays a measure's start slightly to avoid bleeding the tail of a real previous measure — but the very FIRST playable measure has no previous measure to bleed from, so that delay only risked clipping the true opening note for no benefit. `measure_to_time_range` now skips the start margin when `m0 <= start_measure`; the end margin is unaffected. Verified: first measure's loop now starts at exactly 0.000 (no delay); later measures keep the protective margin.

### Drop unconfirmed ("possible") issues entirely
User: "get rid of any issues labeled as possible... I don't really want to see those." Tier B issues (error/timing) not corroborated by CREPE were previously shown with hedged language ("possible hesitation", "may have rushed"). Now dropped from the report entirely rather than hedged — `deduped_issues` is filtered to `confirmed=True` only before coaching, and the coaching prompt's hedging instruction was removed (replaced with "every issue below is CONFIRMED — state it as fact"). Tier A issues (dynamics, tone, posture, technique) are unaffected — they're always confirmed. Verified: an unconfirmed rhythm issue and an uncorroborated wrong-note issue are both dropped from the output; a confirmed dynamics issue survives.

### Intonation titles: "Sharp"/"Flat" only, cents + fix in the body
User: title should just say "flat" or "sharp"; cents + fix belongs in the description. Added a `direction` field threaded from the intonation-detection step through to the flag; flag assembly now force-overrides the title to `iss['direction'].capitalize()` for intonation issues regardless of what Claude wrote (the coaching prompt tells Claude this will happen, so it should focus effort on the body). The underlying `observed` text (used as both the Claude-visible evidence and the template fallback) now also includes a concrete embouchure/air-support fix hint per direction. Verified: titles are exactly "Sharp"/"Flat"; cents deviation and fix guidance are present in the body even via the template fallback path.

## 2026-07-23d — Note-content alignment (DTW) enabled for photo-based scores

User's proposal: instead of estimating measure boundaries from beat-counting (which drifts if a beat is ever missed/miscounted), match the ACTUAL PITCH SEQUENCE played against the score's note sequence — when that specific pattern of notes is heard, THAT determines the measure. The codebase already had exactly this (`dtw_align_to_score`, DTW-matching CREPE-detected pitches against the score's notes) — but it was gated to MusicXML scores only (`"music21" in score_source`). Every take in this project uses a PHOTO of the sheet music (Claude-vision-parsed), so DTW was never running; every take silently used the far more fragile beat-grid method instead.

- Two bugs stacked to cause this: (1) the gate excluded any non-MusicXML `score_source`; (2) even worse, a **successfully parsed** photo score never set a `source` field at all (`read_score_notes_claude`'s success return was missing it — only the partial-failure recovery path set `"claude_vision_partial"`), so even fixing (1) alone would not have activated DTW for a normal, fully-successful score read.
- Fixed both: `read_score_notes_claude` now sets `"source": "claude_vision"` on a successful parse. The alignment gate now accepts `music21` (≥4 notes) OR `claude_vision` (≥12 notes — a higher bar since photo-read notes are less precise per-note than MusicXML, though DTW's global warping path tolerates a few wrong ones).
- `dtw_align_to_score` now returns `[]` (not the unmodified input) when it declines — previously this returned events without a `measure` key, silently risking a KeyError downstream; now the caller explicitly falls back to beat-grid.
- `compare_and_coach_claude` gained a `dtw_verified` flag; when true, `time_to_measure`/`measure_to_time_range` check the DTW-built `alignment_ranges` FIRST — ahead of every beat-count/tempo-grid tier — since those ranges are validated against real pitch content, immune to the "one missed beat shifts everything after it" failure mode nothing else could fix.
- `alignment_method` (surfaced in the `backend` field on the take) is now tracked explicitly at the point of decision instead of recomputed later from a now-stale heuristic.
- Verified: DTW correctly aligns a Claude-vision-shaped score through a mid-piece tempo change (15 events → 5/5 measures, exact pitch match); declines cleanly (empty list, no crash) on too few notes; with `dtw_verified=True`, a flag's loop is correctly anchored to the real DTW-observed range instead of beat arithmetic; default (no DTW) path unchanged.

## 2026-07-23c — Loop shrinks inward from the beat estimate to stop bleeding into neighbors

User report: loop for "measure 24" captured the last two notes of measure 23; occasionally the loop also ran one measure past what the flag described. This is a real limit of beat-tracking on a monophonic, non-percussive instrument (clarinet) — no beat detector is perfect, and any single missed/extra detected beat earlier in the piece shifts every later index-based boundary by that much (an index-based mapping has no way to self-correct that). No further math on top of a slightly-off beat estimate can make it exactly right.

- `measure_to_time_range` now shrinks its computed window inward by up to 15% of one beat (capped at 250ms) on both the start and end — delays the loop's start slightly and pulls its end in slightly, so a small beat-estimation error can no longer include a neighboring measure's notes. Skipped if it would collapse an already-short window below 0.5s.
- This only affects the LOOP's playback window — `time_to_measure` (used for the measure label) is unchanged, so labels stay exact; only the audio played is conservatively narrowed.
- Verified: for a 120bpm/3/4 tempo-grid case, a single-measure window of [6.0,7.5]s trims to [6.075,7.425]s (75ms = 15% of the 0.5s beat) — exact match to hand calculation.

## 2026-07-23b — Fixed a hardcoded '4/4' that could silently override the real time signature

Found while investigating remaining loop-boundary imprecision: `NewRecordingModal.jsx` (the "Record & Analyze" modal, the actual submission flow used throughout this project) hardcoded `timeSig: '4/4'` with no way to change it — unlike `Record.jsx`, which already had a real, editable field. The worker DOES correct this later if it successfully reads the time signature off the score image (`bpm_int` override in `run_full_analysis`), but if that score-parsing step ever misses (image quality, an unusual layout, a partial parse), it silently falls back to the WRONG hardcoded 4/4 — beats-per-measure would be off by a third for a 3/4 piece like Procession of the Nobles, which throws every measure boundary off by the same proportion (a systematic error, not just estimation noise).

- Added a real "Time sig." field to `NewRecordingModal.jsx`, matching the existing Start/End measure fields, defaulting to 4/4 but user-editable.
- Edge function (`analyze-performance`) already forwarded `timeSig -> time_sig` correctly — no backend change needed here.
- This is a belt-and-suspenders fix layered on top of the score-based auto-detection, not a replacement for it — most takes should still auto-detect correctly; this closes the failure mode where they don't.

## 2026-07-23 — Loop boundaries now track the performance's real tempo, not an assumed constant one

After the frontend padding-duplicate fix, the loop could still under/over-play by a fraction of a measure. Root cause: even with exact math, the primary measure-boundary tiers (two-point linear anchor, uniform tempo grid) both assume a PERFECTLY CONSTANT tempo across the whole recording — real playing has natural tempo fluctuation (rubato, a march that isn't machine-metronomic), so a constant-tempo model's mid-piece measure boundaries drift away from where the performer actually played the barlines, even though the overall start/end were correct.

- Added `scaled_beat_times`: the REAL detected beat onsets (from CREPE's beat tracking — already computed for every take) rescaled by a single factor so the anchored last beat lands exactly on `anchor_time`. This captures the performance's actual tempo shape (which raw beat detection sees) while removing the accumulated drift a raw, unanchored beat count would have — best of both.
- Promoted this to the TOP-priority tier in both `time_to_measure` and `measure_to_time_range` (same array, same index math, used identically in both directions) — ahead of the two-point/tempo-grid tiers, which remain as fallbacks when no usable beat-time array exists.
- Verified: doesn't change measure NUMBERING (same labels as before across no-beat-times / beat-times-no-anchor / beat-times-with-anchor cases) — only refines the loop's time-window precision. Ran cleanly against a synthetic rubato scenario (tempo speeding up mid-piece) without errors.

## 2026-07-21e — Frontend loop had its OWN duplicate 3s-minimum padding bug

After 0ebac50 fixed the backend's over-padding, the loop still spilled into one extra unmarked measure (e.g. flag says "measures 20-22", audio also played 23). Root cause: `src/pages/Analysis.jsx`'s loop effect had a SEPARATE, frontend-only `MIN_LEN = 3` (3 seconds) floor in `resolveWindow()` — the same class of bug as the backend one, just duplicated on the client. A short passage (fast tempo or few measures) whose true duration was under 3s got stretched forward to 3s regardless of what the backend had already computed as the exact boundary.

- Removed the 3s floor; `resolveWindow()` now trusts the backend's own timestamp_start/timestamp_end as authoritative (it already has its own ~1s audibility floor) and only clamps to the real recording duration, with a negligible 0.3s guard against a literal zero-length window.
- Tightened the loop-back boundary check from the browser's `timeupdate` event (fires ~4x/sec, so playback could overshoot the end by up to ~250ms before being caught) to a `requestAnimationFrame` poll (~60x/sec) — the loop now snaps back within a few milliseconds of the true boundary instead of up to a quarter-second late, which for a short passage was enough to spill into the next measure.

## 2026-07-21d — Loop no longer bleeds into measures not mentioned in the flag

Regression from the previous loop fix (a2567cb): after switching the loop window to `measure_to_time_range()` (the exact inverse of the measure-label math), I still padded it with `max(est_measure_sec * span_measures, natural_len)`. `est_measure_sec` is a coarse GLOBAL estimate (median CREPE range duration, or a generic tempo fallback, clamped [1.2, 8.0]) — whenever it was larger than the true, precise duration of the specific labeled measure(s) (which `measure_to_time_range` already computes correctly), the loop got stretched past the measure's real end into neighboring measures the flag never mentions. This is exactly what "loop plays the wrong section" / "includes other measures not marked in the issue" was.

- Removed the `est_measure_sec`-based padding entirely. `measure_to_time_range`'s own output is now trusted as authoritative — it's already derived from the same tempo/anchor math as the label, so it's already correct.
- Replaced it with a tiny 1.0s absolute audibility floor (only extends a window that's pathologically short, e.g. a single measure at a very fast tempo) — this can add at most ~1s, never several seconds like before.
- Verified: a single measure at 180bpm (true duration 1.0s) now loops for exactly 1.0s with zero overrun (previously would've padded up toward the global estimate). A realistic 21-flag multi-issue scenario at 120bpm shows every single-measure loop at ~2.1s (matching the true ~2.0s/measure), none inflated.

## 2026-07-21c — Flag title and coaching body no longer cite different measures

Bug: a flag's title said "M.25" but its coaching body talked about "measure 28" and told the student to practice "measures 27 through 29". Cause: Claude writes the coaching title/body from Gemini's raw free-text `description`, and that text can contain GEMINI'S OWN (uncorrected) measure number — separate from the canonical measure we compute from the timestamp for the label/loop. The label was right; the body was quoting Gemini's wrong number straight out of the source text.

- Added `_canonicalize_measure_refs()`: rewrites every "measure N" / "m.N" / "measures N-M" / "measures N through M" reference inside an issue's `observed` text to the canonical measure(s) actually assigned to that flag, before it's ever shown to Claude. No-op for text that already cites the right number (e.g. our own CREPE-generated strings).
- Coaching prompt also now states explicitly that the given location is verified/authoritative and instructs Claude to ignore any differing number in the observed text.
- The issue location shown to Claude now includes the measure_end range (was single-measure only), so it can't lose track of a passage's span either.
- Verified: an issue whose Gemini description says "measure 28" / "measures 27 through 29" but whose canonical measure is 43 (or any other value) now has 100% of measure references in the coaching body rewritten to the canonical number — reproduced the exact screenshot scenario and confirmed the wrong numbers no longer appear.

## 2026-07-21b — Loop audio no longer disagrees with the measure label

Bug: the measure number shown on a flag could differ from what actually played when you hit Loop. Root cause: the loop's time window was built from the raw Gemini event timestamp plus a fixed 3.5s pad (and, for the no-timestamp path, could pad BACKWARD past the measure's start) — completely independent of the same-named measure boundaries used to derive the label. At normal/fast tempos (measures well under 3.5s) the loop routinely spilled into neighboring measures.

- Added `measure_to_time_range(m0, m1)` — the EXACT inverse of `time_to_measure`, using the identical priority tiers (two-point anchor → uniform tempo grid → beat count → alignment ranges → proportional) and the same closure state, so label and audio are two views of one mapping instead of two independently-computed values.
- Replaced `resolve_loop_range` (ad-hoc, backward-padding, fixed 3.5s floor) with this inverse function. The loop's start time is now always the labeled measure's true start; only the END may extend forward (never backward) when a measure is naturally short, capped at roughly one measure's estimated duration instead of 3.5s.
- Fixed the two-point anchor tier to use floor instead of round, matching the other tiers and making it exactly invertible (round() could disagree with its own inverse by up to half a measure).
- Verified: 20,000 random-timestamp probes against both the two-point and tempo-grid tiers — 0 invertibility failures (every timestamp's measure, when converted back to a time range, contains the original timestamp).

## 2026-07-20j — Reactive end-measure correction + trailing-silence anchor

- Self-corrects a small end-measure slip (e.g. user types 23 when they played to 24). Compares the user's `end_measure` against two independent estimates — the beat grid at the last playing moment, and Gemini's relative span. Overrides ONLY when both estimates agree with each other (within 1) and differ from the user by 1-2 measures. Large disagreements (e.g. beat-grid drift) never override the user.
- Two-point map now anchors the end to the last PLAYING moment (`anchor_time`), not the full recording duration — trailing silence no longer pulls the final note short of the end measure.
- Verified: user=23 → corrected to 24 (grid & Gemini agree); user=24 kept; user=37 kept even when the beat grid drifts to ~32; final note lands exactly on the end measure despite 2s of trailing silence.

## 2026-07-20i — Two-point measure anchoring (end measure was too low)

Piece ended at m.37 but analysis said m.32 — the tempo/beat grid under-counted because the estimated tempo was a bit low, stretching measures. Any single-anchor mapping (start only + tempo) is vulnerable to tempo/meter error.

- `time_to_measure` now prefers an EXACT two-point linear map: `[0, duration] → [start_measure, end_measure]`. Immune to tempo/meter estimation error; exact at both ends.
- End anchor priority: (1) user-provided `end_measure`; (2) estimate from Gemini's relative span — its absolute numbers may be offset but the gap between its first and last reported measure equals the true measure count, so `end ≈ start + (gemini_max − gemini_min)`; (3) fall back to tempo grid / beat count.
- Frontend: added an "End measure" field to `NewRecordingModal` (Record.jsx already had one). Edge function already mapped `endMeasure → end_measure`, so no edge change.
- Verified: start=20, last note at end → m.37 both with user end=37 and via Gemini-span estimate.

## 2026-07-20h — Fix measure drift toward the end (m.32 shown as m.37)

Measures were right early but ran too high by the end. The beat-grid mapping counted individual detected beats, and beat trackers over-detect in fast passages (sixteenth-note runs) — the extra beats accumulate, so late measures inflate.

- `time_to_measure` now uses a UNIFORM grid from the global tempo: `measure = start_measure + floor(t / (beats_per_measure * 60 / tempo_bpm))`. No spurious-beat accumulation, so the end measure stays correct. Falls back to beat-count, then alignment ranges, then proportional.
- Intonation flags now use the SAME mapping (from each event's timestamp) and anchor their loop on that timestamp — keeps CREPE and Gemini flags from drifting apart.
- Verified: start=20, 120bpm/(4/4), issue at 0:24 → m.32 (correct); raw beat-count would have drifted to ~35.

## 2026-07-20g — Fix "All Gemini models failed: empty response"

gemini-2.5 flash/pro are thinking models; thinking tokens count against maxOutputTokens. The heavy "examine every measure" prompt made them spend the entire 16384-token budget thinking and return an empty response (finishReason MAX_TOKENS) — both models failed → analysis failed.

- `generationConfig.thinkingConfig.thinkingBudget`: 0 for flash (disable thinking), 512 for pro (its minimum). Reserves the token budget for the actual JSON, and speeds up generation.
- Per-model fallback config: if `thinkingConfig` is rejected (400), retry that model without it at maxOutputTokens=40000 so thinking + JSON both fit.
- Empty-response handling: also accept a text part even if flagged as thought, and log `finishReason` + `usageMetadata` for diagnosis. Timeout 120s → 150s.

## 2026-07-20f — Measure numbers from the beat grid (stop trusting Gemini's photo reading)

Measure numbers were still wrong because we trusted Gemini's reading of printed numbers off a phone photo — fundamentally unreliable. Switched to a deterministic source.

- `compare_and_coach_claude` now derives every measure from the **beat grid**: `time_to_measure(t)` = `start_measure + (beats elapsed by t) // beats_per_measure`, using the CREPE `beat_times` and the same `bpm_int` CREPE uses. Deterministic, monotonic, anchored at the student's real start measure, and consistent with CREPE-numbered intonation flags. Gemini's own measure number is now only a fallback when an issue has no timestamp.
- Passage `measure_end` likewise derived from the end timestamp.
- Gemini's timestamp remains the trusted signal (it watched the video); its measure reading is no longer relied upon.
- Speed: removed the heavy "re-verify each measure number against the score" instructions from the Gemini prompt (no longer needed since we compute measures ourselves) — less model thinking, faster analysis.
- Verified: start=20, Gemini reports m.12/99/5 with correct timestamps → beat grid yields m.20/24/30.

## 2026-07-20e — Start-measure offset (analysis labeled measures too low)

Student set start measure = 20, but every flag came out ~8 measures too low (m.12 etc.). Cause: when a score image is provided, the Gemini prompt told it to read printed measure numbers but never said WHERE the recording starts — so Gemini assumed the top of the page and counted from there.

- Gemini prompt (has_score branch, now an f-string): explicitly states the recording BEGINS at measure `{start_measure}`, the first heard note is that measure, and no reported measure may be below it.
- Worker safety net: `compare_and_coach_claude` now takes `start_measure`; if Gemini's minimum reported measure is below it, shift ALL Gemini measures up by the offset (its relative spacing is right, only the base is wrong). Verified: start=20 + Gemini m.12/12-19/16 → m.20/20-27/24.

## 2026-07-20d — THE loop bug: inline ref callback re-seeking every render

The real cause of "loop is cut / very short / just wrong." Each flag's `<video>` used an **inline** `ref={el => { videoRef.current = el; el.currentTime = f.timestamp_start }}`. React re-invokes inline ref callbacks on **every render** (null, then the node). The loop effect called `setCurrentTime(t)` on every `timeupdate` (~4x/sec) → a render each time → the ref callback re-ran → `el.currentTime = timestamp_start` **yanked the video back to the flag start ~4x/sec**. The video never played more than a fraction of a second — and passages never progressed.

Fixes (`src/pages/Analysis.jsx`):
- Both `<video>` ref callbacks now **guard on node identity** (`if (!el || el === videoRef.current) return`) and seek only on a genuinely new node, via `loadedmetadata` — so re-renders no longer reset playback.
- Removed the `setCurrentTime(t)` call in the loop's `timeupdate` handler (the state was never read anywhere — pure render churn that drove the ref re-fire).
- Kept the earlier `ended`-handler + duration-clamp loop hardening.

**Gotcha:** never do side effects (especially `currentTime =`) in an inline ref callback that lives in a frequently-re-rendering subtree — it runs every render. Guard on node identity or use a stable/`useCallback` ref.

## 2026-07-20c — Loop fixes (too short + passages broken)

Loops were "very short" and passage loops didn't work at all. Two causes:
1. **Gemini timeline overrun** — Gemini sometimes reports timestamps past the real end of the recording (its tempo sense drifts). Late issues + passages got clamped to a broken ~2s sliver at the end.
2. Loops were too short (2s min < one measure) and the frontend player didn't handle a loop that reaches the end of the file.

Fixes:
- **Worker:** if Gemini's max timestamp exceeds the true duration, rescale its whole timeline proportionally back onto the recording (`piece_len / max_ts`). Min loop length 2.0 → **3.5s**; passages span their full range; `resolve_loop_range` min also 3.5s.
- **Frontend (`Analysis.jsx` loop effect):** clamp the loop window to the real duration (`video.duration`, falling back to stored `duration_seconds` for webm files that report `Infinity`), enforce a ≥3s window, and add an `ended` handler so a loop that reaches the end of the file seeks back instead of stopping (fixes passage loops).
- Verified: a 60s recording with a Gemini timeline running to 2:40 rescales correctly — all loops land inside the recording, ≥3.5s, ending passage at 53–60s.

## 2026-07-20b — Measure-range flags (mark whole passages)

Flags can now span a range of measures (e.g. "Measures 23–27") or the entire piece, not just one measure.
- Gemini schema/prompt: each issue may include optional `measure_end` + `time_end` for sustained passages; instructed to use a range when a problem persists across measures (up to the whole piece).
- Worker carries `measure_end`/`time_end_sec` through the canonical issue → flag, resolving the end measure the same way as the start (trust Gemini when reliable, else derive from the end timestamp).
- Loop window spans the whole passage: uses `time_end` when present, else extends by `est_measure_sec × span`. Single-measure issues unchanged (~2s).
- Frontend already supported `measure_end` (renders "Measures 23–27" in flag tag, list, and chat summary) — no UI change needed.
- Verified: passage m.23–27 → 20s loop; whole-piece m.1–40 dynamics → 160s loop; single measure → 2s, no range.

## 2026-07-20 — Whole-piece coverage (examine every played measure)

User wants every played measure examined and ALL issues surfaced (issue-only list, no "clean" rows).
- Gemini prompt rewritten to walk the recording **measure by measure** from first to last played measure, checking all 7 categories per measure, and to expect 10-20+ issues (not condense to a few).
- Gemini `maxOutputTokens` 8192 → **16384** so it can return many issues.
- Coaching call: coach up to **40** issues (was 16), `max_tokens` 8000 → 16000.
- Flag cap 14 → **40**.
- **Grouping disabled** — every measure with an issue is its own row (was collapsing recurring intonation/timing into "Recurring — N passages" headers, which hid coverage). Matches the per-measure list the user asked for.
- Verified: a 30-measure scenario yields 32 individual flags spanning m.1–29 with distinct loops across the whole recording, multiple issues per measure.

## 2026-07-18b — Timestamp-anchored placement (fix "everything on m.20")

Symptom after the Gemini-first rewrite: every flag showed on measure 20 and all loops played the same spot. Cause: Gemini frequently misreads printed measure numbers off the score photo and stamps every issue with the same (usually last) measure — then dedup by (measure, type) collapsed each category to one flag and every loop resolved to the same measure.

- **Placement now anchors on Gemini's timestamp, not its measure number.** New `time_to_measure()` maps each issue's "M:SS" to a measure via CREPE ranges (where accurate) or proportional distribution across the recording. Loops are built directly from the timestamp, so each issue gets a distinct, correct clip.
- **Reliability gate:** if Gemini reports a healthy spread of distinct measures, those are trusted as-is; only when its measures are clustered/degenerate do we derive the measure from the timestamp.
- **Degenerate-response repair:** if Gemini collapses everything onto one measure AND one timestamp, issues are distributed evenly across the recording by order.
- `time_to_measure` assumes the piece starts at measure 1 when the score parse is incomplete, so the "all last-measure" case still spreads.
- Stronger Gemini prompt: timestamps must be real, distinct, and span the whole recording; don't pile issues on one measure.
- Added diagnostic logging of Gemini's raw distinct-measure / distinct-timestamp counts.
- Verified with 3 scenarios (all-m20+varied-ts, fully degenerate, healthy-varied): issues spread across the piece with distinct loops; reliable measures preserved.

## 2026-07-18 — Analysis Coverage Rewrite (Gemini-first flags)

### Root problem
Analysis only surfaced ~5 issues clustered on 2-3 spots, loops played a single note, and second-half feedback vanished. Cause: the whole flag pipeline was gated on sparse CREPE alignment, and Claude acted as a funnel that dropped most of Gemini's findings.

### Fix — `modal_worker/worker.py` `compare_and_coach_claude` restructured
- **Gemini is now the primary flag author.** Note errors, timing, dynamics, tone, posture, and technique become flags **directly** from Gemini's structured output — one flag per reported issue. CREPE owns **intonation** (precise cents) and corroborates note/timing.
- **Claude no longer selects issues** — it only writes the coaching title + body for the fixed canonical list (indexed round-trip, template fallback if it drops any). It can't shrink coverage anymore.
- **Loops are passage-length**, anchored to Gemini's per-issue timestamp (new `parse_mmss_to_seconds` + `resolve_loop_range` with CREPE-range → Gemini-time → proportional fallback). No more single-note loops, no more snapping flags onto the few CREPE-aligned measures.
- **Partial score parses no longer drop second-half feedback** — Gemini flags beyond the parsed range are kept; `validate_gemini_measures` only rejects measure ≤ 0.
- **Grouping restricted** to intonation/timing (directional themes); wrong notes, dynamics, tone, posture, technique stay as distinct flags so each shows individually. Cap raised 12 → 14.
- `read_score_notes_claude` uses compact note field names so long scores fit the 8192-token budget.
- Verified with a synthetic 20-measure scenario (partial parse + cross-piece Gemini issues): flags now span m.1/3/9/14/18, all loops ≥2s, posture kept, "not visible" technique dropped.

## 2026-07-13 — Analysis Speed + Reliability Fixes

### Analysis pipeline parallelization
- CREPE audio analysis, Gemini video upload/eval, and score download now run **concurrently** with `ThreadPoolExecutor(max_workers=3)` in Modal worker
- Saves ~30-60 seconds per analysis by overlapping CREPE (~30-40s) with Gemini upload+poll (~60-90s) instead of running sequentially
- Deployed as Modal app version bump

### Analysis reliability fixes
- Fixed `FunctionsFetchError: Failed to send a request to the Edge Function` — switched all `supabase.functions.invoke()` calls to raw `fetch()` in `NewRecordingModal.jsx` and `Analysis.jsx`
- Fixed `Failed to fetch` / connection drop — edge function now returns in <1s after DB insert; all heavy work moved to `EdgeRuntime.waitUntil()` background task
- Fixed **Modal dispatch 404** — URL was `${modalUrl}/analyze_async` (wrong); changed to `${modalUrl}` (root path per `fastapi_endpoint`)
- Extended frontend polling from 60×4s (4 min) to 120×5s (10 min) — allows `job-status` self-heal to trigger and Modal to finish
- Improved error messages: upload failures show `Upload failed: <reason>` instead of generic error; timeout message now says "check back in a moment" rather than "try a shorter recording"

---

## 2026-07-01 — $7 Unlimited Plan, Score Caching, AI Practice Calendar

### Pricing
- Single **Mediant plan: $7/mo ($5/mo billed yearly)** replaces the two-tier model
- Unlimited recordings, full AI coaching, all features — no caps

### Cost optimizations (makes unlimited profitable)
- Switched Claude Sonnet → **Haiku 4.5** for score reading and coaching — 3-5× cheaper
- **Score caching**: parse PDF/image once, store in `score_cache` table, skip Claude call on repeat submissions → repeat analysis cost ~$0.018
- Gemini 2.5 Flash retained for audio (non-negotiable quality tier)

### AI Practice Plan
- After every completed analysis, Haiku generates a **5-day structured practice plan** from the flags
- Stored in `takes.practice_plan` JSONB
- Wired in `analysis-webhook` (Modal path) and `analyze-performance` (fallback path)

### Calendar page rebuilt
- Upcoming days show AI practice plan tasks (amber highlight + label + minute count in cell)
- Plan banner above calendar with one-sentence weekly summary
- Detailed day-by-day plan panel below grid with task cards (today highlighted, past days dimmed)

### DB migrations (apply in Supabase dashboard)
- `supabase/migrations/20260701_create_score_cache.sql`
- `supabase/migrations/20260701_add_practice_plan_to_takes.sql`

---

## 2026-06-30 — Teacher Features: Dashboard, Signup Role, Annotation Controls, MIDI Upload

### Teacher Dashboard (`/teacher`)
- New page with student list (active / pending), invite-by-email form, per-student take list
- Expand a take to see all AI flags with ✓ Approve / ✗ Reject / ✎ Edit / + Add controls
- Reject opens inline rejection-reason picker (6 options); Edit opens inline text fields
- All actions call `annotate-flags` edge function; annotations reload on each take open
- Non-teacher accounts see a "Teacher accounts only" guard screen

### Signup Role Selection
- "I am a…" Student/Teacher segmented toggle on the signup form
- Teacher accounts are written to `profiles.role` after signup
- Teachers redirect to `/teacher` automatically after account creation

### Teacher Nav Item
- "Students" link added to AppShell sidebar, visible only to `profile.role === 'teacher'`
- `AuthContext` now fetches and exposes the full `profile` row (role, display_name) — available via `const { profile } = useAuth()`

### Annotation Controls on Analysis Page
- When viewer is a teacher, each flag row shows a compact ✓ / ✗ / ✎ bar
- Reject opens inline reason picker; Edit opens inline correction form
- Annotations load on take switch, display badge on flagged row ("✓ approve", "✗ reject · wrong measure")
- Implemented as inline styles to avoid touching Analysis.module.css

### Reference MIDI Upload on Record Page
- Optional "Reference MIDI" drop zone added to Performance Details section
- After analysis polling completes, MIDI uploads to `reference-midi` bucket and writes to `reference_performances` table linked to the song's `song_id`
- Non-fatal — upload failure never blocks navigation to results

### Infrastructure prerequisite
User must run `supabase/migrations/20260630_*.sql` (5 files) and create the `reference-midi` storage bucket before any teacher features will work in production.

---

## 2026-06-29 — Real UI Redesign: Landing Structural Overhaul + Analysis Chat UX

### Landing Page — Structural Redesign (no more app mockups)
- **Removed** all fake app window/screenshot mockups from the landing page (hero + feature showcase)
- **Hero visual**: Replaced fake app window with an animated **waveform visualization** — 40 CSS-animated bars with coral-highlighted "flagged" bars and floating flag badges. Not a fake UI.
- **Marquee strip**: Added horizontal scrolling ticker between hero and stats ("PITCH ANALYSIS ◆ TIMING FEEDBACK ◆ DYNAMICS…")
- **How It Works**: Rebuilt from 3 identical side-by-side cards → **stacked editorial layout** with large coral step numbers, vertical divider lines, and full-width step rows
- **Coming Soon section**: Replaced "Feature Showcase" (which had a second app mockup) with a dashed-border "The full interface is on its way" section + early access CTA
- **Features**: Replaced 6-card identical grid → **two-column feature list** with icon + title + description rows and dividing lines

### Analysis Page — AI Chat Accessibility
- **Quick prompt chips**: Row of 5 pre-written questions above the sticky chat input — one click to ask instantly
- **"Ask Practa →" button**: Added to every flag card in the insights list — pre-fills the input with a specific question about that measure and issue
- **Flag context badge**: When a flag is selected, a teal badge appears in the input bar showing "m.12 · Timing" with ✕ to clear
- **Dynamic placeholder**: Input shows "Ask about Timing in m.12…" when a flag is active
- **Upload button**: Moved into the main sticky bar (was only in Session Summary tab)
- **Renamed**: "Ask Mediant" → "Ask Practa" everywhere; chat panel labeled "AI coach for this take"

---

## 2026-06-29 — Practapal Rebrand + Full UI Redesign

### Brand
- Renamed app from **Mediant** → **Practapal** throughout AppShell.jsx
- Updated all "Mediant home" aria-labels to "Practapal home"
- Updated mobile header wordmark and sidebar logo text

### Color System
- Replaced gold accent (`#bc9463`) with teal (`#159A86`) as primary accent
- Deep teal (`#0C5C52`) for backgrounds, headers, dark sections
- Coral (`#EE7B53`) as action/CTA color (record button, primary CTAs)
- Updated all CSS variables in `AppShell.module.css`: `--accent`, `--accent-bg`, `--accent-border`, `--gold`, `--hero-green`, shadow rgba values
- Mobile record button now uses coral with matching box-shadow

### Typography
- All serif fonts (Iowan Old Style, Palatino, Georgia) → **Arial, Helvetica, sans-serif** throughout Landing and AppShell
- Home page greeting title switched from serif 400 weight to Arial 700

### Landing Page — Complete Rebuild
Added full website sections:
- **Hero**: Dark teal background, large Arial Bold headline, product mockup with live sheet music SVG and flag cards
- **Stats bar**: 4 trust metrics (analyses run, musicians, instruments, recommend rate)
- **How it works**: 3-step numbered cards
- **Feature showcase**: Split layout with app UI mockup showing score + flags + Loop buttons
- **Features grid**: 6 feature cards (pitch, timing, dynamics, loop, score, progress)
- **Testimonials**: 3 quote cards on dark teal background
- **Pricing**: Free + Pro tiers with feature lists
- **FAQ**: 5 accordion items with toggle interaction
- **CTA strip**: Coral background, high contrast
- **Footer**: 4-column layout (brand, product, tools, company) on dark background

### Concepts Delivered
- `agent_workspace/concepts/landing-concept.html` — landing page mockup
- `agent_workspace/concepts/app-concept.html` — app interior mockup (Home, Analysis, New Take)

## 2026-06-30 — AI Model Accuracy Polish

### modal_worker/worker.py

**Posture + Technique detection (new)**
- Gemini prompt restructured: now asks for 7 mandatory categories — 5 audio (intonation, rhythm, wrong notes, dynamics, tone) + 2 visual (posture, technique)
- New `_technique_visual_guidance(instrument)` returns per-instrument visual observation guidance (bow contact point for strings, hand shape for piano, embouchure for winds, etc.)
- `evaluate_with_gemini` return dict now includes `posture_issues` and `technique_issues`; "not visible" placeholders are filtered before reaching Claude
- `build_gemini_block` includes posture/technique in the evidence handed to Claude

**Wrong note pre-computation (new)**
- New `find_wrong_note_candidates(aligned, score)`: compares each CREPE event's MIDI pitch to all expected notes in its assigned measure; events ≥2 semitones from every expected note are flagged as wrong note candidates (up to 6)
- Candidates merged into the evidence block alongside CREPE intonation/timing candidates

**Claude coaching improvements**
- Upgraded `compare_and_coach_claude` from `claude-haiku-4-5-20251001` → `claude-sonnet-4-6` (max_tokens 2000 → 3000)
- `allowed_types` expanded: added `posture` and `technique`
- Flag cap increased from 6 → 8; prompt now requests "4–8 issues"
- Explicit priority order in prompt: wrong notes → intonation → posture → technique → rhythm/dynamics/articulation
- Posture/technique dedup is global (one of each per analysis), not per-measure

**Deployed**: `modal deploy modal_worker/worker.py` — both endpoints healthy

### Bug Fix — cents_offset clamp order (same session)

- **Bug**: cents_offset was computed AFTER the MIDI range clamp (max 36, min 96), producing values like -500¢ for low bass notes
- **Fix**: compute cents from pre-clamp `midi_raw`, then clamp separately for pitch name display
- **Tested**: 3 live runs on Modal endpoint — all 22 events show cents in [-40, +37]¢ range, 0 variance across runs
