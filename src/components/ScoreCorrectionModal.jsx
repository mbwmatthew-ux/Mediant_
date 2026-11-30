import { useEffect, useRef, useState } from 'react'
import { OpenSheetMusicDisplay } from 'opensheetmusicdisplay'
import { supabase } from '../lib/supabase'
import styles from './ScoreCorrectionModal.module.css'

/*
 * Score-correction workflow (see "MEDIANT — Make Sheet-Music Corrections
 * Possible"). Opened from an existing take's Analysis view when the
 * recognized sheet music got something wrong — the score-review
 * checkpoint (ScoreReviewModal) only ever lets a student approve/reject
 * a transcription, with no way to fix one. This component is the repair
 * path: either replace it with a verified MusicXML/MXL file, or edit the
 * recognized measures directly (pitch, duration, rest, articulation,
 * dynamic — never a full notation editor, just a plain editable list per
 * measure). Both paths end at the same re-preview + "use for grading"
 * confirmation step, reusing the same approve call ScoreReviewModal uses
 * (supabase/functions/review-score) — a correction is never treated as
 * approved just by being submitted.
 */

function emptyNote() {
  return { pitch: '', duration_beats: 1, is_rest: false, articulation: '', dynamic: '' }
}

async function authHeaders() {
  const { data: { session } } = await supabase.auth.getSession()
  return {
    'Content-Type': 'application/json',
    'Authorization': `Bearer ${session?.access_token}`,
    'apikey': import.meta.env.VITE_SUPABASE_ANON_KEY,
  }
}

async function callCorrectScore(body) {
  const resp = await fetch(
    `${import.meta.env.VITE_SUPABASE_URL}/functions/v1/correct-score`,
    { method: 'POST', headers: await authHeaders(), body: JSON.stringify(body) },
  )
  const result = await resp.json()
  if (!resp.ok || result.error) throw new Error(result.error || 'Something went wrong.')
  return result
}

