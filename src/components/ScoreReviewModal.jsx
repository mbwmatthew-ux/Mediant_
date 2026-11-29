import { useEffect, useRef, useState } from 'react'
import { OpenSheetMusicDisplay } from 'opensheetmusicdisplay'
import { supabase } from '../lib/supabase'
import styles from './ScoreReviewModal.module.css'

/*
 * Score-review checkpoint (see "MEDIANT — Implement Score Verification
 * Before Grading"). Shown when analyze-performance refuses a submission
 * with code: 'score_review_required' — an image/PDF score that hasn't
 * been reviewed (or was previously rejected) yet. Calls preview-score to
 * get the recognized notation as MusicXML, renders it with OSMD next to
 * the student's own original upload (both already-existing patterns,
 * reused verbatim from PieceDetailPanel.jsx), and records the student's
 * approve/reject decision via review-score. Never built as a notation
 * editor — this is read-only comparison, nothing here edits notation.
 */
export default function ScoreReviewModal({
  scorePath, scorePaths, scoreFiles, instrument, startMeasure,
  onApproved, onRejected, onClose,
}) {
  const osmdHostRef = useRef(null)
  const osmdRef = useRef(null)
  const [phase, setPhase] = useState('loading') // loading | ready | unrenderable | error
  const [musicxml, setMusicxml] = useState(null)
  const [bypassReason, setBypassReason] = useState(null)
  const [suspectMeasures, setSuspectMeasures] = useState([])
  const [errorMsg, setErrorMsg] = useState('')
  const [deciding, setDeciding] = useState(false)
  const [fileURL, setFileURL] = useState(null)

  // Original uploaded page, first one only — same local-thumbnail pattern
  // NewRecordingModal already keeps for scoreFiles.
  useEffect(() => {
    const file = scoreFiles?.[0]
    if (!file) return
    const url = URL.createObjectURL(file)
    setFileURL(url)
    return () => URL.revokeObjectURL(url)
  }, [scoreFiles])

  useEffect(() => {
    let cancelled = false
    async function run() {
      try {
        const { data: { session } } = await supabase.auth.getSession()
        const resp = await fetch(
          `${import.meta.env.VITE_SUPABASE_URL}/functions/v1/preview-score`,
          {
            method: 'POST',
            headers: {
              'Content-Type': 'application/json',
              'Authorization': `Bearer ${session?.access_token}`,
              'apikey': import.meta.env.VITE_SUPABASE_ANON_KEY,
            },
            body: JSON.stringify({ scorePath, scorePaths, instrument, startMeasure }),
          },
        )
        const result = await resp.json()
        if (cancelled) return

        if (!resp.ok || result.error) {
          setErrorMsg(result.error || 'Could not read this score right now.')
          setPhase('error')
          return
        }
        if (result.reviewStatus === 'approved') {
          // Auto-decided (MusicXML/MXL bypass, or re-check landed on an
          // already-approved row) — nothing for the student to confirm.
          onApproved?.()
          return
        }
        if (!result.renderable || !result.musicxml) {
          setBypassReason(result.bypassReason)
          setPhase('unrenderable')
          return
        }
        setMusicxml(result.musicxml)
        setSuspectMeasures(
          Array.isArray(result.parsedNotes?.suspected_omitted_measures)
            ? result.parsedNotes.suspected_omitted_measures
            : [],
        )
        setPhase('ready')
      } catch (err) {
        if (!cancelled) {
          setErrorMsg(err.message || 'Something went wrong.')
          setPhase('error')
        }
      }
    }
    run()
    return () => { cancelled = true }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  useEffect(() => {
    if (phase !== 'ready' || !musicxml || !osmdHostRef.current) return
    let destroyed = false
    ;(async () => {
      const osmd = new OpenSheetMusicDisplay(osmdHostRef.current, {
        autoResize: true, backend: 'svg',
        drawTitle: false, drawComposer: false, drawCredits: false,
        drawPartNames: false, drawMeasureNumbers: true, measureNumberInterval: 4,
      })
      osmdRef.current = osmd
      try {
        await osmd.load(musicxml)
        if (!destroyed) osmd.render()
      } catch { /* leave the panel empty rather than throw */ }
    })()
    return () => { destroyed = true }
  }, [phase, musicxml])

  async function decide(decision) {
    setDeciding(true)
    try {
      const { data: { session } } = await supabase.auth.getSession()
      const resp = await fetch(
        `${import.meta.env.VITE_SUPABASE_URL}/functions/v1/review-score`,
        {
          method: 'POST',
          headers: {
            'Content-Type': 'application/json',
            'Authorization': `Bearer ${session?.access_token}`,
            'apikey': import.meta.env.VITE_SUPABASE_ANON_KEY,
          },
          body: JSON.stringify({ scorePath, scorePaths, decision }),
        },
      )
      const result = await resp.json()
      if (!resp.ok || result.error) throw new Error(result.error || 'Could not record your decision.')
      if (decision === 'approved') onApproved?.()
      else onRejected?.()
    } catch (err) {
      setErrorMsg(err.message || 'Could not record your decision. Please try again.')
      setDeciding(false)
    }
  }

  return (
    <div className={styles.backdrop} onClick={e => e.target === e.currentTarget && onClose?.()}>
      <div className={styles.panel}>
        <div className={styles.header}>
          <h2 className={styles.title}>Review recognized sheet music</h2>
          <button className={styles.closeBtn} onClick={onClose} aria-label="Close">×</button>
        </div>

        {phase === 'loading' && (
          <div className={styles.loading}>
            <div className={styles.spinner} />
            <p>Reading your sheet music…</p>
          </div>
        )}

        {phase === 'error' && (
          <div className={styles.message}>
            <p>{errorMsg}</p>
            <button className={styles.secondaryBtn} onClick={onClose}>Close</button>
          </div>
        )}

        {phase === 'unrenderable' && (
          <div className={styles.message}>
            <p>
              We couldn't produce a reliable preview of this page's notation
              {bypassReason ? '' : " — it may be too unclear or incomplete to read accurately"}.
              Grading can't be confirmed against it.
            </p>
            <p className={styles.hint}>
              Try a clearer, flatter photo of the page, or upload a MusicXML/MXL file instead.
            </p>
            <button className={styles.primaryBtn} onClick={() => onRejected?.()}>
              Choose a different file
            </button>
          </div>
        )}

        {phase === 'ready' && (
          <>
            <p className={styles.instructions}>
              Compare what Mediant recognized (right) against your own sheet music (left).
              If the notes and measures don't match, pick "Doesn't match" and upload a clearer
              photo or a MusicXML/MXL file — we won't grade a take against a score you haven't confirmed.
            </p>
            {suspectMeasures.length > 0 && (
              <p className={styles.suspectWarning}>
                Double-check measure{suspectMeasures.length > 1 ? 's' : ''}{' '}
                {suspectMeasures.join(', ')} against your printed music — Mediant read{' '}
                {suspectMeasures.length > 1 ? 'them' : 'it'} as rest{suspectMeasures.length > 1 ? 's' : ''},
                but another independent check on the same image found signs of real notes there.
                If your copy shows notes instead, pick "Doesn't match" and fix it with the
                correction tool after this take is graded.
              </p>
            )}
            <div className={styles.compareGrid}>
              <div className={styles.pane}>
                <p className={styles.paneLabel}>Your upload</p>
                {fileURL && (
                  scoreFiles?.[0]?.type === 'application/pdf'
                    ? <embed src={fileURL} type="application/pdf" width="100%" height="520px" style={{ borderRadius: 6 }} />
                    : <img src={fileURL} alt="Uploaded sheet music" style={{ width: '100%', borderRadius: 6, display: 'block' }} />
                )}
              </div>
              <div className={styles.pane}>
                <p className={styles.paneLabel}>What Mediant recognized</p>
                <div ref={osmdHostRef} className={styles.osmdHost} />
              </div>
            </div>
            <div className={styles.actions}>
              <button className={styles.secondaryBtn} disabled={deciding} onClick={() => decide('rejected')}>
                Doesn't match
              </button>
              <button className={styles.primaryBtn} disabled={deciding} onClick={() => decide('approved')}>
                Looks right — use for grading
              </button>
            </div>
          </>
        )}
      </div>
    </div>
  )
}