export default function ScoreCorrectionModal({
  scorePath, scorePaths, canReanalyze, onCorrected, onReanalyze, onClose,
  // True when this is opened before any take/report exists yet (a
  // first-time upload the automatic read rejected) -- the 'done' screen's
  // default copy ("this doesn't change the report you're already looking
  // at") assumes an existing report, which is wrong in that context.
  noPriorReport = false,
}) {
  // choose -> upload | edit -> preview ; any screen can fall back to error
  const [screen, setScreen] = useState('choose')
  const [errorMsg, setErrorMsg] = useState('')
  const [busy, setBusy] = useState(false)

  const [replacementFile, setReplacementFile] = useState(null)

  const [measures, setMeasures] = useState(null)

  const [previewMusicxml, setPreviewMusicxml] = useState(null)
  const osmdHostRef = useRef(null)

  useEffect(() => {
    if (screen !== 'preview' || !previewMusicxml || !osmdHostRef.current) return
    let destroyed = false
    ;(async () => {
      const osmd = new OpenSheetMusicDisplay(osmdHostRef.current, {
        autoResize: true, backend: 'svg',
        drawTitle: false, drawComposer: false, drawCredits: false,
        drawPartNames: false, drawMeasureNumbers: true, measureNumberInterval: 4,
      })
      try {
        await osmd.load(previewMusicxml)
        if (!destroyed) osmd.render()
      } catch { /* leave the panel empty rather than throw */ }
    })()
    return () => { destroyed = true }
  }, [screen, previewMusicxml])

  async function startEdit() {
    setBusy(true)
    setErrorMsg('')
    try {
      const result = await callCorrectScore({ scorePath, scorePaths, mode: 'fetch_current' })
      // An empty result means nothing was ever successfully recognized for
      // this score (e.g. the automatic read rejected it outright) -- not
      // an error. Seed one blank measure so there's still something to
      // build from, rather than dead-ending with nothing to edit.
      const seedMeasures = result.measures?.length ? result.measures : [{ number: 1, notes: [] }]
      setMeasures(seedMeasures.map(m => ({
        number: m.number,
        notes: (m.notes || []).map(n => ({
          pitch: n.is_rest ? '' : (n.pitch || ''),
          duration_beats: n.duration_beats ?? 1,
          is_rest: Boolean(n.is_rest),
          articulation: n.articulation || '',
          dynamic: n.dynamic || '',
        })),
      })))
      setScreen('edit')
    } catch (err) {
      setErrorMsg(err.message)
      setScreen('error')
    } finally {
      setBusy(false)
    }
  }

  function updateNote(mi, ni, patch) {
    setMeasures(prev => prev.map((m, i) => i !== mi ? m : {
      ...m, notes: m.notes.map((n, j) => j !== ni ? n : { ...n, ...patch }),
    }))
  }
  function addNote(mi) {
    setMeasures(prev => prev.map((m, i) => i !== mi ? m : { ...m, notes: [...m.notes, emptyNote()] }))
  }
  function removeNote(mi, ni) {
    setMeasures(prev => prev.map((m, i) => i !== mi ? m : { ...m, notes: m.notes.filter((_, j) => j !== ni) }))
  }
  function removeMeasure(mi) {
    setMeasures(prev => prev.filter((_, i) => i !== mi))
  }
  function insertMeasureAfter(mi) {
    setMeasures(prev => {
      const nextNumber = (prev[mi]?.number ?? 0) + 1
      const copy = [...prev]
      copy.splice(mi + 1, 0, { number: nextNumber, notes: [emptyNote()] })
      return copy
    })
  }
  function setMeasureNumber(mi, value) {
    const n = parseInt(value, 10)
    setMeasures(prev => prev.map((m, i) => i !== mi ? m : { ...m, number: Number.isFinite(n) ? n : m.number }))
  }

  async function submitEdit() {
    setBusy(true)
    setErrorMsg('')
    try {
      const payloadMeasures = measures.map(m => ({
        number: m.number,
        notes: m.notes.map(n => ({
          pitch: n.is_rest ? null : (n.pitch.trim() || null),
          duration_beats: Number(n.duration_beats),
          is_rest: n.is_rest,
          articulation: n.articulation.trim() || null,
          dynamic: n.dynamic.trim() || null,
        })),
      }))
      const result = await callCorrectScore({ scorePath, scorePaths, mode: 'manual_edit', measures: payloadMeasures })
      setPreviewMusicxml(result.musicxml)
      setScreen('preview')
    } catch (err) {
      setErrorMsg(err.message)
    } finally {
      setBusy(false)
    }
  }

  async function uploadReplacementAndSubmit() {
    if (!replacementFile) return
    setBusy(true)
    setErrorMsg('')
    try {
      const { data: { user } } = await supabase.auth.getUser()
      if (!user) throw new Error('Your session has expired. Please log in again.')
      const safeName = replacementFile.name.replace(/[^a-zA-Z0-9._-]/g, '-')
      if (!/\.(musicxml|xml|mxl)$/i.test(safeName)) {
        throw new Error('Please choose a MusicXML (.musicxml/.xml) or compressed MXL (.mxl) file.')
      }
      const digest = await crypto.subtle.digest('SHA-256', await replacementFile.arrayBuffer())
      const hash = Array.from(new Uint8Array(digest)).map(b => b.toString(16).padStart(2, '0')).join('').slice(0, 32)
      const replacementPath = `${user.id}/scores/${hash}-${safeName}`
      const { error: uploadErr } = await supabase.storage
        .from('sheet-music')
        .upload(replacementPath, replacementFile, {
          contentType: replacementFile.type || 'application/octet-stream', upsert: false,
        })
      const isDuplicate = uploadErr && (
        uploadErr.statusCode === '409' || uploadErr.statusCode === 409 ||
        /already exists|duplicate|resource already/i.test(uploadErr.message || '')
      )
      if (uploadErr && !isDuplicate) throw new Error(`Upload failed: ${uploadErr.message}`)

      const result = await callCorrectScore({ scorePath, scorePaths, mode: 'replace_file', replacementPath })
      setPreviewMusicxml(result.musicxml)
      setScreen('preview')
    } catch (err) {
      setErrorMsg(err.message)
    } finally {
      setBusy(false)
    }
  }

  async function handleReanalyzeClick() {
    setBusy(true)
    setErrorMsg('')
    try {
      await onReanalyze?.()
      onCorrected?.()
    } catch (err) {
      setErrorMsg(err.message || 'Could not start re-analysis.')
    } finally {
      setBusy(false)
    }
  }

  async function confirmApproved() {
    setBusy(true)
    setErrorMsg('')
    try {
      const resp = await fetch(
        `${import.meta.env.VITE_SUPABASE_URL}/functions/v1/review-score`,
        { method: 'POST', headers: await authHeaders(), body: JSON.stringify({ scorePath, scorePaths, decision: 'approved' }) },
      )
      const result = await resp.json()
      if (!resp.ok || result.error) throw new Error(result.error || 'Could not confirm your correction.')
      setScreen('done')
    } catch (err) {
      setErrorMsg(err.message)
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className={styles.backdrop} onClick={e => e.target === e.currentTarget && onClose?.()}>
      <div className={styles.panel}>
        <div className={styles.header}>
          <h2 className={styles.title}>Fix the sheet music</h2>
          <button className={styles.closeBtn} onClick={onClose} aria-label="Close">×</button>
        </div>

        {screen === 'choose' && (
          <div className={styles.chooseGrid}>
            <p className={styles.instructions}>
              If Mediant misread a note, rest, or measure boundary on this piece, you
              can fix it here. The correction replaces what grading uses for this
              score — you'll confirm it before it takes effect.
            </p>
            <div className={styles.chooseOptions}>
              <button className={styles.optionCard} onClick={() => setScreen('upload')}>
                <span className={styles.optionTitle}>Upload a corrected file</span>
                <span className={styles.optionHint}>Have a MusicXML or MXL file of this piece? This is the most reliable fix.</span>
              </button>
              <button className={styles.optionCard} onClick={startEdit} disabled={busy}>
                <span className={styles.optionTitle}>Edit the notes directly</span>
                <span className={styles.optionHint}>Fix specific measures — wrong pitches, missing rests, or a merged measure.</span>
              </button>
            </div>
          </div>
        )}

        {screen === 'upload' && (
          <div className={styles.uploadScreen}>
            <p className={styles.instructions}>
              Choose a MusicXML (.musicxml/.xml) or compressed MXL (.mxl) file for this piece.
            </p>
            <input
              type="file" accept=".musicxml,.xml,.mxl"
              onChange={e => setReplacementFile(e.target.files?.[0] ?? null)}
              className={styles.fileInput}
            />
            <div className={styles.actions}>
              <button className={styles.secondaryBtn} onClick={() => setScreen('choose')} disabled={busy}>Back</button>
              <button className={styles.primaryBtn} onClick={uploadReplacementAndSubmit} disabled={busy || !replacementFile}>
                {busy ? 'Reading your file…' : 'Use this file'}
              </button>
            </div>
          </div>
        )}

        {screen === 'edit' && measures && (
          <div className={styles.editScreen}>
            <p className={styles.instructions}>
              Edit any note below. Leave pitch blank and check "Rest" for a rest.
              Use "Insert measure after" to add a measure Mediant missed, or
              "Remove" to delete one it fabricated or merged incorrectly.
            </p>
            <div className={styles.measureList}>
              {measures.map((m, mi) => (
                <div key={mi} className={styles.measureCard}>
                  <div className={styles.measureCardHead}>
                    <label className={styles.measureNumberLabel}>
                      Measure
                      <input type="number" className={styles.measureNumberInput}
                        value={m.number} onChange={e => setMeasureNumber(mi, e.target.value)} />
                    </label>
                    <button className={styles.smallDangerBtn} onClick={() => removeMeasure(mi)}>Remove measure</button>
                  </div>
                  {m.notes.map((n, ni) => (
                    <div key={ni} className={styles.noteRow}>
                      <input type="text" className={styles.pitchInput} placeholder="e.g. C#4"
                        disabled={n.is_rest} value={n.pitch}
                        onChange={e => updateNote(mi, ni, { pitch: e.target.value })} />
                      <label className={styles.restLabel}>
                        <input type="checkbox" checked={n.is_rest}
                          onChange={e => updateNote(mi, ni, { is_rest: e.target.checked })} />
                        Rest
                      </label>
                      <input type="number" step="0.25" min="0.25" className={styles.durationInput}
                        value={n.duration_beats} onChange={e => updateNote(mi, ni, { duration_beats: e.target.value })} />
                      <span className={styles.unitLabel}>beats</span>
                      <input type="text" className={styles.metaInput} placeholder="articulation"
                        value={n.articulation} onChange={e => updateNote(mi, ni, { articulation: e.target.value })} />
                      <input type="text" className={styles.metaInput} placeholder="dynamic"
                        value={n.dynamic} onChange={e => updateNote(mi, ni, { dynamic: e.target.value })} />
                      <button className={styles.smallDangerBtn} onClick={() => removeNote(mi, ni)}>×</button>
                    </div>
                  ))}
                  <div className={styles.measureCardFoot}>
                    <button className={styles.smallBtn} onClick={() => addNote(mi)}>+ Note</button>
                    <button className={styles.smallBtn} onClick={() => insertMeasureAfter(mi)}>Insert measure after</button>
                  </div>
                </div>
              ))}
            </div>
            <div className={styles.actions}>
              <button className={styles.secondaryBtn} onClick={() => setScreen('choose')} disabled={busy}>Back</button>
              <button className={styles.primaryBtn} onClick={submitEdit} disabled={busy}>
                {busy ? 'Rendering…' : 'Preview correction'}
              </button>
            </div>
          </div>
        )}

        {screen === 'preview' && (
          <div className={styles.previewScreen}>
            <p className={styles.instructions}>
              Here's what your correction looks like. Confirm it to use it for grading —
              Mediant won't grade a new take against it until you do.
            </p>
            <div className={styles.osmdHost} ref={osmdHostRef} />
            <div className={styles.actions}>
              <button className={styles.secondaryBtn} onClick={onClose} disabled={busy}>Not yet</button>
              <button className={styles.primaryBtn} onClick={confirmApproved} disabled={busy}>
                {busy ? 'Saving…' : 'Looks right — use for grading'}
              </button>
            </div>
          </div>
        )}

        {screen === 'done' && (
          <div className={styles.message}>
            <p className={styles.doneTitle}>Correction saved and approved.</p>
            <p>
              {noPriorReport
                ? "Mediant will use this transcription for your analysis — you can continue now."
                : (<>
                    Mediant will use this corrected transcription starting with your next
                    analysis of this piece. <strong>This doesn't change the report you're
                    already looking at</strong> — it was graded against the score as it
                    stood at the time.
                  </>)}
            </p>
            {canReanalyze ? (
              <div className={styles.actions}>
                <button className={styles.secondaryBtn} onClick={onCorrected} disabled={busy}>Done for now</button>
                <button className={styles.primaryBtn} onClick={handleReanalyzeClick} disabled={busy}>
                  {busy ? 'Starting…' : 'Re-analyze this performance now'}
                </button>
              </div>
            ) : (
              <button className={styles.primaryBtn} onClick={onCorrected}>
                {noPriorReport ? 'Continue' : 'Done'}
              </button>
            )}
          </div>
        )}

        {screen === 'error' && (
          <div className={styles.message}>
            <p>{errorMsg}</p>
            <button className={styles.secondaryBtn} onClick={() => setScreen('choose')}>Back</button>
          </div>
        )}

        {errorMsg && screen !== 'error' && (
          <p className={styles.inlineError}>{errorMsg}</p>
        )}
      </div>
    </div>
  )
}
