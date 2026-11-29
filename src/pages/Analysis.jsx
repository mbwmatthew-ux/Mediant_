import { Fragment, useEffect, useRef, useState, useCallback, useMemo } from 'react'
import { useNavigate, useSearchParams } from 'react-router-dom'
import { supabase } from '../lib/supabase'
import { useAuth } from '../context/AuthContext'
import AnalysisOnboarding from '../components/AnalysisOnboarding'
import { useReferenceAudio } from '../hooks/useReferenceAudio'
import ReferenceAudioControls from '../components/ReferenceAudioControls'
import ScoreCorrectionModal from '../components/ScoreCorrectionModal'
import styles from './Page.module.css'
import aStyles from './Analysis.module.css'
import { playTick, playPop, playNav } from '../utils/sounds'

function capitalize(s) { return s ? s[0].toUpperCase() + s.slice(1) : s }

// "MEDIANT -- Finalize Sheet-Music Correction": a REAL, confirmed gap found
// while verifying this feature end-to-end. analyze-performance's score-
// review gate (scoreNeedsReview) only applies when the request's own
// scoreMimeType matches /pdf|image/i -- but the existing follow-up-take
// upload flow (handleFileUpload, below) never sent scoreMimeType at all,
// so the gate silently never ran for ANY follow-up take, correction or
// not. This infers it from the score's own file extension (the same
// signal isVisualScore/isPdfScore already use elsewhere in this file),
// so a corrected-but-not-yet-re-approved score is actually blocked, not
// just blocked when a client happens to remember to pass the mime type.
function inferScoreMimeType(scorePath) {
  const p = (scorePath || '').toLowerCase()
  if (p.endsWith('.pdf')) return 'application/pdf'
  const m = p.match(/\.(jpe?g|png|webp|heic)$/)
  return m ? `image/${m[1] === 'jpg' ? 'jpeg' : m[1]}` : undefined
}

/**
 * Render the coach's explanation text: paragraphs on blank lines, **bold** for
 * the section labels the Explain prompt asks for. Deliberately tiny — this is
 * one known text shape from our own prompt, not arbitrary markdown, so pulling
 * in a markdown library would be weight for nothing. Everything is rendered as
 * text nodes, never dangerouslySetInnerHTML.
 */
function renderExplainText(text) {
  return String(text || '')
    .split(/\n{2,}|\n/)
    .map(p => p.trim())
    .filter(Boolean)
    .map((para, pi) => (
      <p key={pi}>
        {para.split(/(\*\*[^*]+\*\*)/g).filter(Boolean).map((part, si) =>
          part.startsWith('**') && part.endsWith('**')
            ? <strong key={si}>{part.slice(2, -2)}</strong>
            : <span key={si}>{part}</span>
        )}
      </p>
    ))
}

const HEADER_WAVE_BARS = [
  22, 40, 58, 30, 75, 48, 90, 62, 38, 55,
  70, 42, 65, 32, 52, 80, 58, 36, 68, 44,
  76, 50, 34, 82, 60, 40, 72, 46, 28, 56,
]

const QUICK_PROMPTS = [
  'What should I practice first?',
  'Give me a drill for the hardest flag',
  'How can I fix my timing?',
  'What improved from my last take?',
  'Explain the biggest issue in detail',
]

const TYPE_META = {
  technique:    { icon: '⊙', cls: 'iconGreen' },
  intonation:   { icon: '♯', cls: 'iconCoral' },
  rhythm:       { icon: '♩', cls: 'iconGold'  },
  timing:       { icon: '♩', cls: 'iconGold'  },
  dynamics:     { icon: 'ƒ', cls: 'iconCoral' },
  articulation: { icon: '▸', cls: 'iconGold'  },
  tone:         { icon: '◎', cls: 'iconGreen' },
  phrasing:     { icon: '∿', cls: 'iconGold'  },
  expression:   { icon: '∿', cls: 'iconGold'  },
  posture:      { icon: '⊕', cls: 'iconGreen' },
}

function flagTypeMeta(type) {
  return TYPE_META[(type ?? '').toLowerCase()] ?? { icon: '◆', cls: 'iconCoral' }
}

const PRACTICE_RECS = {
  intonation:   'Long-tone exercise with a tuner: sustain each note for 8 beats, centering the pitch with a reference drone before moving to the next.',
  timing:       'Isolate the passage at 60% tempo with a metronome. Subdivide internally (count eighth-note subdivisions aloud) before raising speed in 5 BPM steps.',
  rhythm:       'Clap the rhythmic pattern separately from pitch. Count aloud with a metronome before adding notes, then transfer the same subdivision to your playing.',
  dynamics:     'Practice extremes first: play the passage pp only, then ff only. For forte passages, use arm weight from the shoulder — not finger force.',
  articulation: 'Exaggerate the style first (maximum staccato or maximum legato), then find the correct midpoint. Record and compare.',
  technique:    'Slow-practice hands/parts separately at 40% speed, attending entirely to hand position and movement efficiency. No notes until position is clean.',
  tone:         'Sustain a single pitch for 8 beats on each note in the passage, listening for evenness and warmth across the full duration before continuing.',
  phrasing:     'Sing the phrase aloud to feel its shape and direction. Then transfer that same arc and breath control to your instrument.',
  expression:   'Identify the emotional peak of the phrase. Practice leading deliberately to that moment and releasing away from it.',
  posture:      'Use a mirror or video to observe alignment during practice. Focus on releasing shoulder tension and keeping wrists neutral throughout the passage.',
}

function practiceRec(type) {
  return PRACTICE_RECS[(type ?? '').toLowerCase()] ?? 'Practice this passage slowly in isolation, focusing entirely on the flagged element before increasing speed.'
}

const ASPECT_LABELS = {
  intonation:   { label: 'Intonation', icon: '♯' },
  timing:       { label: 'Timing',     icon: '♩' },
  dynamics:     { label: 'Dynamics',   icon: 'ƒ' },
  articulation: { label: 'Articulation', icon: '▸' },
  technique:    { label: 'Technique',  icon: '⊙' },
  tone:         { label: 'Tone',       icon: '◎' },
}

// Labels for scorePracticeInsights.targets[].characteristic (modal_worker/
// score_practice_analysis.py) — score-only, never a performance finding.
const PRACTICE_CHARACTERISTIC_LABEL = {
  large_melodic_interval: 'Large interval leap',
  dense_passage:          'Dense note passage',
  chord_complexity:       'Chord',
  simultaneous_voices:    'Independent voices',
}

function computeAspectScores(take) {
  if (!take?.flags || take.score == null) return null
  const base = take.score
  const aspects = Object.keys(ASPECT_LABELS)
  const result = {}
  aspects.forEach(aspect => {
    const related = (take.flags ?? []).filter(f => {
      const t = (f.type ?? '').toLowerCase()
      if (aspect === 'timing') return t === 'timing' || t === 'rhythm'
      return t === aspect
    })
    const flagWeight = related.reduce((sum, f) => sum + (f.confidence ?? 80) / 100, 0)
    const deduction = Math.round(flagWeight * 9)
    // Small fixed bonus (not random) when nothing was flagged for this aspect — a
    // clean aspect should score a bit above the overall, but must stay stable across
    // re-renders/refreshes rather than visibly changing the number each time.
    const bonus = related.length === 0 ? 3 : 0
    result[aspect] = Math.max(18, Math.min(100, base - deduction + bonus))
  })
  return result
}

const DEMO_TAKE = {
  id: 'demo',
  piece_title: 'Clair de lune',
  piece_composer: 'Claude Debussy',
  instrument: 'Piano',
  score: 82,
  analysis_quality: { trust: 'high', reasons: [] },
  analysis_backend: 'gemini-inline',
  created_at: new Date().toISOString(),
  flags: [
    {
      measure: 5,
      type: 'timing',
      confidence: 91,
      title: 'Rushing the triplet descent',
      detail: 'The right-hand triplet run in m.5 arrives roughly 40ms early, clipping the lyrical line. Subdivide each triplet group against a slow metronome (♩=40) until the three notes feel even, then gradually raise tempo.',
      timestamp_start: 8.2,
      timestamp_end: 10.1,
    },
    {
      measure: 14,
      type: 'dynamics',
      confidence: 88,
      title: 'Subito forte too percussive',
      detail: 'The fortissimo chord in m.14 is struck rather than weighted — the tone loses its warmth. Approach it with arm weight from the shoulder rather than a finger strike, letting the key beds down through the sound.',
      timestamp_start: 22.4,
      timestamp_end: 23.9,
    },
    {
      measure: 21,
      type: 'intonation',
      confidence: 85,
      title: 'Left-hand bass F♯ tuning',
      detail: 'The bass F♯ octave in m.21 sits slightly thin — likely a touch of damper pedal blurring the lower partial. Clear the pedal just before this beat and use a deeper key contact to reinforce the fundamental.',
      timestamp_start: 35.0,
      timestamp_end: 36.5,
    },
    {
      measure: 27,
      type: 'technique',
      confidence: 82,
      title: 'Thumb tuck on inner voice D♭',
      detail: 'The thumb crosses under the hand awkwardly on the D♭ in m.27, creating a slight accent in an inner voice that should be nearly inaudible. Practice the LH alone, voicing the top melody note and letting the inner D♭ fall naturally under the palm.',
      timestamp_start: 46.8,
      timestamp_end: 48.3,
    },
  ],
  video_path: null,
  score_path: null,
  _demo: true,
}

const CLARINET_DEMO_TAKE = {
  id: 'demo_clarinet',
  piece_title: 'Procession of the Nobles',
  piece_composer: 'Nicholas Rimsky-Korsakov',
  instrument: 'Clarinet in Bb',
  score: 72,
  analysis_quality: { trust: 'medium', reasons: [] },
  analysis_backend: 'gemini-inline',
  created_at: new Date(Date.now() - 4 * 86400000).toISOString(),
  flags: [
    {
      measure: 12,
      type: 'technique',
      confidence: 68,
      title: 'Right hand fingers hovering too high off keys',
      detail: 'Keep fingers closer to the tone holes to minimize motion and improve facility.',
      timestamp_start: 12.1,
      timestamp_end: 15.0
    },
    {
      measure: 14,
      type: 'technique',
      confidence: 68,
      title: 'Left thumb angle pressing awkwardly on register key',
      detail: 'Position the thumb at a 45-degree angle to easily roll onto the register key.',
      timestamp_start: 12.1,
      timestamp_end: 15.0
    },
    {
      measure: 17,
      type: 'technique',
      confidence: 68,
      title: 'Right pinky visibly splayed away from low keys',
      detail: 'Keep the pinky relaxed and hovering near the low keys to avoid tension.',
      timestamp_start: 12.1,
      timestamp_end: 15.0
    },
    {
      measure: 20,
      type: 'technique',
      confidence: 68,
      title: 'Instrument angle tilted too far outward from body',
      detail: 'Hold the clarinet at a 30 to 40-degree angle from your body for optimal embouchure support.',
      timestamp_start: 24.1,
      timestamp_end: 28.0
    },
    {
      measure: 25,
      type: 'technique',
      confidence: 68,
      title: 'Chin muscles visibly bunching under lower lip',
      detail: 'Keep the chin flat and pointed, firming the corners of the mouth to prevent bunching.',
      timestamp_start: 36.2,
      timestamp_end: 40.0
    },
    {
      measure: 35,
      type: 'technique',
      confidence: 68,
      title: 'Head tilting downward losing upper body alignment',
      detail: 'Bring the instrument up to your mouth rather than tilting your head down to meet it.',
      timestamp_start: 48.2,
      timestamp_end: 52.0
    }
  ],
  video_path: null,
  score_path: '/Clarinet.png',
  _demo: true
}

const INITIAL_AI_MESSAGES = {
  'Procession of the Nobles': [
    {
      role: 'assistant',
      content: "Hi Matthew! I've analyzed your latest take of Nicholas Rimsky-Korsakov's **Procession of the Nobles** (Take 5). Your technique score is **72/100**.\n\nYou have good energy, but I've flagged a few posture and hand-positioning items:\n- **m.12 (Technique)**: Right hand fingers hovering too high off keys.\n- **m.14 (Technique)**: Left thumb register key angle pressing awkwardly.\n- **m.20 (Technique)**: Instrument angle tilted too far outward.\n\nWhich area would you like to work on first?",
    }
  ],
  'Clair de lune': [
    {
      role: 'assistant',
      content: "Hi Elena! I've analyzed your latest take of Claude Debussy's **Clair de lune** (Take 12). Your technique score is **82/100** (a +4 increase from your last take!).\n\nYour tone in the middle section is exceptionally warm, but I've flagged a few spots of interest:\n- **m.5 (Timing)**: Slightly early on the triplet run descent.\n- **m.14 (Dynamics)**: Subito forte is slightly percussive.\n- **m.21 (Intonation/Pedaling)**: Dampers slightly blurred the bass F♯ octave.\n\nWhich area would you like to work on first?",
    }
  ],
  'Nocturne in E♭, Op. 9 No. 2': [
    {
      role: 'assistant',
      content: "Hi Elena! I've reviewed your performance of Frédéric Chopin's **Nocturne in E♭, Op. 9 No. 2** (Take 6). Your score is **81/100**.\n\nYou have beautiful control over the rubato, but I noticed a slight rush on the trill ornament in measure 16. Subdivide the accompaniment beats to ground your phrasing. What would you like to focus on?",
    }
  ],
  'Cello Suite No. 1 — Prélude': [
    {
      role: 'assistant',
      content: "Excellent bow contact on J.S. Bach's **Cello Suite No. 1 — Prélude**! Your score sits at **88/100**.\n\nThe string crossings in measure 31 are extremely clean. Keep the lower voice ringing, and make sure to relax your shoulder during the G-string pedal points. How can I help you refine this session?",
    }
  ],
  'Fantaisie-Impromptu, Op. 66': [
    {
      role: 'assistant',
      content: "Hi! I've analyzed your take of Chopin's **Fantaisie-Impromptu** (Take 4). The polyrhythm is always tricky—your score is **67/100**.\n\nCurrently, the left-hand 6-against-4 is rushing, which throws off the right-hand cross-rhythms. Let's do slow practicing (♩=50) mapping each note intersection precisely. Ask me for exercise patterns!",
    }
  ],
  'Gymnopédie No. 1': [
    {
      role: 'assistant',
      content: "Wonderful atmosphere on Satie's **Gymnopédie No. 1**! Your score is an excellent **92/100**.\n\nYour tempo consistency is pristine, and you capture the melancholy beautifully. My only recommendation is to voice the top melodic voice slightly more over the bass chords in measure 12. Would you like to practice that together?",
    }
  ]
}

function timeAgo(iso) {
  if (!iso) return null
  const diff = Math.floor((Date.now() - new Date(iso)) / 1000)
  if (diff < 60)   return 'just now'
  if (diff < 3600) return `${Math.floor(diff / 60)}m ago`
  if (diff < 86400) return `${Math.floor(diff / 3600)}h ago`
  if (diff < 86400 * 7) return `${Math.floor(diff / 86400)}d ago`
  return new Date(iso).toLocaleDateString('en-US', { month: 'short', day: 'numeric' })
}

function formatTs(sec) {
  if (sec == null) return '—'
  const s = Number(sec)
  if (!isFinite(s) || s < 0) return '—'
  const m = Math.floor(s / 60)
  const r = (s % 60).toFixed(1).padStart(4, '0')
  return `${m}:${r}`
}

function confColor(confidence) {
  if (confidence >= 90) return 'var(--score-good)'
  if (confidence >= 70) return 'var(--score-ok)'
  return 'var(--score-bad)'
}

function confLabel(confidence) {
  if (confidence >= 90) return 'High'
  if (confidence >= 70) return 'Medium'
  return 'Low'
}

function scoreColor(n) {
  if (n >= 88) return 'var(--score-good)'
  if (n >= 74) return 'var(--score-ok)'
  return 'var(--score-bad)'
}

function scoreBgColor(n) {
  if (n >= 88) return 'color-mix(in srgb, var(--score-good) 16%, transparent)'
  if (n >= 74) return 'color-mix(in srgb, var(--score-ok) 16%, transparent)'
  return 'color-mix(in srgb, var(--score-bad) 16%, transparent)'
}

function scoreFileForPiece(title) {
  if (!title) return null
  const slug = title.toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/(^-|-$)/g, '')
  const known = {
    'clair-de-lune': '/scores/clair-de-lune.mxl',
  }
  return known[slug] ?? null
}

function ConfidenceGauge({ confidence }) {
  const radius = 18;
  const strokeWidth = 3.5;
  const circumference = 2 * Math.PI * radius;
  const offset = circumference - (confidence / 100) * circumference;
  const color = confColor(confidence);
  const label = confLabel(confidence);

  return (
    <div style={{ display: 'flex', flexDirection: 'column', alignItems: 'center', gap: 2, marginTop: 4 }}>
      <div style={{ position: 'relative', width: 44, height: 44 }}>
        <svg width="44" height="44" viewBox="0 0 44 44" style={{ transform: 'rotate(-90deg)', display: 'block' }}>
          <circle
            cx="22" cy="22" r={radius}
            fill="transparent"
            stroke="rgba(0,0,0,0.04)"
            strokeWidth={strokeWidth}
          />
          <circle
            cx="22" cy="22" r={radius}
            fill="transparent"
            stroke={color}
            strokeWidth={strokeWidth}
            strokeDasharray={circumference}
            strokeDashoffset={offset}
            strokeLinecap="round"
            style={{ transition: 'stroke-dashoffset 0.35s ease' }}
          />
        </svg>
        <div style={{
          position: 'absolute', top: 0, left: 0, right: 0, bottom: 0,
          display: 'flex', alignItems: 'center', justifyContent: 'center',
          fontSize: '11px', fontWeight: '700', color: 'var(--text)',
          fontFamily: 'var(--font-mono)'
        }}>
          {confidence}%
        </div>
      </div>
      <span style={{ fontSize: '11px', fontWeight: '600', color: color, letterSpacing: '0.02em' }}>
        {label}
      </span>
    </div>
  );
}

export default function Analysis({ demo: demoProp = false }) {
  const nav = useNavigate()
  const [searchParams] = useSearchParams()
  const { user, profile } = useAuth()

const videoRef    = useRef(null)
  const loopRef     = useRef(null)
  const chatEndRef = useRef(null)
  const fileInputRef = useRef(null)
  const summaryRef = useRef(null)
  const scorePanelBodyRef = useRef(null)
  const scoreImgWrapRef = useRef(null)
  const scoreImgRef = useRef(null)

  // Waveform header animated metric bar refs
  const hFill1Ref = useRef(null)
  const hFill2Ref = useRef(null)
  const hFill3Ref = useRef(null)
  const hNum1Ref  = useRef(null)
  const hNum2Ref  = useRef(null)
  const hNum3Ref  = useRef(null)

  const isDemo = demoProp || searchParams.get('demo') === 'true'
  const takeId = searchParams.get('takeId')

  // Threads & database takes state
  const [allTakes, setAllTakes] = useState([])
  const [takesLoaded, setTakesLoaded] = useState(false)
  // Real users start with no thread selected (it resolves to their first real
  // session once takes load); the public demo keeps the sample piece selected.
  const [activeThreadTitle, setActiveThreadTitle] = useState(isDemo ? 'Procession of the Nobles' : '')
  const [selectedTakeId, setSelectedTakeId] = useState(null)

  const [showThreadMenu, setShowThreadMenu] = useState(null) // piece_title of thread with open menu

  const [showAnalysisIntro, setShowAnalysisIntro] = useState(false)

  // "MEDIANT — Make Sheet-Music Corrections Possible": lets the student fix
  // a wrong transcription for the take currently on screen. Closed by
  // default; onCorrected just closes it and leaves the (now 'pending')
  // score_cache row for the student to notice needs re-review on their
  // next take submission — no take-level state to refresh here, since
  // this take's own already-stored score/flags don't change retroactively.
  const [showScoreCorrection, setShowScoreCorrection] = useState(false)
  const [isReanalyzing, setIsReanalyzing] = useState(false)

  // Overview / Session Summary tabs
  const [activeTab, setActiveTab] = useState('overview')
  const [isLooping, setIsLooping] = useState(false)
  const [currentTime, setCurrentTime] = useState(0)

  // Analysis <-> Summary section nav arrows: track which section is in view (state
  // declared here, effect wired up below once `take` exists — see near line 648).
  const [inSummaryView, setInSummaryView] = useState(false)
  
  // Sheet music can have multiple pages (score_paths); scoreUrl below always
  // refers to whichever page is currently being viewed.
  const [scoreUrls, setScoreUrls]           = useState([])
  const [currentScorePage, setCurrentScorePage] = useState(0)
  const scoreUrl = scoreUrls[currentScorePage] ?? null
  // The score image is scaled to fit its panel on both axes (never cropped), which
  // can letterbox it (e.g. a wide demo photo in a taller-than-wide panel). The
  // measure markers/span bars are positioned by percentage relative to the actual
  // rendered image box, not the panel — so we track that box in real pixels here,
  // via a ResizeObserver on the <img>, and use it to size/position the overlay
  // layer that holds the markers.
  const [scoreImgBox, setScoreImgBox] = useState(null) // { left, top, width, height } relative to scoreImgWrapRef
  useEffect(() => {
    const wrap = scoreImgWrapRef.current
    const img = scoreImgRef.current
    if (!wrap || !img || !scoreUrl) return
    const measure = () => {
      const wrapRect = wrap.getBoundingClientRect()
      const imgRect = img.getBoundingClientRect()
      if (imgRect.width === 0 || imgRect.height === 0) return
      setScoreImgBox({
        left: imgRect.left - wrapRect.left,
        top: imgRect.top - wrapRect.top,
        width: imgRect.width,
        height: imgRect.height,
      })
    }
    measure()
    const observer = new ResizeObserver(measure)
    observer.observe(wrap)
    observer.observe(img)
    return () => observer.disconnect()
  }, [scoreUrl])

  // Sheet music is scaled to fit the panel's WIDTH exactly (equal padding on
  // both sides, never a horizontal scrollbar) and its height just follows from
  // that — for a portrait score the height then exceeds the panel and the
  // panel scrolls vertically, which is the point (bigger, legible score).
  // Explicit pixel width/height (not CSS max-width) because "fit the content
  // box width" needs the image's natural size vs. the panel's, which only JS
  // can compute.
  const [scoreRenderSize, setScoreRenderSize] = useState(null) // { width, height } px
  useEffect(() => {
    const body = scorePanelBodyRef.current
    const img = scoreImgRef.current
    if (!body || !img || !scoreUrl) return
    let centered = false
    let centerTimer = null
    function computeSize() {
      // Below 960px the locked/zoomed layout is off entirely (CSS falls back to a
      // normal responsive width:100% image) — an inline pixel size from here would
      // override that CSS (inline styles always win), so explicitly bail and clear
      // it instead of fighting the mobile stylesheet.
      if (window.matchMedia('(max-width: 960px)').matches) {
        setScoreRenderSize(null)
        return
      }
      if (!img.naturalWidth || !img.naturalHeight) return
      const cs = window.getComputedStyle(body)
      const availW = body.clientWidth - parseFloat(cs.paddingLeft) - parseFloat(cs.paddingRight)
      if (availW <= 0) return
      const scale = availW / img.naturalWidth
      setScoreRenderSize({ width: img.naturalWidth * scale, height: img.naturalHeight * scale })
      // Start scrolled to the vertical middle of the score, not the top.
      // Applying the new image size makes a scrollbar appear, which shrinks
      // body's own clientHeight and re-fires this same ResizeObserver — so
      // debounce: only actually center once a short stretch passes with no
      // further resize (i.e. once the scrollbar-induced resize has settled).
      if (centered) return
      if (centerTimer) clearTimeout(centerTimer)
      centerTimer = setTimeout(() => {
        centered = true
        body.scrollTop = (body.scrollHeight - body.clientHeight) / 2
      }, 80)
    }
    if (img.complete) computeSize()
    img.addEventListener('load', computeSize)
    const observer = new ResizeObserver(computeSize)
    observer.observe(body)
    return () => { img.removeEventListener('load', computeSize); observer.disconnect(); clearTimeout(centerTimer) }
  }, [scoreUrl])

  const [videoUrl, setVideoUrl]       = useState(null)
  const [activeFlag, setActiveFlag]   = useState(null)
  const [scoreReady, setScoreReady]   = useState(false)
  const [highlights, setHighlights]   = useState([])
  const [videoSpeed, setVideoSpeed]     = useState(1)
  const [videoDuration, setVideoDuration] = useState(null)
  const [scoreCollapsed, setScoreCollapsed] = useState(false)

  // AI summary state
  const [summary, setSummary]             = useState(null)
  const [summaryLoading, setSummaryLoading] = useState(false)
  const [summaryError, setSummaryError]   = useState(null)

  // Chat conversation state
  const [threadChats, setThreadChats] = useState({})
  const [chatInput, setChatInput]       = useState('')
  const [chatLoading, setChatLoading]   = useState(false)

  // Song-thread persistence state
  const [activeSongId, setActiveSongId] = useState(null)

  // ── "Explain" screen ────────────────────────────────────────────────────
  // A focused view for one flag: a deeper explanation, then follow-up
  // questions. Held here rather than in a route so returning is instant and
  // the analysis behind it keeps its scroll position and open card.
  const [explainFlag, setExplainFlag]       = useState(null)   // the flag being explained
  const [explainTurns, setExplainTurns]     = useState([])     // [{role, content}]
  const [explainLoading, setExplainLoading] = useState(false)
  const [explainInput, setExplainInput]     = useState('')
  const explainScrollRef = useRef(null)

  // AI-context note (per-take) + re-analyze state
  const [noteDraft, setNoteDraft]   = useState('')
  const [noteSaving, setNoteSaving] = useState(false)
  const [noteSaved, setNoteSaved]   = useState(false)
  const [reanalyzing, setReanalyzing] = useState(false)
  const [editedTitle,    setEditedTitle]    = useState('')
  const [editedDetail,   setEditedDetail]   = useState('')
  const [analysisAuthToken, setAnalysisAuthToken] = useState(null)

  // Keyboard shortcut state ref
  const kbRef = useRef({})

  // Fetch takes on load
  useEffect(() => {
    if (!user?.id) {
      try {
        const stored = JSON.parse(localStorage.getItem('mediant_takes') || '[]')
        setAllTakes(Array.isArray(stored) ? stored : [])
      } catch {
        setAllTakes([])
      }
      setTakesLoaded(true)
      return
    }
    setTakesLoaded(false)
    supabase
      .from('takes')
      .select('id, piece_title, piece_composer, instrument, score, flags, analysis_quality, analysis_backend, video_path, score_path, score_paths, measure_layout, note, duration_seconds, created_at, ai_summary, score_practice_insights, performance_error_assessment')
      .eq('user_id', user.id)
      .order('created_at', { ascending: false })
      .then(({ data, error }) => {
        if (!error && data) {
          setAllTakes(data)
        }
        setTakesLoaded(true)
      })
  }, [user?.id])

  // Grab auth token for teacher annotation calls
  useEffect(() => {
    if (!user?.id || profile?.role !== 'teacher') return
    supabase.auth.getSession().then(({ data: { session } }) => {
      setAnalysisAuthToken(session?.access_token ?? null)
    })
  }, [user?.id, profile?.role])

  // Find or create a songs record for the active thread, and load its chat history
  useEffect(() => {
    if (!user?.id || !activeThreadTitle || isDemo) {
      setActiveSongId(null)
      return
    }

    let cancelled = false

    supabase
      .from('songs')
      .select('id, chat_history')
      .eq('user_id', user.id)
      .eq('title', activeThreadTitle)
      .maybeSingle()
      .then(async ({ data }) => {
        if (cancelled) return

        if (data) {
          setActiveSongId(data.id)
          // Only hydrate if the DB has history and the local cache is empty
          if (Array.isArray(data.chat_history) && data.chat_history.length > 0) {
            setThreadChats(prev => {
              if (prev[activeThreadTitle]?.length > 0) return prev
              return { ...prev, [activeThreadTitle]: data.chat_history }
            })
          }
        } else {
          // Create the song record for this thread
          const { data: newSong } = await supabase
            .from('songs')
            .insert({
              user_id:    user.id,
              title:      activeThreadTitle,
              composer:   activeThread?.piece_composer ?? 'Unknown',
              instrument: activeThread?.instrument ?? null,
            })
            .select('id')
            .single()
          if (!cancelled && newSong) {
            setActiveSongId(newSong.id)
          }
        }
      })

    return () => { cancelled = true }
  // activeThread intentionally omitted — we only re-run on title/user change
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [user?.id, activeThreadTitle, isDemo])

  // Threads mapping (combining real takes & beautiful demo defaults)
  const threads = useMemo(() => {
    const groups = {}
    
    // Process real takes
    allTakes.forEach(t => {
      const title = t.piece_title || 'Untitled Session'
      if (!groups[title]) {
        groups[title] = {
          piece_title: title,
          piece_composer: t.piece_composer || 'Unknown Composer',
          instrument: t.instrument || 'Piano',
          takes: [],
          isPinned: false,
        }
      }
      groups[title].takes.push(t)
    })

    // Real, signed-in users see only their own sessions. The sample sessions
    // below are seeded ONLY on the public /demo route — never blended into a
    // real account's library (that's what made another player's clarinet
    // session show up for a trumpet player).
    if (!isDemo) return Object.values(groups)

    // Premium demo mock fallbacks
    const mockData = [
      {
        piece_title: 'Procession of the Nobles',
        piece_composer: 'Nicholas Rimsky-Korsakov',
        instrument: 'Clarinet in Bb',
        isPinned: true,
        takes: [
          { ...CLARINET_DEMO_TAKE, created_at: new Date(Date.now() - 4 * 86400000).toISOString() }
        ]
      },
      {
        piece_title: 'Clair de lune',
        piece_composer: 'Claude Debussy',
        instrument: 'Piano',
        isPinned: true,
        takes: [
          { ...DEMO_TAKE, score: 82, created_at: new Date(Date.now() - 120000).toISOString() },
          { ...DEMO_TAKE, score: 78, created_at: new Date(Date.now() - 86400000).toISOString() },
        ],
      },
      {
        piece_title: 'Nocturne in E♭, Op. 9 No. 2',
        piece_composer: 'Frédéric Chopin',
        instrument: 'Piano',
        isPinned: true,
        takes: [
          { id: 'mock_2', piece_title: 'Nocturne in E♭, Op. 9 No. 2', piece_composer: 'Frédéric Chopin', instrument: 'Piano', score: 81, created_at: new Date(Date.now() - 86400000).toISOString(), flags: [] },
        ],
      },
      {
        piece_title: 'Cello Suite No. 1 — Prélude',
        piece_composer: 'J.S. Bach',
        instrument: 'Cello',
        isPinned: false,
        takes: [
          { id: 'mock_3', piece_title: 'Cello Suite No. 1 — Prélude', piece_composer: 'J.S. Bach', instrument: 'Cello', score: 88, created_at: new Date(Date.now() - 172800000).toISOString(), flags: [] },
        ],
      },
      {
        piece_title: 'Fantaisie-Impromptu, Op. 66',
        piece_composer: 'Frédéric Chopin',
        instrument: 'Piano',
        isPinned: false,
        takes: [
          { id: 'mock_4', piece_title: 'Fantaisie-Impromptu, Op. 66', piece_composer: 'Frédéric Chopin', instrument: 'Piano', score: 67, created_at: new Date(Date.now() - 345600000).toISOString(), flags: [] },
        ],
      },
      {
        piece_title: 'Gymnopédie No. 1',
        piece_composer: 'Erik Satie',
        instrument: 'Piano',
        isPinned: false,
        takes: [
          { id: 'mock_5', piece_title: 'Gymnopédie No. 1', piece_composer: 'Erik Satie', instrument: 'Piano', score: 92, created_at: new Date(Date.now() - 518400000).toISOString(), flags: [] },
        ],
      }
    ]

    mockData.forEach(mock => {
      if (!groups[mock.piece_title]) {
        groups[mock.piece_title] = mock
      }
    })

    return Object.values(groups)
  }, [allTakes, isDemo])

  // Handle active thread and selected take resolution
  const activeThread = useMemo(() => {
    return threads.find(t => t.piece_title === activeThreadTitle) || threads[0]
  }, [threads, activeThreadTitle])

  const takesForActiveThread = useMemo(() => {
    return activeThread?.takes ?? []
  }, [activeThread])

  // Demo always shows its sample take by default; real users must explicitly pick a
  // session (via the takeId query param or the take dropdown) — landing here with
  // no selection shows the "select a session" prompt below instead of guessing.
  const take = useMemo(() => {
    if (selectedTakeId) {
      return takesForActiveThread.find(t => t.id === selectedTakeId) || (isDemo ? takesForActiveThread[0] : undefined)
    }
    return isDemo ? takesForActiveThread[0] : undefined
  }, [takesForActiveThread, selectedTakeId, isDemo])

  const referenceAudio = useReferenceAudio(take?.id)
  const [selRange, setSelRange] = useState(null)   // {start, end} measure numbers, or null
  const [dragHandle, setDragHandle] = useState(null) // 'start' | 'end' | null
  const boxByMeasureRef = useRef({}) // latest boxByMeasure geometry, kept fresh every render for the drag effect below to read

  useEffect(() => {
    setSelRange(null)
    setDragHandle(null)
  }, [take?.id])

  // Owns the pointermove/pointerup listener lifecycle for the range-selection
  // drag handles. Must be a real top-level effect, not logic embedded in the
  // render-time overlay IIFE below: hooks (and effect-cleanup semantics) can
  // only run unconditionally at the top level of the component, and a
  // setTimeout(fn, 0) "cleanup" inside a render-time closure fires on the next
  // macrotask (~1-4ms) — almost always before the browser's next real
  // pointermove (~8-16ms apart) — so it removed the listener before it could
  // ever track a drag.
  useEffect(() => {
    if (!dragHandle) return
    const onMove = (e) => {
      const wrap = scoreImgWrapRef.current
      if (!wrap || !scoreImgBox) return
      const rect = wrap.getBoundingClientRect()
      const pctX = ((e.clientX - rect.left - scoreImgBox.left) / scoreImgBox.width) * 100
      const pctY = ((e.clientY - rect.top - scoreImgBox.top) / scoreImgBox.height) * 100
      const boxByMeasure = boxByMeasureRef.current
      const knownMeasures = Object.keys(boxByMeasure).map(Number).sort((a, b) => a - b)
      if (!knownMeasures.length) return
      let best = knownMeasures[0]
      let bestDist = Infinity
      for (const n of knownMeasures) {
        const box = boxByMeasure[n]
        const dist = Math.abs(box.x - pctX) + Math.abs(box.y - pctY) * 4
        if (dist < bestDist) { bestDist = dist; best = n }
      }
      setSelRange(prev => {
        const cur = prev ?? { start: knownMeasures[0], end: knownMeasures[knownMeasures.length - 1] }
        if (dragHandle === 'start') {
          return { start: Math.min(best, cur.end), end: cur.end }
        }
        return { start: cur.start, end: Math.max(best, cur.start) }
      })
    }
    const onUp = () => setDragHandle(null)
    document.addEventListener('pointermove', onMove)
    document.addEventListener('pointerup', onUp)
    return () => {
      document.removeEventListener('pointermove', onMove)
      document.removeEventListener('pointerup', onUp)
    }
  }, [dragHandle, scoreImgBox])

  // Keep the active thread valid. If the current selection isn't among the
  // available threads (e.g. a real user whose demo defaults are no longer
  // injected, or after deleting the last take), fall back to the newest thread.
  useEffect(() => {
    if (threads.length > 0 && !threads.some(t => t.piece_title === activeThreadTitle)) {
      setActiveThreadTitle(threads[0].piece_title)
    }
  }, [threads, activeThreadTitle])

  // Analysis <-> Summary nav arrow: the page no longer scrolls (only the issues
  // panel does), so the arrow swaps between the two views instead of scrolling to
  // an anchor. Reset to the analysis view whenever the selected take changes.
  useEffect(() => {
    setInSummaryView(false)
  }, [take?.id])

  // Load the active take's saved AI-context note into the editor
  useEffect(() => {
    setNoteDraft(take?.note ?? '')
    setNoteSaved(false)
  }, [take?.id]) // eslint-disable-line react-hooks/exhaustive-deps

  // Save the per-take AI-context note (does not re-run analysis)
  async function saveNote() {
    if (noteSaving || isDemo || !take?.id || !user?.id) return
    setNoteSaving(true)
    try {
      await supabase.from('takes').update({ note: noteDraft.trim() }).eq('id', take.id)
      setAllTakes(prev => prev.map(t => t.id === take.id ? { ...t, note: noteDraft.trim() } : t))
      setNoteSaved(true)
      setTimeout(() => setNoteSaved(false), 2200)
    } catch (e) {
      console.error('[save-note]', e)
    } finally {
      setNoteSaving(false)
    }
  }

  // Re-run analysis on this same recording, now with the note as context
  async function reanalyzeWithNote() {
    if (reanalyzing || isDemo || !take?.video_path || !user?.id) return
    setReanalyzing(true)
    try {
      // Persist the note first so it travels with the take
      await supabase.from('takes').update({ note: noteDraft.trim() }).eq('id', take.id).catch(() => {})
      const _reanalyzeResp = await fetch(
        `${import.meta.env.VITE_SUPABASE_URL}/functions/v1/analyze-performance`,
        {
          method:  'POST',
          headers: {
            'Content-Type':  'application/json',
            'Authorization': `Bearer ${(await supabase.auth.getSession()).data.session?.access_token}`,
            'apikey':        import.meta.env.VITE_SUPABASE_ANON_KEY,
          },
          body: JSON.stringify({
            videoPath:     take.video_path,
            videoMimeType: 'video/mp4',
            scorePath:     take.score_path || null,
            pieceTitle:    take.piece_title,
            composer:      take.piece_composer,
            instrument:    take.instrument,
            songId:        activeSongId ?? null,
            notes:         noteDraft.trim() || undefined,
          }),
        }
      )
      if (!_reanalyzeResp.ok) {
        let msg = 'Failed to start re-analysis'
        try { const b = await _reanalyzeResp.json(); if (b?.error) msg = b.error } catch { /* keep */ }
        throw new Error(msg)
      }
      const jobResult = await _reanalyzeResp.json()
      if (jobResult?.error) throw new Error(jobResult.error)
      const jobId = jobResult?.jobId
      let completed = null
      for (let i = 0; i < 60; i++) {
        await new Promise(r => setTimeout(r, 4000))
        const { data, error } = await supabase.from('takes').select('*').eq('id', jobId).single()
        if (!error && data && data.job_status === 'done') { completed = data; break }
      }
      if (completed) {
        setAllTakes(prev => [completed, ...prev.filter(t => t.id !== completed.id)])
        setSelectedTakeId(completed.id)
      } else {
        throw new Error('Re-analysis timed out')
      }
    } catch (e) {
      console.error('[reanalyze]', e)
    } finally {
      setReanalyzing(false)
    }
  }

  // Show analysis onboarding the first time a real take loads
  useEffect(() => {
    const isRealTake = take && !take._demo && !String(take.id).startsWith('mock') && String(take.id) !== 'demo'
    if (!isDemo && isRealTake && !localStorage.getItem('mediant_analysis_intro')) {
      const t = setTimeout(() => setShowAnalysisIntro(true), 600)
      return () => clearTimeout(t)
    }
  }, [take, isDemo])

  // Set default active thread if takeId query parameter exists
  useEffect(() => {
    if (takeId && allTakes.length > 0) {
      const target = allTakes.find(t => t.id === takeId)
      if (target?.piece_title) {
        setActiveThreadTitle(target.piece_title)
        setSelectedTakeId(target.id)
      }
    }
  }, [takeId, allTakes])

  // Resolve signed URLs for Supabase media
  useEffect(() => {
    setScoreUrls([])
    setCurrentScorePage(0)
    setVideoUrl(null)
    setScoreReady(false)
    setHighlights([])

    if (!take) return

    if (take._demo || String(take.id).startsWith('mock')) {
      setScoreReady(true)
      if (take.piece_title === 'Procession of the Nobles') {
        setScoreUrls(['/Clarinet.png'])
        setVideoUrl('https://assets.mixkit.co/videos/preview/mixkit-playing-the-clarinet-close-up-41372-large.mp4')
      } else if (take.piece_title === 'Clair de lune') {
        setScoreUrls(['/scores/clair-de-lune-preview.png'])
        setVideoUrl('https://assets.mixkit.co/videos/preview/mixkit-hands-of-a-pianist-playing-piano-34288-large.mp4')
      }
      return
    }

    // Short-lived signed URLs (2h). These are regenerated every time the page
    // loads a take, so a shorter window limits how long a copied/leaked media
    // link keeps working without affecting normal viewing.
    // score_paths (plural) holds every uploaded page; score_path (singular) is
    // just page 0, kept for older takes recorded before multi-page upload existed.
    const pagePaths = take.score_paths?.length ? take.score_paths : (take.score_path ? [take.score_path] : [])
    if (pagePaths.length) {
      Promise.all(pagePaths.map(p =>
        supabase.storage.from('sheet-music').createSignedUrl(p, 7200).then(({ data }) => data?.signedUrl ?? null),
      )).then(urls => setScoreUrls(urls.filter(Boolean)))
    }

    // Download the recording as a Blob and play from an object URL. Streaming a
    // remote signed URL makes seeking unreliable (range requests, and webm/mov
    // recordings often lack a seek index) — which broke the Loop feature. With the
    // whole file local, `currentTime = x` seeks accurately.
    let cancelled = false
    let objectUrl = null
    if (take.video_path) {
      supabase.storage
        .from('recordings')
        .createSignedUrl(take.video_path, 7200)
        .then(async ({ data }) => {
          if (cancelled || !data?.signedUrl) return
          try {
            const resp = await fetch(data.signedUrl)
            const blob = await resp.blob()
            if (cancelled) return
            objectUrl = URL.createObjectURL(blob)
            setVideoUrl(objectUrl)
          } catch {
            if (!cancelled) setVideoUrl(data.signedUrl)   // fall back to streaming
          }
        })
    }
    return () => {
      cancelled = true
      if (objectUrl) URL.revokeObjectURL(objectUrl)
    }
  }, [take])

  // Chat mapping state resolvers
  const chatMessages = useMemo(() => {
    return threadChats[activeThreadTitle] || INITIAL_AI_MESSAGES[activeThreadTitle] || [
      {
        role: 'assistant',
        content: `Hi! This is the discussion thread for **${activeThreadTitle}**. Feel free to ask me anything about your practice or upload a new recording to analyze!`,
      }
    ]
  }, [threadChats, activeThreadTitle])

  const setChatMessages = useCallback((updater) => {
    setThreadChats(prev => {
      const current = prev[activeThreadTitle] || INITIAL_AI_MESSAGES[activeThreadTitle] || [
        {
          role: 'assistant',
          content: `Hi! This is the discussion thread for **${activeThreadTitle}**. Feel free to ask me anything about your practice or upload a new recording to analyze!`,
        }
      ]
      const next = typeof updater === 'function' ? updater(current) : updater
      return { ...prev, [activeThreadTitle]: next }
    })
  }, [activeThreadTitle])

  // Loop the active excerpt when isLooping is enabled
  useEffect(() => {
    const video = videoRef.current
    if (!video || !isLooping || !loopRef.current) return
    let { start, end } = loopRef.current

    // The true recording length: prefer the browser's decoded duration, fall back
    // to the value stored at record time. MediaRecorder webm files sometimes report
    // duration as Infinity/NaN until fully buffered, so we keep a stored fallback.
    function knownDuration() {
      const d = video.duration
      if (Number.isFinite(d) && d > 0) return d
      const stored = Number(take?.duration_seconds)
      return Number.isFinite(stored) && stored > 0 ? stored : null
    }

    // Clamp the loop window inside the real recording. The backend already computes
    // the exact boundary of the labeled measure(s) (with its own small ~1s audibility
    // floor) — do NOT re-extend it here. A previous 3s minimum here duplicated that
    // same padding-past-the-boundary bug on the frontend: a short passage (fast tempo,
    // or few measures) would get stretched to 3s and audibly spill into the next
    // measure, even after the backend was fixed to stop doing exactly that.
    function resolveWindow() {
      let s = Math.max(0, Number(start) || 0)
      let e = Number(end) || (s + 1)
      const dur = knownDuration()
      const MIN_LEN = 0.3   // just enough to avoid a zero-length/instant loop, never more
      if (dur) {
        if (e > dur) e = dur
        if (s > dur - 0.1) s = Math.max(0, dur - Math.max(MIN_LEN, e - s))
      }
      if (e - s < MIN_LEN) e = s + MIN_LEN
      return { s, e }
    }

    // webm files from MediaRecorder report duration=Infinity until the browser has
    // seeked to the end once. Without a real duration, seeking to a timestamp is
    // unreliable. Force it by seeking far past the end, then run the callback.
    function withRealDuration(cb) {
      if (Number.isFinite(video.duration) && video.duration > 0) { cb(); return }
      const onSeeked = () => {
        video.removeEventListener('seeked', onSeeked)
        cb()
      }
      video.addEventListener('seeked', onSeeked)
      try { video.currentTime = 1e7 } catch { video.removeEventListener('seeked', onSeeked); cb() }
    }

    function seekAndPlay() {
      withRealDuration(() => {
        const { s, e } = resolveWindow()
        start = s; end = e
        try { video.currentTime = s } catch {}
        video.play().catch(() => {})
      })
    }

    if (video.readyState >= 1) {
      seekAndPlay()
    } else {
      video.addEventListener('loadedmetadata', seekAndPlay, { once: true })
    }

    function loopBack() {
      try { video.currentTime = start } catch {}
      video.play().catch(() => {})
    }
    // The 'timeupdate' event only fires ~4x/sec, so checking the boundary there lets
    // playback overshoot the labeled measure's end by up to ~250ms before we notice —
    // for a short passage (fast tempo, or just 1-2 measures) that's enough to audibly
    // spill into the next measure ("plays measure 23 too"). Poll every animation frame
    // (~60x/sec) instead so the loop-back fires within a few milliseconds of the
    // boundary — effectively as tight as the browser's own currentTime resolution.
    let rafId = null
    function tick() {
      const t = video.currentTime ?? start
      if (t >= end - 0.02) loopBack()
      rafId = requestAnimationFrame(tick)
    }
    rafId = requestAnimationFrame(tick)
    // If a long loop reaches the very end of the file, 'ended' fires instead of the
    // frame check catching it first — without this the loop would just stop (passages
    // "not working").
    function onEnded() { loopBack() }
    video.addEventListener('ended', onEnded)
    return () => {
      if (rafId != null) cancelAnimationFrame(rafId)
      video.removeEventListener('ended', onEnded)
      video.removeEventListener('loadedmetadata', seekAndPlay)
      video.pause()
    }
  }, [isLooping])

  const seekTo = useCallback((sec) => {
    const video = videoRef.current
    if (!video) return
    try { video.currentTime = sec } catch {}
    video.play().catch(() => {})
  }, [])

  const startLoop = useCallback((flag) => {
    if (flag?.timestamp_start == null || flag?.timestamp_end == null) return
    const start = Number(flag.timestamp_start)
    const end   = Number(flag.timestamp_end)
    if (!Number.isFinite(start) || !Number.isFinite(end) || end <= start) return
    // Always stop first so the effect re-fires even if isLooping was already true
    loopRef.current = null
    setIsLooping(false)
    requestAnimationFrame(() => {
      loopRef.current = { start, end }
      setIsLooping(true)
    })
  }, [])

  const stopLoop = useCallback(() => {
    setIsLooping(false)
    loopRef.current = null
  }, [])

  useEffect(() => { stopLoop() }, [activeFlag, stopLoop])

  const annotBtnStyle = {
    background: 'rgba(255,255,255,0.04)',
    border: '1px solid rgba(255,255,255,0.1)',
    borderRadius: 4,
    color: 'var(--text-muted)',
    cursor: 'pointer',
    font: 'inherit',
    fontSize: '0.75rem',
    fontWeight: 600,
    padding: '3px 8px',
    transition: 'background 140ms ease, color 140ms ease, border-color 140ms ease',
  }

  const activeFlagIndex = activeFlag ? parseInt(activeFlag.replace('flag_', ''), 10) : -1
  const activeFlagRaw   = take?.flags?.[activeFlagIndex] ?? null
  const hasTimestamps   = activeFlagRaw?.timestamp_start != null && activeFlagRaw?.timestamp_end != null
    && Number(activeFlagRaw.timestamp_end) > Number(activeFlagRaw.timestamp_start)

  const flagsMap = take?.flags?.length
    ? Object.fromEntries(
        take.flags.map((f, i) => [
          `flag_${i}`,
          { tag: `${f.location_uncertain ? 'Location uncertain' : (f.measure_end ? `Measures ${f.measure}–${f.measure_end}` : `Measure ${f.measure}`)} · ${capitalize(f.type)}`, title: f.title, body: f.detail ?? f.body ?? '', confidence: f.confidence ?? 100 },
        ])
      )
    : {}

  const chips = take?.flags?.length
    ? take.flags.map((f, i) => ({
        flag:       `flag_${i}`,
        label:      `m.${f.measure}${f.measure_end ? `–${f.measure_end}` : ''} · ${capitalize(f.type)}`,
        confidence: f.confidence ?? 100,
      }))
    : []

  // Auto-seek video to flag timestamp when selected
  useEffect(() => {
    if (!activeFlagRaw) return
    const start = Number(activeFlagRaw.timestamp_start)
    const end   = Number(activeFlagRaw.timestamp_end)
    if (!Number.isFinite(start) || !Number.isFinite(end) || end <= start) return

    const video = videoRef.current
    if (!video) return
    try { video.currentTime = start } catch {}
  }, [activeFlagRaw])


  // Scroll chat area
  useEffect(() => {
    chatEndRef.current?.scrollIntoView({ behavior: 'smooth' })
  }, [chatMessages, chatLoading])

  // Sync speed modifiers
  useEffect(() => {
    if (videoRef.current) videoRef.current.playbackRate = videoSpeed
  }, [videoSpeed])

  // Keyboard shortcuts
  kbRef.current = { activeFlagIndex, activeFlagRaw, chips, hasTimestamps, isLooping }
  useEffect(() => {
    function onKey(e) {
      if (e.target.tagName === 'INPUT' || e.target.tagName === 'TEXTAREA') return
      const s = kbRef.current
      if (e.key === ' ' || e.code === 'Space') {
        e.preventDefault()
        const v = videoRef.current
        if (v) { if (v.paused) v.play().catch(() => {}); else v.pause() }
      }
      if (e.key === 'Escape') setActiveFlag(null)
    }
    document.addEventListener('keydown', onKey)
    return () => document.removeEventListener('keydown', onKey)
  }, [])

  // Generate Session Summary
  async function generateSummary() {
    if (!take?.flags?.length) return
    setSummaryLoading(true)
    setSummaryError(null)
    try {
      const { data, error: fnErr } = await supabase.functions.invoke('analysis-summary', {
        body: {
          pieceTitle:    take.piece_title    ?? '',
          pieceComposer: take.piece_composer ?? '',
          instrument:    take.instrument     ?? null,
          score:         take.score          ?? null,
          flags:         take.flags,
        },
      })
      if (fnErr) {
        // supabase-js only puts a generic "non-2xx status code" string on fnErr.message —
        // the function's actual { error: "..." } body is on fnErr.context (a Response).
        // Without reading it we always show the same unhelpful text no matter the cause.
        let detail = fnErr.message
        try {
          const body = await fnErr.context?.json?.()
          if (body?.error) detail = body.error
        } catch { /* body wasn't JSON or already consumed — keep fnErr.message */ }
        throw new Error(detail || 'Edge function request failed')
      }
      if (data?.error) throw new Error(data.error)
      setSummary(data.summary)
      // Persist so re-opening this take never re-generates identical content with a
      // fresh (billed) Claude call — was previously regenerated on every page load.
      if (take?.id && !isDemo) {
        supabase.from('takes').update({ ai_summary: data.summary }).eq('id', take.id)
          .then(({ error: saveErr }) => {
            if (saveErr) console.error('[analysis-summary] failed to cache:', saveErr)
          })
      }
    } catch (err) {
      console.error('[analysis-summary]', err)
      setSummaryError(err?.message || 'Could not generate summary. Try again.')
    } finally {
      setSummaryLoading(false)
    }
  }

  // Clear stale summary when the take changes. If a summary was already generated
  // and cached for this take, use it directly — no API call. Only call Claude for a
  // take that has never had a summary generated.
  useEffect(() => {
    setSummaryError(null)
    if (take?.ai_summary) {
      setSummary(take.ai_summary)
      return
    }
    setSummary(null)
    if (take && take.flags?.length && !take._polling) {
      generateSummary()
    }
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [take?.id])

  // ── Explain screen: ask the coach about one flag ────────────────────────
  // `mode: 'explain'` on the first turn switches the edge function to a deeper,
  // structured answer; follow-ups are ordinary chat turns about the same flag.
  const askExplain = useCallback(async (flag, question, turnsSoFar) => {
    const flagContext = {
      measure:     flag.measure,
      measure_end: flag.measure_end ?? null,
      type:        flag.type,
      title:       flag.title,
      detail:      flag.detail ?? flag.body ?? '',
    }
    setExplainLoading(true)
    try {
      if (!user?.id || isDemo) {
        // Demo has no backend. Say so plainly rather than inventing coaching
        // that would look real but be made up.
        await new Promise(r => setTimeout(r, 500))
        setExplainTurns(prev => [...prev, { role: 'assistant', content:
          `**What happened** — ${flagContext.detail || flagContext.title}\n\n` +
          '**Why it happens** — Sign in to get a full explanation for your own take; ' +
          'the demo does not run the coaching model.\n\n' +
          '**How to fix it** — Record a take and open this screen again for a real answer.' }])
        return
      }
      const { data, error } = await supabase.functions.invoke('coach-chat', {
        body: {
          message: question,
          context: {
            pieceTitle:    activeThreadTitle,
            pieceComposer: activeThread?.piece_composer ?? '',
            instrument:    activeThread?.instrument ?? take?.instrument ?? null,
            flags:         take?.flags ?? [],
            activeFlag:    flagContext,
            mode:          turnsSoFar.length === 0 ? 'explain' : undefined,
          },
          history: turnsSoFar,
          songId:  activeSongId ?? null,
        },
      })
      if (error) throw new Error(error.message)
      setExplainTurns(prev => [...prev, { role: 'assistant', content: data?.reply ?? '' }])
    } catch {
      setExplainTurns(prev => [...prev, { role: 'assistant', content:
        "I couldn't reach the coaching engine. Please try again." }])
    } finally {
      setExplainLoading(false)
    }
  }, [user?.id, isDemo, activeThreadTitle, activeThread, take, activeSongId])

  const openExplain = useCallback((flag) => {
    playTick()
    stopLoop()
    setExplainFlag(flag)
    setExplainTurns([])
    setExplainInput('')
    askExplain(flag, `Explain this issue in more depth: "${flag.title}".`, [])
  }, [askExplain, stopLoop])

  const closeExplain = useCallback(() => {
    playTick()
    setExplainFlag(null)
    setExplainTurns([])
    setExplainInput('')
  }, [])

  const sendExplainQuestion = useCallback(() => {
    const q = explainInput.trim()
    if (!q || explainLoading || !explainFlag) return
    setExplainInput('')
    const next = [...explainTurns, { role: 'user', content: q }]
    setExplainTurns(next)
    askExplain(explainFlag, q, next.slice(0, -1))
  }, [explainInput, explainLoading, explainFlag, explainTurns, askExplain])

  // Keep the newest turn in view as answers stream in.
  useEffect(() => {
    const el = explainScrollRef.current
    if (el) el.scrollTop = el.scrollHeight
  }, [explainTurns, explainLoading])

  // Escape returns to the analysis, matching the back button.
  useEffect(() => {
    if (!explainFlag) return
    const onKey = (e) => { if (e.key === 'Escape') closeExplain() }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [explainFlag, closeExplain])

  // ChatGPT conversational questioning loop
  async function sendMessage(chipText) {
    const msg = (chipText ?? chatInput).trim()
    if (!msg || chatLoading) return
    setChatInput('')

    const flagContext = activeFlagRaw
      ? { measure: activeFlagRaw.measure, type: activeFlagRaw.type, title: activeFlagRaw.title }
      : null

    setChatMessages(prev => [...prev, { role: 'user', content: msg, flagContext }])
    setChatLoading(true)
    playPop()

    if (user?.id && !isDemo) {
      try {
        const { data, error } = await supabase.functions.invoke('coach-chat', {
          body: {
            message: msg,
            context: {
              pieceTitle:    activeThreadTitle,
              pieceComposer: activeThread?.piece_composer ?? '',
              instrument:    activeThread?.instrument ?? null,
              flags:         take?.flags ?? [],
              activeFlag:    flagContext ?? null,
            },
            history:  chatMessages,
            songId:   activeSongId ?? null,
          },
        })
        if (error) throw new Error(error.message)
        setChatMessages(prev => [...prev, { role: 'assistant', content: data?.reply ?? '' }])
      } catch {
        setChatMessages(prev => [...prev, { role: 'assistant', content: "Sorry, I couldn't reach the coaching engine. Please try again." }])
      } finally {
        setChatLoading(false)
      }
    } else {
      // Mock ChatGPT Responses for premium feel offline
      setTimeout(() => {
        let reply = "That is a great observation! "
        if (msg.toLowerCase().includes('opening') || msg.toLowerCase().includes('measure 5')) {
          reply = "For the opening of **Clair de lune** (m.5 run), focus on complete physical relaxation in your wrist. Play the triplets hands-separately at a slow tempo (♩=45). Subdivide each beat with your metronome, keeping a lightweight touch so the melody flows effortlessly."
        } else if (msg.toLowerCase().includes('rushed') || msg.toLowerCase().includes('measure 14')) {
          reply = "The subito forte in measure 14 is often struck out of excitement, which raises the percussive tone. To fix this, keep your fingers in contact with the keys *before* you play. Use your forearm and shoulder weight to depress the keybed deeply and warmly, avoiding an abrupt claw strike."
        } else if (msg.toLowerCase().includes('balance') || msg.toLowerCase().includes('left-hand')) {
          reply = "To balance the hands perfectly, practice dynamic scaling. The right-hand melody should be played at a singing *mezzoforte* (weighted keys), while the left-hand chords are played *pianissimo* (brushing the keys lightly). Try playing the left hand separately until it feels like a soft ambient backdrop."
        } else {
          reply = `In this take, your dynamic voicing is very strong. Focus on maintaining a loose wrist on the crossovers and keep your pedaling clear on the chord shifts (especially around measure 21 F♯ bass octave). Let's continue working on these focus areas!`
        }
        
        setChatMessages(prev => [...prev, { role: 'assistant', content: reply }])
        setChatLoading(false)
      }, 1500)
    }
  }

  // Follow-up recording upload picker
  function triggerFileUpload() {
    playNav()
    fileInputRef.current?.click()
  }

  async function handleFileUpload(e) {
    const file = e.target.files?.[0]
    if (!file) return

    const userMsg = `Uploaded follow-up take: "${file.name}"`
    setChatMessages(prev => [...prev, { role: 'user', content: userMsg }])
    
    setChatLoading(true)

    // Append analysis status bubble
    const nextTakeNum = takesForActiveThread.length + 1
    setChatMessages(prev => [...prev, {
      role: 'assistant',
      content: `[Mediant is analyzing your follow-up recording (Take ${nextTakeNum})... This will take a moment.]`
    }])

    if (user?.id && !isDemo) {
      try {
        const safeName = file.name.replace(/[^a-zA-Z0-9._-]/g, '-')
        const filePath = `${user.id}/${Date.now()}-${safeName}`
        
        const { error: uploadError } = await supabase.storage
          .from('recordings')
          .upload(filePath, file, { contentType: file.type || 'video/mp4', upsert: false })
        if (uploadError) throw new Error(uploadError.message)

        const _followupResp = await fetch(
          `${import.meta.env.VITE_SUPABASE_URL}/functions/v1/analyze-performance`,
          {
            method:  'POST',
            headers: {
              'Content-Type':  'application/json',
              'Authorization': `Bearer ${(await supabase.auth.getSession()).data.session?.access_token}`,
              'apikey':        import.meta.env.VITE_SUPABASE_ANON_KEY,
            },
            body: JSON.stringify({
              videoPath:      filePath,
              videoMimeType:  file.type || 'video/mp4',
              scorePath:      take?.score_path || null,
              scoreMimeType:  inferScoreMimeType(take?.score_path),
              pieceTitle:     activeThreadTitle,
              composer:       activeThread?.piece_composer,
              instrument:     activeThread?.instrument,
              songId:         activeSongId ?? null,
              notes:          noteDraft.trim() || undefined,
              declaredBpm:    take?.declared_bpm ?? undefined,
            }),
          }
        )
        if (!_followupResp.ok) {
          let msg = 'Failed to start analysis'
          try { const b = await _followupResp.json(); if (b?.error) msg = b.error } catch { /* keep */ }
          throw new Error(msg)
        }
        const jobResult = await _followupResp.json()
        if (jobResult?.error) throw new Error(jobResult.error)

        const jobId = jobResult?.jobId
        let completedTake = null
        for (let i = 0; i < 40; i++) {
          await new Promise(r => setTimeout(r, 4000))
          const { data, error } = await supabase
            .from('takes')
            .select('*')
            .eq('id', jobId)
            .single()
          if (!error && data && data.job_status === 'done') {
            completedTake = data
            break
          }
        }

        if (completedTake) {
          setAllTakes(prev => [completedTake, ...prev])
          setSelectedTakeId(completedTake.id)

          const scoreDiff = completedTake.score - (take?.score ?? 0)
          const reply = `Analysis complete for Take ${nextTakeNum}! \n\n**New Score: ${completedTake.score}/100** (${scoreDiff >= 0 ? '+' : ''}${scoreDiff} difference).\n\nHere is a quick summary of what changed:\n${completedTake.flags?.map(f => `- **m.${f.measure}${f.measure_end ? `–${f.measure_end}` : ''}**: ${f.title}`).join('\n') || '- No critical issues flagged!'}\n\nI've loaded your new take on screen. What should we work on next?`
          
          setChatMessages(prev => {
            const clean = prev.slice(0, prev.length - 1)
            return [...clean, { role: 'assistant', content: reply }]
          })
        } else {
          throw new Error('Analysis polling timed out')
        }
      } catch (err) {
        console.error(err)
        setChatMessages(prev => {
          const clean = prev.slice(0, prev.length - 1)
          return [...clean, { role: 'assistant', content: `Sorry, there was an issue running the edge analyzer: ${err.message}. Please try again.` }]
        })
      } finally {
        setChatLoading(false)
      }
    } else {
      // Mock follow-up upload response for high-fidelity demo sandbox
      setTimeout(() => {
        const newScore = Math.min(100, Math.max(0, (take?.score ?? 82) + 3))
        
        const newMockTake = {
          ...DEMO_TAKE,
          id: `mock_take_${nextTakeNum}_${Date.now()}`,
          piece_title: activeThreadTitle,
          piece_composer: activeThread?.piece_composer,
          instrument: activeThread?.instrument,
          score: newScore,
          created_at: new Date().toISOString(),
          flags: [
            {
              measure: 14,
              type: 'dynamics',
              confidence: 95,
              title: 'Subito forte is resolved',
              detail: 'Outstanding dynamic control! The keys are beautifully weighted and the fortissimo has rich, ringing harmonics rather than a percussive strike. Excellent adjust!',
              timestamp_start: 22.4,
              timestamp_end: 23.9,
            },
            {
              measure: 5,
              type: 'timing',
              confidence: 92,
              title: 'Triplet run descent is steady',
              detail: 'Terrific job adjusting your hand tension. The notes roll evenly, arriving precisely on beat 3. Rushing resolved.',
              timestamp_start: 8.2,
              timestamp_end: 10.1,
            },
            {
              measure: 27,
              type: 'technique',
              confidence: 82,
              title: 'Thumb tuck on inner voice D♭',
              detail: 'The thumb crosses under the hand awkwardly on the D♭ in m.27. Keep working on hands separately to voice this smoothly.',
              timestamp_start: 46.8,
              timestamp_end: 48.3,
            }
          ]
        }

        setAllTakes(prev => [newMockTake, ...prev])
        setSelectedTakeId(newMockTake.id)

        const reply = `Analysis complete for **Take ${nextTakeNum}**! \n\n**New Score: ${newScore}/100** (+3 increase from your last take!).\n\nHere is what changed:\n- **m.14 (Dynamics) [RESOLVED]**: Superb dynamics. The chord is deeply weighted from the shoulder, producing a warm singing tone.\n- **m.5 (Timing) [RESOLVED]**: Triplets are steady and aligned.\n- **m.27 (Technique) [REMAINING]**: Thumb tuck is still slightly heavy. Let's practice hands separately to ease the thumb crossover.\n\nI've updated your sheet music view to show the remaining spots. Excellent progress!`

        setChatMessages(prev => {
          const clean = prev.slice(0, prev.length - 1)
          return [...clean, { role: 'assistant', content: reply }]
        })
        setChatLoading(false)
      }, 4000)
    }
  }

  // "MEDIANT -- Finalize Sheet-Music Correction": a correction never
  // updates an already-completed take's own stored score/flags in
  // place (that take was graded in the past, against whatever was
  // approved at the time) -- it only changes what grading will use for
  // the NEXT submission against this scorePath. This re-runs a real
  // analysis against the SAME recording already on this take (no new
  // upload, same mechanism handleFileUpload already uses for a
  // follow-up take, just skipping the upload step), so the student can
  // see a report that reflects the fix without re-recording. Produces a
  // NEW take in the thread, same as any other submission -- it does not
  // overwrite the current one, since that already-graded result is a
  // real historical record (same posture as every other take here).
  // Split into a fast "kick off the job" step the correction modal can await
  // and show an error for inline, and a slow background poll-to-completion
  // step reported via the coach chat (it can take minutes — too long to hold
  // a modal open for). Previously this was one function that silently
  // returned with ZERO visible feedback on its early-exit guards, and its
  // only feedback channel for everything else was the chat thread, which a
  // user isn't necessarily looking at right after closing a modal — from
  // the outside that read as "I clicked it and nothing happened."
  async function kickoffReanalysis() {
    if (!take?.video_path) throw new Error('No recording is attached to this take.')
    if (isDemoTake || !user?.id) throw new Error("Re-analysis isn't available in the demo sandbox.")

    playTick()
    setIsReanalyzing(true)
    const nextTakeNum = takesForActiveThread.length + 1

    let resp
    try {
      resp = await fetch(
        `${import.meta.env.VITE_SUPABASE_URL}/functions/v1/analyze-performance`,
        {
          method:  'POST',
          headers: {
            'Content-Type':  'application/json',
            'Authorization': `Bearer ${(await supabase.auth.getSession()).data.session?.access_token}`,
            'apikey':        import.meta.env.VITE_SUPABASE_ANON_KEY,
          },
          body: JSON.stringify({
            videoPath:      take.video_path,
            videoMimeType:  take.video_mime_type || 'video/mp4',
            scorePath:      take?.score_path || null,
            scoreMimeType:  inferScoreMimeType(take?.score_path),
            pieceTitle:     activeThreadTitle,
            composer:       activeThread?.piece_composer,
            instrument:     activeThread?.instrument,
            songId:         activeSongId ?? null,
            notes:          'Re-analysis after a sheet-music correction',
            declaredBpm:    take?.declared_bpm ?? undefined,
          }),
        },
      )
    } catch {
      setIsReanalyzing(false)
      throw new Error('Could not reach Mediant — check your connection and try again.')
    }

    if (!resp.ok) {
      setIsReanalyzing(false)
      let msg = 'Failed to start re-analysis'
      try { const b = await resp.json(); if (b?.error) msg = b.error } catch { /* keep */ }
      throw new Error(msg)
    }
    const jobResult = await resp.json()
    if (jobResult?.error) {
      setIsReanalyzing(false)
      throw new Error(jobResult.error)
    }

    setChatMessages(prev => [...prev, {
      role: 'user', content: 'Re-analyze this performance with the corrected sheet music',
    }, {
      role: 'assistant',
      content: `[Mediant is re-analyzing your recording against the corrected sheet music (Take ${nextTakeNum})... This will take a moment — check back here in a minute or two.]`,
    }])

    pollReanalysisJob(jobResult?.jobId, nextTakeNum)
  }

  async function pollReanalysisJob(jobId, nextTakeNum) {
    try {
      let completedTake = null
      for (let i = 0; i < 40; i++) {
        await new Promise(r => setTimeout(r, 4000))
        const { data, error } = await supabase.from('takes').select('*').eq('id', jobId).single()
        if (!error && data && data.job_status === 'done') { completedTake = data; break }
      }

      if (completedTake) {
        setAllTakes(prev => [completedTake, ...prev])
        setSelectedTakeId(completedTake.id)
        const reply = `Re-analysis complete for Take ${nextTakeNum}! \n\n**New Score: ${completedTake.score}/100**.\n\nThis reflects the corrected sheet music. Here's what Mediant found:\n${completedTake.flags?.map(f => `- **m.${f.measure}${f.measure_end ? `–${f.measure_end}` : ''}**: ${f.title}`).join('\n') || '- No critical issues flagged!'}`
        setChatMessages(prev => [...prev, { role: 'assistant', content: reply }])
      } else {
        throw new Error('Re-analysis polling timed out')
      }
    } catch (err) {
      setChatMessages(prev => [...prev, { role: 'assistant', content: `Sorry, re-analysis didn't complete: ${err.message}. Please try again.` }])
    } finally {
      setIsReanalyzing(false)
    }
  }

  async function handleDeleteTake() {
    if (!take) return
    const isConfirmed = window.confirm(`Are you sure you want to delete this recording analysis (Score: ${take.score ?? '—'})? This action cannot be undone.`)
    if (!isConfirmed) return

    playPop()
    const targetTakeId = take.id
    
    // 1. Delete from Supabase if real
    const isDemoOrMock = !targetTakeId || String(targetTakeId).startsWith('mock') || String(targetTakeId) === 'demo' || take._demo
    if (user?.id && !isDemoOrMock) {
      try {
        const { error } = await supabase
          .from('takes')
          .delete()
          .eq('id', targetTakeId)
        if (error) throw new Error(error.message)
        
        if (take.video_path) supabase.storage.from('recordings').remove([take.video_path]).catch(() => {})
        if (take.score_path) supabase.storage.from('sheet-music').remove([take.score_path]).catch(() => {})
      } catch (err) {
        alert(`Could not delete take: ${err.message}`)
        return
      }
    }
    
    // 2. Update local state
    setAllTakes(prev => prev.filter(t => t.id !== targetTakeId))
    
    // 3. Reset active thread selections
    const remainingTakes = takesForActiveThread.filter(t => t.id !== targetTakeId)
    if (remainingTakes.length > 0) {
      setSelectedTakeId(remainingTakes[0].id)
    } else {
      const nextThread = threads.find(th => th.piece_title !== activeThreadTitle && th.takes?.length > 0)
      if (nextThread) {
        setActiveThreadTitle(nextThread.piece_title)
        setSelectedTakeId(nextThread.takes[0].id)
      } else {
        setSelectedTakeId(null)
      }
      setActiveFlag(null)
    }
  }

  // Sheet music/PDF fallbacks — based on the currently-viewed page's path
  const currentScorePath = take?.score_paths?.[currentScorePage] ?? (currentScorePage === 0 ? take?.score_path : null)
  const isVisualScore = scoreUrl && (() => {
    const p = (currentScorePath ?? '').toLowerCase()
    return /\.(jpe?g|png|webp|heic|pdf)$/.test(p)
  })()
  const isPdfScore = isVisualScore && (currentScorePath ?? '').toLowerCase().endsWith('.pdf')
  const isImageScore = isVisualScore && !isPdfScore
  const scorePageCount = Math.max(scoreUrls.length, take?.score_paths?.length ?? 0)

  const overallConfidence = useMemo(() => {
    if (!take) return 0;
    if (take.piece_title === 'Procession of the Nobles') return 68;
    if (take.analysis_quality?.overall_confidence) return take.analysis_quality.overall_confidence;
    if (take.flags?.length) {
      const sum = take.flags.reduce((acc, f) => acc + (f.confidence ?? 80), 0);
      return Math.round(sum / take.flags.length);
    }
    return 85; // Default fallback
  }, [take]);

  // Only the app's own scripted demo takes (?demo=true route, or a mock/demo take id)
  // get canned copy — matching on piece TITLE was wrong: a real user's take of
  // "Procession of the Nobles" (a real, common piece) silently got fake analysis
  // text instead of their actual AI-generated summary.
  const isDemoTake = isDemo || take?._demo === true || String(take?.id ?? '').startsWith('mock') || String(take?.id ?? '') === 'demo'

  // V2 (staging-only, experimental) analyses never run a validated mistake
  // detector — performanceErrorAssessment.status is always "unavailable" on
  // that path, not "clean." flags is always [] too, so without this check
  // the empty-flags branch below would show "✓ Clean performance," implying
  // a grading that never happened. Falls back to matching analysis_backend's
  // own "v2, experimental" label when performance_error_assessment hasn't
  // been persisted for a given take (older rows, before that column existed).
  const isExperimentalV2Take = Boolean(
    take?.performance_error_assessment?.status === 'unavailable' ||
    (typeof take?.analysis_backend === 'string' && take.analysis_backend.includes('v2'))
  )
  const practiceInsights = take?.score_practice_insights ?? null
  const practiceTargets = Array.isArray(practiceInsights?.targets) ? practiceInsights.targets.slice(0, 5) : []

  const activeSummary = useMemo(() => {
    if (isDemoTake) {
      return {
        headline: "Solid fundamentals with posture and hand position refinements needed.",
        overview: "You're playing with musicality and making real progress at 72/100—the core technique is solid. What's holding you back are several interconnected postural and hand-positioning habits that are adding unnecessary friction to your playing.",
        strengths: [
          "Tone & Embouchure: Secure fundamentals with consistent air support and controlled tone production.",
          "Rhythmic Accuracy: You're tracking the time signature clearly with minimal technical hiccups.",
          "Breath Coordination: Longer phrases are supported well with steady breathing and diaphragm control."
        ],
        improvements: [
          { area: "Right Hand Finger Height", guidance: "Fingers hovering too high. Drill with scales at hand level for 2 weeks to reprogram muscle memory." },
          { area: "Left Thumb Register Key Angle", guidance: "Thumb angle pressing awkwardly on register key. Isolate B–C#–D long tones daily." },
          { area: "Instrument Angle & Embouchure Stability", guidance: "Instrument angle tilted too far outward from body. Mirror practice recommended." }
        ],
        drills: [
          { name: "Right Hand Scales (Hand Level)", duration: "5 min", frequency: "Daily", type: "spinner" },
          { name: "Left Thumb Key Angle Drill", duration: "5 min", frequency: "Daily", type: "key" },
          { name: "Mirror Posture & Embouchure Check", duration: "10 min", frequency: "Daily", type: "mirror" }
        ]
      };
    }
    if (!summary) return null   // real take, no AI summary yet — render loading/error/empty state instead
    const strengths = summary.strengths ?? [];
    const improvements = summary.improvements ?? [];
    return {
      headline: summary.headline ?? "Performance Analysis Complete",
      overview: summary.overview ?? "Review your score breakdown, key strengths, and recommended focus areas below.",
      strengths: strengths.map(s => typeof s === 'string' ? s : `${s.title ?? s.area}: ${s.detail ?? s.guidance}`),
      improvements: improvements.map(imp => ({
        area: imp.area ?? "Focus Area",
        guidance: imp.guidance ?? imp.detail ?? imp
      })),
      drills: (take?.flags ?? []).slice(0, 3).map((f, i) => ({
        name: `${capitalize(f.type)} m.${f.measure}${f.measure_end ? `–${f.measure_end}` : ''} Isolation`,
        duration: "5 min",
        frequency: "Daily",
        type: i % 2 === 0 ? "spinner" : "key",
        flagIndex: (take?.flags ?? []).indexOf(f),
      })),
    };
  }, [summary, take, isDemoTake]);

  const pieceTitle = activeThreadTitle
  const pieceComposer = activeThread?.piece_composer ?? ''
  const instrument = activeThread?.instrument ?? ''
  const score = take?.score ?? null
  const issueCount = chips.length
  const analysisQuality = take?.analysis_quality ?? null

  // Reduced-evidence notice. The Modal pipeline deletes any finding it cannot
  // corroborate; the inline fallback in analyze-performance caps confidence
  // instead. Those two produce visibly different feedback, and the difference
  // used to be invisible here — analysis_quality was read into a variable and
  // never rendered. `analysis_backend` is the discriminator: the full pipeline
  // always writes "modal+...".
  //
  // Coverage caveats (unread score pages, an un-expanded repeat) are checked
  // FIRST and unconditionally on backend — a full "modal+..." run can still
  // have them, in fact that's the common case, so the backend early-return
  // below must never sit above this check or it would hide the caveat
  // exactly when it's true.
  const evidenceNotice = useMemo(() => {
    if (isDemoTake) return null
    const caveats = analysisQuality?.coverage?.caveats
    if (Array.isArray(caveats) && caveats.length) {
      return { label: 'Partial', text: caveats.join(' ') }
    }
    const backend = take?.analysis_backend
    if (!backend || backend.startsWith('modal')) return null
    if (analysisQuality?.evidence === 'visual-only' || backend === 'claude-vision') {
      return {
        label: 'Video only',
        text: 'The audio could not be processed, so this take was analysed from video frames. Pitch, timing and dynamics were not measured — only what is visible.',
      }
    }
    return {
      label: 'Reduced',
      text: 'Our measurement engine was unavailable, so this take was analysed by listening alone. Cent-level intonation and note-by-note timing were not measured, so these findings are less precise than usual.',
    }
  }, [take?.analysis_backend, analysisQuality, isDemoTake])

  const info = activeFlag ? flagsMap[activeFlag] : null

  const subtext = useMemo(() => {
    const parts = []
    if (pieceComposer && pieceComposer !== 'Unknown') parts.push(pieceComposer)
    if (instrument) parts.push(instrument)
    const ago = timeAgo(take?.created_at ?? take?.date)
    if (ago) parts.push(`Analyzed ${ago}`)
    return parts.join(' · ')
  }, [pieceComposer, instrument, take])

  const sortedChips = useMemo(() => {
    return [...chips].sort((a, b) => {
      const ia = parseInt(a.flag.replace('flag_', ''), 10)
      const ib = parseInt(b.flag.replace('flag_', ''), 10)
      const ma = take?.flags?.[ia]?.measure ?? 0
      const mb = take?.flags?.[ib]?.measure ?? 0
      return ma - mb
    })
  }, [chips, take?.flags])

  const aspectScores = useMemo(() => computeAspectScores(take), [take])

  const takeMeta = useMemo(() => {
    if (!take?.created_at) return ''
    const d = new Date(take.created_at)
    const now = new Date()
    let dateLabel
    if (d.toDateString() === now.toDateString()) {
      dateLabel = `Today, ${String(d.getHours()).padStart(2,'0')}:${String(d.getMinutes()).padStart(2,'0')}`
    } else if (d.toDateString() === new Date(Date.now()-86400000).toDateString()) {
      dateLabel = 'Yesterday'
    } else {
      dateLabel = d.toLocaleDateString('en-US', { month: 'short', day: 'numeric' })
    }
    const durSec = take.duration_seconds ?? 0
    const durMin = Math.round(durSec / 60)
    return durMin > 0 ? `${dateLabel} · ${durMin}m` : dateLabel
  }, [take])

  const scoreDelta = useMemo(() => {
    if (take?.score == null) return null
    const prev = takesForActiveThread.find(t => t.id !== take.id && t.score != null)
    return prev ? take.score - prev.score : null
  }, [take, takesForActiveThread])

  // Compute flagged bar indices from actual flag measures (scaled to bar count)
  const flaggedBarIndices = useMemo(() => {
    // Whole-performance observations are anchored at the first played
    // measure as a display convention — including them here would always
    // cluster this indicator at the very start of the bar.
    const flags = (take?.flags ?? []).filter(f => !f.global)
    if (!flags.length) return [6, 7, 14, 15, 22, 23]
    const maxMeasure = Math.max(...flags.map(f => f.measure ?? 0), 30)
    return flags.map(f => Math.round(((f.measure ?? 1) / maxMeasure) * (HEADER_WAVE_BARS.length - 1)))
  }, [take?.flags])

  // Show a stable wrapper while loading (same class as empty state) so React
  // doesn't unmount/remount between loading → empty transitions.
  if (!isDemo && !takesLoaded) {
    return <div className={aStyles.pageShell} />
  }

  // Real user with no recordings yet.
  if (!isDemo && threads.length === 0) {
    return (
      <div className={aStyles.pageShell}>
        <main className={aStyles.mainPageContent} style={{ animation: 'contentFadeIn 200ms ease both' }}>
          <div className={aStyles.analysisPageHeader}>
            <div className={aStyles.analysisPageHeaderLeft}>
              <h1 className={aStyles.analysisPageTitle}>Sessions</h1>
              <p className={aStyles.analysisPageSubtitle}>Your analyzed performances will show up here.</p>
            </div>
          </div>
          <div style={{
            display: 'flex', flexDirection: 'column', alignItems: 'center', textAlign: 'center',
            gap: 14, padding: '64px 24px', margin: '8px auto 0', maxWidth: 460,
          }}>
            <div style={{
              fontSize: 38, lineHeight: 1, width: 84, height: 84, borderRadius: '50%',
              display: 'flex', alignItems: 'center', justifyContent: 'center',
              background: 'var(--bg-card, rgba(255,255,255,0.04))', color: 'var(--accent)',
              border: '1px solid var(--border, rgba(255,255,255,0.08))',
            }}>♪</div>
            <h2 style={{ margin: 0, fontSize: '1.4rem', color: 'var(--text)' }}>No sessions yet</h2>
            <p style={{ margin: 0, color: 'var(--text-soft)', lineHeight: 1.5 }}>
              Record your first take and Mediant will break down your timing, dynamics, and intonation right here.
            </p>
            <button className={aStyles.analysisNewSessionBtn} style={{ marginTop: 8 }} onClick={() => nav('/record')}>
              Record your first take →
            </button>
          </div>
        </main>
      </div>
    )
  }

  // Real user has sessions but hasn't picked one (landed here from the sidebar/nav,
  // not a specific take link) — ask them to choose rather than silently guessing.
  if (!isDemo && !take) {
    return (
      <div className={aStyles.pageShell}>
        <main className={aStyles.mainPageContent} style={{ animation: 'contentFadeIn 200ms ease both' }}>
          <div className={aStyles.analysisPageHeader}>
            <div className={aStyles.analysisPageHeaderLeft}>
              <h1 className={aStyles.analysisPageTitle}>Analysis</h1>
              <p className={aStyles.analysisPageSubtitle}>Pick a session to see its breakdown.</p>
            </div>
          </div>
          <div style={{
            display: 'flex', flexDirection: 'column', alignItems: 'center', textAlign: 'center',
            gap: 14, padding: '64px 24px', margin: '8px auto 0', maxWidth: 460,
          }}>
            <div style={{
              fontSize: 38, lineHeight: 1, width: 84, height: 84, borderRadius: '50%',
              display: 'flex', alignItems: 'center', justifyContent: 'center',
              background: 'var(--bg-card, rgba(255,255,255,0.04))', color: 'var(--accent)',
              border: '1px solid var(--border, rgba(255,255,255,0.08))',
            }}>♪</div>
            <h2 style={{ margin: 0, fontSize: '1.4rem', color: 'var(--text)' }}>No session selected</h2>
            <p style={{ margin: 0, color: 'var(--text-soft)', lineHeight: 1.5 }}>
              Select a session to view its analysis, or go analyze a new recording.
            </p>
            <div style={{ display: 'flex', gap: 10, marginTop: 8 }}>
              <button className={aStyles.analysisNewSessionBtn} onClick={() => nav('/sessions')}>
                Select a session
              </button>
              <button className={aStyles.analysisNewSessionBtn} style={{ background: 'transparent', color: 'var(--accent)', border: '1px solid var(--accent)' }} onClick={() => nav('/record')}>
                Record a new take →
              </button>
            </div>
          </div>
        </main>
      </div>
    )
  }

  return (
    <div className={`${aStyles.page} ${inSummaryView ? aStyles.pageSummary : ''}`}>
      {/* No hidden video — videoRef is wired directly to the active card's video element */}
      <input ref={fileInputRef} type="file" style={{ display: 'none' }} accept="audio/*,video/*" onChange={handleFileUpload} />

      {/* Analysis <-> Summary nav arrow: right arrow while viewing the analysis,
          left arrow while viewing the summary. Fixed to the viewport edge. The page
          itself never scrolls, so this swaps which panel is shown instead of
          scrolling to an anchor. */}
      {(take?.flags?.length > 0 || practiceTargets.length > 0) && !explainFlag && (
        <button
          type="button"
          className={`${aStyles.sectionNavArrow} ${inSummaryView ? aStyles.sectionNavArrowLeft : aStyles.sectionNavArrowRight}`}
          onClick={() => { playTick(); setInSummaryView(v => !v) }}
          aria-label={inSummaryView ? 'Back to analysis' : 'Jump to summary'}
          title={inSummaryView ? 'Back to analysis' : 'Jump to summary'}
        >
          <svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" strokeWidth="2.5" strokeLinecap="round" strokeLinejoin="round">
            {inSummaryView
              ? <polyline points="15 6 9 12 15 18" />
              : <polyline points="9 6 15 12 9 18" />}
          </svg>
        </button>
      )}

      {/* LOCKED BODY: fills the remaining viewport height. Only ONE of the two
          views below is visible at a time (toggled by the floating edge arrow).
          The session header lives INSIDE this box on purpose: in the analysis
          view nothing here scrolls, so it stays put; in the summary view this
          box is the scroller, so the header scrolls away with the content
          instead of the content sliding underneath a pinned header. */}
      <div className={`${aStyles.lockedBody} ${inSummaryView ? aStyles.lockedBodyScroll : ''}`}>

      {/* Banner + piece chips live inside the scroller too, so in the summary
          view the entire page scrolls as one piece and nothing stays pinned for
          content to be sliced underneath. */}
      {isDemo && (
        <div className={aStyles.demoBanner}>
          <span className={aStyles.demoPill}>Demo</span>
          Sample analysis for Clair de lune.{' '}
          <a href="#/signup" className={aStyles.demoBannerLink}>Create a free account →</a>
        </div>
      )}

      {evidenceNotice && (
        <div className={aStyles.evidenceBanner}>
          <span className={aStyles.evidencePill}>{evidenceNotice.label}</span>
          {evidenceNotice.text}
        </div>
      )}

      {threads.length > 1 && (
        <div className={aStyles.threadStrip}>
          {threads.map(thread => (
            <button key={thread.piece_title}
              className={`${aStyles.threadChip} ${thread.piece_title === activeThreadTitle ? aStyles.threadChipActive : ''}`}
              onClick={() => { playPop(); setActiveThreadTitle(thread.piece_title); setSelectedTakeId(thread.takes?.[0]?.id ?? null) }}>
              {thread.piece_title}
              {thread.takes?.[0]?.score != null && (
                <span className={aStyles.threadChipScore} style={{ color: scoreColor(thread.takes[0].score) }}>{thread.takes[0].score}</span>
              )}
            </button>
          ))}
        </div>
      )}

      {/* SESSION HEADER — "All sessions" pinned left, title + date centered on
          the same row. The back link is absolutely positioned rather than a
          flex sibling so the title stays centered on the PAGE, not on the
          leftover space beside a variable-width button (and stays centered
          whether or not the back link renders at all). */}
      <div className={aStyles.sessionHeader}>
        {searchParams.get('from') === 'sessions' && (
          <button className={aStyles.backBtn} onClick={() => nav('/sessions')}>
            <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round">
              <line x1="19" y1="12" x2="5" y2="12"/><polyline points="12 19 5 12 12 5"/>
            </svg>
            All sessions
          </button>
        )}
        <h1 className={aStyles.sessionTitle}>
          {pieceComposer && pieceComposer !== 'Unknown' ? `${pieceComposer} — ` : ''}{pieceTitle || 'No session selected'}
        </h1>
        <p className={aStyles.sessionMeta}>{takeMeta}</p>
      </div>

      {/* TWO-PANEL BODY */}
      <div className={aStyles.twoPanel} style={inSummaryView ? { display: 'none' } : undefined}>
        {/* LEFT: Annotated Score. The page arrows sit INSIDE the card, absolutely
            positioned within its left/right padding gutters (which are sized to
            fit the 40px circle comfortably) — so they never crowd the sheet music
            or the neighbouring issues panel. Always rendered, just
            visibility:hidden for a single-page take, so nothing shifts when a
            take does have multiple pages. */}
        <div className={aStyles.scoreColumn}>
          <div className={aStyles.scorePanel}>
            <button type="button" className={`${aStyles.scoreSideArrow} ${aStyles.scoreSideArrowPrev}`}
              style={scorePageCount <= 1 ? { visibility: 'hidden' } : undefined}
              disabled={currentScorePage === 0}
              aria-label="Previous page"
              onClick={() => { playTick(); setCurrentScorePage(p => Math.max(0, p - 1)) }}>
              <svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" strokeWidth="2.5" strokeLinecap="round" strokeLinejoin="round"><polyline points="15 6 9 12 15 18" /></svg>
            </button>
            <button type="button" className={`${aStyles.scoreSideArrow} ${aStyles.scoreSideArrowNext}`}
              style={scorePageCount <= 1 ? { visibility: 'hidden' } : undefined}
              disabled={currentScorePage >= scorePageCount - 1}
              aria-label="Next page"
              onClick={() => { playTick(); setCurrentScorePage(p => Math.min(scorePageCount - 1, p + 1)) }}>
              <svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" strokeWidth="2.5" strokeLinecap="round" strokeLinejoin="round"><polyline points="9 6 15 12 9 18" /></svg>
            </button>
            <div className={aStyles.panelHead}>
              <span className={aStyles.panelHeadTitle}>ANNOTATED SCORE</span>
              {scorePageCount > 1 && (
                <span className={aStyles.scorePagerLabel}>Page {currentScorePage + 1} of {scorePageCount}</span>
              )}
              {isVisualScore && take?.score_path && (
                <button type="button" className={aStyles.correctionBtn} disabled={isReanalyzing}
                  onClick={() => { playTick(); setShowScoreCorrection(true) }}>
                  {isReanalyzing ? 'Re-analyzing…' : 'Fix sheet music'}
                </button>
              )}
            </div>
            <ReferenceAudioControls
              isLoading={referenceAudio.isLoading}
              error={referenceAudio.error}
              isPlaying={referenceAudio.isPlaying}
              tempo={referenceAudio.tempo}
              measureRange={referenceAudio.measureRange}
              onPlayPause={referenceAudio.togglePlayPause}
              onTempoChange={referenceAudio.setTempo}
            />
            <div className={aStyles.scorePanelBody} ref={scorePanelBodyRef}>
            {scoreUrl ? (
              // display:contents so this wrapper doesn't break the height-percentage
              // chain scoreImgWrap relies on (it needs to be a direct flex item of
              // scorePanelBody, which has the actual definite height).
              <div style={{ display: 'contents' }}>
                {(() => {
                  const flags = take?.flags ?? []

                  // ---- Build a measure -> {x, y, left, right, rowIndex} box for every
                  // measure referenced by a flag, plus per-row full-width bounds. This
                  // lets a multi-measure issue draw a bar across exactly the measures it
                  // spans (even across a line wrap) instead of one point per issue. ----
                  // Only the measures belonging to the page on screen. x_pct/y_pct are
                  // relative to their OWN page's image, so a page-3 measure's coordinates
                  // drawn over page 1 put the highlight somewhere arbitrary — and the
                  // row-wrap heuristic below would stitch a row across the page break.
                  // Measures with no `page` are everything analysed before multi-page
                  // reading existed; those really were page 1 and must still render.
                  const layoutMeasures = (take?.measure_layout?.measures ?? [])
                    .filter(lm => lm.page == null || lm.page === currentScorePage + 1)
                  const hasExactPositions = layoutMeasures.some(lm => lm.x_pct != null && lm.y_pct != null)

                  const boxByMeasure = {}   // number -> {x, y, left, right, rowIndex}
                  const rowBoundsList = []  // rowIndex -> {left, right, y}

                  if (hasExactPositions) {
                    const known = [...layoutMeasures]
                      .filter(lm => lm.number != null && lm.x_pct != null && lm.y_pct != null)
                      .sort((a, b) => a.number - b.number)

                    // A new printed row starts when x wraps back to the left (or y jumps
                    // down) relative to the previous measure — matches reading order.
                    const rowsOfMeasures = []
                    let cur = []
                    known.forEach((lm, idx) => {
                      const prev = known[idx - 1]
                      const wrapped = prev && (lm.x_pct < prev.x_pct - 8 || lm.y_pct > prev.y_pct + 4)
                      if (wrapped && cur.length) { rowsOfMeasures.push(cur); cur = [] }
                      cur.push(lm)
                    })
                    if (cur.length) rowsOfMeasures.push(cur)

                    rowsOfMeasures.forEach((row, rowIndex) => {
                      const rowY = row.reduce((s, m) => s + m.y_pct, 0) / row.length
                      row.forEach((lm, i) => {
                        const left  = i > 0 ? (row[i - 1].x_pct + lm.x_pct) / 2 : Math.max(2, lm.x_pct - 6)
                        const right = i < row.length - 1 ? (lm.x_pct + row[i + 1].x_pct) / 2 : Math.min(98, lm.x_pct + 6)
                        boxByMeasure[lm.number] = { x: lm.x_pct, y: rowY, left, right, rowIndex }
                      })
                      rowBoundsList[rowIndex] = {
                        left:  boxByMeasure[row[0].number].left,
                        right: boxByMeasure[row[row.length - 1].number].right,
                        y: rowY,
                      }
                    })
                  } else {
                    // Heuristic fallback: distribute every measure referenced by a flag
                    // (including intermediate measures in a span) evenly across an
                    // estimated grid.
                    const allNums = new Set()
                    flags.forEach(f => {
                      const m0 = f.measure ?? 1
                      const m1 = (f.measure_end && f.measure_end > m0) ? f.measure_end : m0
                      for (let n = m0; n <= m1; n++) allNums.add(n)
                      if (f.grouped && f.occurrences) f.occurrences.forEach(o => allNums.add(o.measure))
                    })
                    const numsArr = allNums.size ? [...allNums] : [1]
                    const scoreStartM = Math.min(...numsArr)
                    const scoreEndM   = Math.max(...numsArr)
                    const totalScoreMeasures = scoreEndM - scoreStartM + 1
                    const measuresPerRow = Math.max(1, Math.round(totalScoreMeasures / Math.max(4, Math.min(12, Math.round(totalScoreMeasures / 6)))))
                    const estimatedRows = Math.max(1, Math.ceil(totalScoreMeasures / measuresPerRow))
                    const slotWidth = 80 / measuresPerRow

                    for (let n = scoreStartM; n <= scoreEndM; n++) {
                      const offset = n - scoreStartM
                      const rowIndex = Math.floor(offset / measuresPerRow)
                      const col = offset % measuresPerRow
                      const left  = Math.max(4, col * slotWidth + 10)
                      const right = Math.min(96, left + slotWidth)
                      const y = Math.max(3, Math.min(96, ((rowIndex + 0.5) / estimatedRows) * 92 + 4))
                      boxByMeasure[n] = { x: Math.max(6, Math.min(93, (left + right) / 2)), y, left, right, rowIndex }
                    }
                    for (let r = 0; r < estimatedRows; r++) {
                      const rowNums = Object.keys(boxByMeasure).map(Number).filter(n => boxByMeasure[n].rowIndex === r)
                      if (!rowNums.length) continue
                      rowBoundsList[r] = { left: 10, right: 90, y: boxByMeasure[rowNums[0]].y }
                    }
                  }

                  // Keep the ref fresh every render so the top-level drag effect
                  // (below, outside this render-time IIFE) always reads current
                  // geometry without needing boxByMeasure itself as a dependency.
                  boxByMeasureRef.current = boxByMeasure

                  const getBox = (n) => {
                    if (boxByMeasure[n]) return boxByMeasure[n]
                    const known = Object.keys(boxByMeasure).map(Number)
                    if (!known.length) return { x: 50, y: 50, left: 40, right: 60, rowIndex: 0 }
                    const nearest = known.reduce((a, b) => Math.abs(b - n) < Math.abs(a - n) ? b : a)
                    return boxByMeasure[nearest]
                  }

                  // One spec per marker: single flags → their measure span (measure to
                  // measure_end); grouped occurrences → a single-measure point each.
                  const markerSpecs = []
                  flags.forEach((f, fi) => {
                    // Whole-performance observations (posture, overall tempo/
                    // intonation tendency) are anchored at the first played
                    // measure as a display convention, not because that measure
                    // is actually where the issue is — drawing a score marker
                    // for them would highlight a measure that isn't at fault.
                    if (f.global) return
                    if (f.grouped && f.occurrences?.length) {
                      f.occurrences.forEach(occ => {
                        markerSpecs.push({ flagIdx: fi, flagId: `flag_${fi}`, label: occ.label, measureStart: occ.measure, measureEnd: occ.measure })
                      })
                    } else {
                      const m0 = f.measure ?? 1
                      const m1 = (f.measure_end && f.measure_end > m0) ? f.measure_end : m0
                      markerSpecs.push({ flagIdx: fi, flagId: `flag_${fi}`, label: null, measureStart: m0, measureEnd: m1 })
                    }
                  })

                  // Row segments a span covers, in visual order (handles line wraps).
                  function spanSegments(m0, m1) {
                    const startBox = getBox(m0)
                    const endBox   = getBox(m1)
                    if (startBox.rowIndex === endBox.rowIndex) {
                      return [{ left: startBox.left, right: endBox.right, y: startBox.y }]
                    }
                    const segs = []
                    for (let r = startBox.rowIndex; r <= endBox.rowIndex; r++) {
                      const bounds = rowBoundsList[r]
                      if (!bounds) continue
                      if (r === startBox.rowIndex)      segs.push({ left: startBox.left, right: bounds.right, y: bounds.y })
                      else if (r === endBox.rowIndex)   segs.push({ left: bounds.left, right: endBox.right, y: bounds.y })
                      else                               segs.push({ left: bounds.left, right: bounds.right, y: bounds.y })
                    }
                    return segs
                  }

                  return (
                    <div className={aStyles.scoreImgWrap} ref={scoreImgWrapRef}>
                      <img ref={scoreImgRef} src={scoreUrl} className={aStyles.scoreImg} alt="Sheet music"
                        style={scoreRenderSize ? { width: scoreRenderSize.width, height: scoreRenderSize.height } : undefined} />

                      {/* Overlay layer sized/positioned to match the actual rendered image box
                          (scoreImgBox, measured via ResizeObserver above) — NOT the wrapper,
                          which can be larger than the image when it's letterboxed. Markers/
                          spans below are positioned by percentage relative to THIS layer.
                          Markers are drawn on page 1 only. Every page is now READ, but the
                          overlay's row/wrap geometry has only ever been exercised against
                          page 1, and layoutMeasures above is filtered to the visible page —
                          so pages 2+ stay reference-only rather than showing highlights
                          whose placement has not been verified. */}
                      {scoreImgBox && currentScorePage === 0 && (
                        <div style={{ position: 'absolute', left: scoreImgBox.left, top: scoreImgBox.top, width: scoreImgBox.width, height: scoreImgBox.height }}>
                          {/* Span bars for multi-measure issues, one segment per printed row crossed */}
                          {markerSpecs.filter(m => m.measureEnd > m.measureStart).map((m, mi) => {
                            const isAct = activeFlag === m.flagId
                            const segments = spanSegments(m.measureStart, m.measureEnd)
                            return segments.map((seg, si) => (
                              <div key={`bar_${mi}_${si}`}
                                className={aStyles.scoreSpanBar}
                                style={{
                                  left: `${seg.left}%`,
                                  top: `${seg.y}%`,
                                  width: `${Math.max(1, seg.right - seg.left)}%`,
                                  background: isAct ? 'var(--accent)' : '#241E15',
                                }}
                              />
                            ))
                          })}

                          {/* Circle markers — centered on the span's middle row for multi-measure issues */}
                          {markerSpecs.map((m, mi) => {
                            const isAct = activeFlag === m.flagId
                            let x, y
                            if (m.measureEnd > m.measureStart) {
                              const segments = spanSegments(m.measureStart, m.measureEnd)
                              const midSeg = segments[Math.floor((segments.length - 1) / 2)]
                              x = (midSeg.left + midSeg.right) / 2
                              y = midSeg.y
                            } else {
                              const box = getBox(m.measureStart)
                              x = box.x
                              y = box.y
                            }
                            return (
                              <button key={`marker_${mi}`} type="button"
                                className={aStyles.scoreMarker}
                                style={{
                                  left: `${x}%`,
                                  top: `${y}%`,
                                  background: isAct ? 'var(--accent)' : '#241E15',
                                  boxShadow: isAct ? '0 0 0 3px rgba(233,112,39,0.35)' : '0 1px 4px rgba(0,0,0,0.3)',
                                  fontSize: m.label ? 9 : 11,
                                }}
                                onClick={() => { playTick(); setActiveFlag(isAct ? null : m.flagId) }}
                                title={`M.${m.measureStart}${m.measureEnd > m.measureStart ? `–${m.measureEnd}` : ''}${m.label ? ` (${m.flagIdx + 1}${m.label})` : ''}`}>
                                {m.label ? `${m.flagIdx + 1}${m.label}` : m.flagIdx + 1}
                              </button>
                            )
                          })}

                          {/* Range-selection handles — reuse the SAME boxByMeasure
                              geometry the markers above already compute. All
                              known measure numbers, sorted, define the draggable
                              range; dragging snaps to the nearest measure box
                              (no per-note position data exists to snap finer). */}
                          {(() => {
                            const knownMeasures = Object.keys(boxByMeasure).map(Number).sort((a, b) => a - b)
                            if (!knownMeasures.length) return null
                            const startM = selRange?.start ?? knownMeasures[0]
                            const endM = selRange?.end ?? knownMeasures[knownMeasures.length - 1]

                            function onHandlePointerDown(which) {
                              return (e) => {
                                e.preventDefault()
                                setDragHandle(which)
                              }
                            }

                            const startBox = getBox(startM)
                            const endBox = getBox(endM)

                            return (
                              <>
                                <div
                                  className={aStyles.scoreMarker}
                                  style={{ left: `${startBox.left}%`, top: `${startBox.y}%`, background: '#2C4A3E', cursor: 'ew-resize' }}
                                  onPointerDown={onHandlePointerDown('start')}
                                  title={`Range start: m.${startM}`}
                                >{'◀'}</div>
                                <div
                                  className={aStyles.scoreMarker}
                                  style={{ left: `${endBox.right}%`, top: `${endBox.y}%`, background: '#2C4A3E', cursor: 'ew-resize' }}
                                  onPointerDown={onHandlePointerDown('end')}
                                  title={`Range end: m.${endM}`}
                                >{'▶'}</div>
                                <button
                                  type="button"
                                  className={aStyles.scoreMarker}
                                  style={{ left: `${(startBox.left + endBox.right) / 2}%`, top: `${Math.min(startBox.y, endBox.y) - 4}%`, background: 'var(--accent)' }}
                                  onClick={() => { playTick(); referenceAudio.playRange(startM, endM) }}
                                  disabled={referenceAudio.isLoading}
                                  title={referenceAudio.isLoading ? 'Reference audio is generating…' : `Play m.${startM}–${endM}`}
                                >{'▸'}</button>
                              </>
                            )
                          })()}
                        </div>
                      )}
                    </div>
                  )
                })()}
              </div>
            ) : (
              <div className={aStyles.scoreEmpty}>No sheet music uploaded for this session.</div>
            )}
            </div>
          </div>
        </div>

        {/* RIGHT: Detected Issues */}
        <div className={aStyles.issuesPanel}>
          <div className={aStyles.panelHead}>
            <span className={aStyles.panelHeadTitle}>DETECTED ISSUES</span>
            {issueCount > 0 && <span className={aStyles.issuesBadge}>{issueCount}</span>}
          </div>
          <div className={aStyles.issuesList}>
            {issueCount === 0 && isExperimentalV2Take ? (
              <div className={aStyles.noIssues}>Mistake detection isn't available for this analysis yet — see the sheet-music-based practice suggestions below the score.</div>
            ) : issueCount === 0 ? (
              <div className={aStyles.noIssues}>✓ No issues detected — clean performance.</div>
            ) : (
              // Whole-performance observations (posture, overall tempo/
              // intonation tendency — worker.py's `global` flag) are anchored
              // at the student's first played measure as a display
              // convention, not because anything is wrong there specifically.
              // A stable sort keeps every other flag in its original order and
              // moves only these to their own group at the end, so they stop
              // looking like a pile-up on one measure. Original array index
              // `i` is preserved per entry (flagId/annotations/keyboard nav
              // all key off it) — only the display position `idx` and badge
              // number are affected by the reorder.
              (take?.flags ?? [])
                .map((f, i) => ({ f, i }))
                .sort((a, b) => (a.f.global ? 1 : 0) - (b.f.global ? 1 : 0))
                .map(({ f, i }, idx, ordered) => {
                const flagId = `flag_${i}`
                const isAct = activeFlag === flagId
                const isThisLooping = isLooping && loopRef.current?.start === Number(f.timestamp_start)
                const isFirstGlobal = f.global && (idx === 0 || !ordered[idx - 1].f.global)
                const divider = isFirstGlobal && (
                  <div className={aStyles.issuesSectionDivider}>Overall performance</div>
                )

                if (f.grouped && f.occurrences?.length) {
                  // ── Grouped flag: multiple occurrences of the same issue ──
                  return (
                    <Fragment key={flagId}>
                      {divider}
                      <div className={`${aStyles.issueCard} ${isAct ? aStyles.issueCardOpen : ''}`}>
                      <button className={aStyles.issueCardRow}
                        onClick={() => { playTick(); setActiveFlag(isAct ? null : flagId) }}>
                        <span className={aStyles.issueNum}
                          style={{ background: isAct ? 'var(--accent)' : '#241E15' }}>
                          {idx + 1}
                        </span>
                        <div className={aStyles.issueInfo}>
                          <span className={aStyles.issueMeta}>
                            {(f.type ?? '').toUpperCase()} · {f.occurrences.length} PASSAGES
                          </span>
                          <span className={aStyles.issueName}>{f.title}</span>
                        </div>
                        <svg className={aStyles.issueChevron}
                          viewBox="0 0 24 24" width="16" height="16"
                          fill="none" stroke="currentColor" strokeWidth="2"
                          strokeLinecap="round" strokeLinejoin="round"
                          style={{ transform: isAct ? 'rotate(180deg)' : 'none', transition: 'transform 200ms ease', flexShrink: 0 }}>
                          <polyline points="6 9 12 15 18 9" />
                        </svg>
                      </button>
                      {isAct && (
                        <div className={aStyles.issueCardBody}>
                          {videoUrl && f.occurrences[0]?.timestamp_start != null && (
                            <div className={aStyles.issueThumbnail}>
                              <video
                                key={flagId}
                                src={videoUrl}
                                className={aStyles.issueThumbnailVideo}
                                playsInline
                                preload="metadata"
                                ref={el => {
                                  // React re-invokes inline ref callbacks on EVERY render
                                  // (null then node). Only act on a genuinely new node, or
                                  // the per-render re-seek yanks the video back to the start
                                  // ~4x/sec during looping ("cut / very short" bug).
                                  if (!el || el === videoRef.current) return
                                  videoRef.current = el
                                  const t = Number(f.occurrences[0].timestamp_start)
                                  const seek = () => { try { el.currentTime = t } catch {} }
                                  if (el.readyState >= 1) seek()
                                  else el.addEventListener('loadedmetadata', seek, { once: true })
                                }}
                              />
                              <div className={aStyles.issueThumbnailOverlay} style={{ pointerEvents: 'none' }}>
                                <svg viewBox="0 0 24 24" width="24" height="24" fill="rgba(255,255,255,0.5)">
                                  <polygon points="5 3 19 12 5 21" />
                                </svg>
                              </div>
                            </div>
                          )}
                          <p className={aStyles.issueDetailText}>{f.detail ?? f.body}</p>
                          <div className={aStyles.issueActions}>
                            <button className={aStyles.explainBtn} onClick={() => openExplain(f)}>
                            <svg viewBox="0 0 24 24" width="12" height="12" fill="none" stroke="currentColor" strokeWidth="2.5" strokeLinecap="round" strokeLinejoin="round">
                              <circle cx="12" cy="12" r="10" /><path d="M9.1 9a3 3 0 0 1 5.8 1c0 2-3 3-3 3" /><line x1="12" y1="17" x2="12.01" y2="17" />
                            </svg>
                            Explain
                          </button>
                          </div>
                          <div className={aStyles.occurrenceList}>
                            {f.occurrences.map(occ => {
                              const occLooping = isLooping && loopRef.current?.start === Number(occ.timestamp_start)
                              return (
                                <div key={occ.label} className={aStyles.occurrenceRow}>
                                  <span className={aStyles.occurrenceLabel}
                                    style={{ background: occLooping ? 'var(--accent)' : '#241E15' }}>
                                    {idx + 1}{occ.label}
                                  </span>
                                  <div className={aStyles.occurrenceInfo}>
                                    <span className={aStyles.issueMeta}>M. {occ.measure}</span>
                                    <span className={aStyles.occurrenceTitle}>{occ.title}</span>
                                  </div>
                                  {occ.timestamp_start != null && videoUrl && (
                                    <button
                                      className={`${aStyles.loopBtn} ${occLooping ? aStyles.loopBtnActive : ''}`}
                                      onClick={() => {
                                        playTick()
                                        if (occLooping) {
                                          stopLoop()
                                        } else {
                                          if (videoRef.current) {
                                            videoRef.current.pause()
                                            videoRef.current.currentTime = Number(occ.timestamp_start)
                                          }
                                          startLoop(occ)
                                        }
                                      }}>
                                      <svg viewBox="0 0 24 24" width="12" height="12" fill="none" stroke="currentColor" strokeWidth="2.5" strokeLinecap="round" strokeLinejoin="round">
                                        <path d="M21.5 2v6h-6M21.34 15.57a10 10 0 1 1-.57-8.38l5.67-5.67" />
                                      </svg>
                                      {occLooping ? 'Stop' : 'Loop'}
                                    </button>
                                  )}
                                </div>
                              )
                            })}
                          </div>
                        </div>
                      )}
                      </div>
                    </Fragment>
                  )
                }

                // ── Single flag (existing rendering) ──
                return (
                  <Fragment key={flagId}>
                    {divider}
                    <div className={`${aStyles.issueCard} ${isAct ? aStyles.issueCardOpen : ''}`}>
                    <button className={aStyles.issueCardRow}
                      onClick={() => { playTick(); setActiveFlag(isAct ? null : flagId) }}>
                      <span className={aStyles.issueNum}
                        style={{ background: isAct ? 'var(--accent)' : '#241E15' }}>
                        {idx + 1}
                      </span>
                      <div className={aStyles.issueInfo}>
                        <span className={aStyles.issueMeta}>
                          M. {f.measure}{f.measure_end ? `–${f.measure_end}` : ''} · {(f.type ?? '').toUpperCase()}
                        </span>
                        <span className={aStyles.issueName}>{f.title}</span>
                      </div>
                      <svg className={aStyles.issueChevron}
                        viewBox="0 0 24 24" width="16" height="16"
                        fill="none" stroke="currentColor" strokeWidth="2"
                        strokeLinecap="round" strokeLinejoin="round"
                        style={{ transform: isAct ? 'rotate(180deg)' : 'none', transition: 'transform 200ms ease', flexShrink: 0 }}>
                        <polyline points="6 9 12 15 18 9" />
                      </svg>
                    </button>
                    {isAct && (
                      <div className={aStyles.issueCardBody}>
                        {videoUrl && (
                          <div className={aStyles.issueThumbnail}>
                            <video
                              key={flagId}
                              src={videoUrl}
                              className={aStyles.issueThumbnailVideo}
                              playsInline
                              preload="metadata"
                              ref={el => {
                                // Only act on a genuinely new node — inline ref callbacks
                                // re-run every render, and re-seeking here mid-loop yanks the
                                // video back to the start ~4x/sec ("cut / very short" bug).
                                if (!el || el === videoRef.current) return
                                videoRef.current = el
                                const seek = () => {
                                  setVideoDuration(el.duration || null)
                                  if (f.timestamp_start != null) {
                                    try { el.currentTime = Number(f.timestamp_start) } catch {}
                                  }
                                }
                                if (el.readyState >= 1) seek()
                                else el.addEventListener('loadedmetadata', seek, { once: true })
                              }}
                            />
                            <div className={aStyles.issueThumbnailOverlay}
                              onClick={() => { playTick(); isThisLooping ? stopLoop() : startLoop(f) }}>
                              {isThisLooping ? (
                                <svg viewBox="0 0 24 24" width="36" height="36" fill="white">
                                  <rect x="6" y="4" width="4" height="16"/><rect x="14" y="4" width="4" height="16"/>
                                </svg>
                              ) : (
                                <svg viewBox="0 0 24 24" width="36" height="36" fill="white">
                                  <polygon points="5 3 19 12 5 21" />
                                </svg>
                              )}
                            </div>
                          </div>
                        )}
                        <p className={aStyles.issueDetailText}>{f.detail ?? f.body}</p>
                        <div className={aStyles.issueActions}>
                          {f.timestamp_start != null && (
                            <button className={`${aStyles.loopBtn} ${isThisLooping ? aStyles.loopBtnActive : ''}`}
                              onClick={() => { playTick(); isThisLooping ? stopLoop() : startLoop(f) }}>
                              <svg viewBox="0 0 24 24" width="12" height="12" fill="none" stroke="currentColor" strokeWidth="2.5" strokeLinecap="round" strokeLinejoin="round">
                                <path d="M21.5 2v6h-6M21.34 15.57a10 10 0 1 1-.57-8.38l5.67-5.67" />
                              </svg>
                              {isThisLooping ? 'Stop' : 'Loop'}
                            </button>
                          )}
                          <button className={aStyles.explainBtn} onClick={() => openExplain(f)}>
                            <svg viewBox="0 0 24 24" width="12" height="12" fill="none" stroke="currentColor" strokeWidth="2.5" strokeLinecap="round" strokeLinejoin="round">
                              <circle cx="12" cy="12" r="10" /><path d="M9.1 9a3 3 0 0 1 5.8 1c0 2-3 3-3 3" /><line x1="12" y1="17" x2="12.01" y2="17" />
                            </svg>
                            Explain
                          </button>
                        </div>
                      </div>
                    )}
                    </div>
                  </Fragment>
                )
              })
            )}
          </div>
        </div>
      </div>

      {/* SUMMARY SECTION */}
      <div id="summary-section" className={aStyles.summarySection} style={!inSummaryView ? { display: 'none' } : undefined}>
        <span className={aStyles.summaryEyebrow}>SUMMARY</span>
        <h2 className={aStyles.summaryTitle}>Your progress at a glance</h2>

        <div className={aStyles.scoreBreakdownRow}>
          <div className={aStyles.scoreBreakdownCard}>
            <span className={aStyles.breakdownLabel}>OVERALL</span>
            <div className={aStyles.breakdownMain}>
              <span className={aStyles.breakdownValue} style={{ color: scoreColor(score) }}>{score ?? '—'}</span>
              <span className={aStyles.breakdownDenom}>/ 100</span>
            </div>
            {scoreDelta != null && (
              <span className={aStyles.breakdownDelta} style={{ color: scoreDelta > 0 ? 'var(--hero-green)' : scoreDelta < 0 ? '#9C2728' : 'var(--text-faint)' }}>
                {scoreDelta > 0 ? '↗' : scoreDelta < 0 ? '↘' : '→'} {scoreDelta > 0 ? '+' : ''}{scoreDelta}
              </span>
            )}
          </div>
          {aspectScores && Object.entries(ASPECT_LABELS).map(([key, { label }]) => {
            const val = aspectScores[key]
            if (val == null) return null
            return (
              <div key={key} className={aStyles.scoreBreakdownCard}>
                <span className={aStyles.breakdownLabel}>{label.toUpperCase()}</span>
                <div className={aStyles.breakdownMain}>
                  <span className={aStyles.breakdownValue} style={{ color: scoreColor(Math.round(val)) }}>{Math.round(val)}</span>
                </div>
              </div>
            )
          })}
        </div>

        {!isDemoTake && isExperimentalV2Take ? (
          <div className={aStyles.strWeakCard}>
            <h3 className={aStyles.strWeakTitle}>Performance scoring isn't available yet</h3>
            <p className={aStyles.howToGuidance}>
              This take ran on an experimental pipeline that doesn't yet detect performance
              mistakes, so there's nothing to grade here — this isn't a clean result, mistake
              detection simply didn't run. See the sheet-music-based practice suggestions below.
            </p>
          </div>
        ) : !isDemoTake && !take?.flags?.length ? (
          <div className={aStyles.strWeakCard}>
            <h3 className={aStyles.strWeakTitle}>✓ Clean performance</h3>
            <p className={aStyles.howToGuidance}>No issues were flagged in this take — nothing to summarize. Keep it up!</p>
          </div>
        ) : !isDemoTake && summaryLoading ? (
          <div className={aStyles.strWeakCard} aria-live="polite">
            <h3 className={aStyles.strWeakTitle}>Writing your session review…</h3>
            <div className={aStyles.summarySkeleton}>
              <div className={aStyles.summarySkeletonLine} style={{ width: '92%' }} />
              <div className={aStyles.summarySkeletonLine} style={{ width: '78%' }} />
              <div className={aStyles.summarySkeletonLine} style={{ width: '85%' }} />
            </div>
          </div>
        ) : !isDemoTake && summaryError ? (
          <div className={aStyles.strWeakCard}>
            <h3 className={aStyles.strWeakTitle}>Couldn't generate summary</h3>
            <p className={aStyles.howToGuidance} style={{ marginBottom: 14 }}>{summaryError}</p>
            <button className={aStyles.analysisNewSessionBtn} onClick={generateSummary}>Try again</button>
          </div>
        ) : activeSummary ? (
          <>
            <div className={aStyles.strWeakCard} style={{ marginBottom: 16 }}>
              <p className={aStyles.summaryHeadline}>{activeSummary.headline}</p>
              <p className={aStyles.howToGuidance}>{activeSummary.overview}</p>
            </div>

            <div className={aStyles.strWeakRow}>
              <div className={aStyles.strWeakCard}>
                <h3 className={aStyles.strWeakTitle}>Strengths</h3>
                <ul className={aStyles.strWeakList}>
                  {activeSummary.strengths.map((s, i) => (
                    <li key={i} className={aStyles.strWeakItem}>{s}</li>
                  ))}
                </ul>
              </div>
              <div className={aStyles.strWeakCard}>
                <h3 className={aStyles.strWeakTitle}>Weaknesses</h3>
                <ul className={aStyles.strWeakList}>
                  {activeSummary.improvements.map((imp, i) => (
                    <li key={i} className={aStyles.strWeakItem}>{imp.area}</li>
                  ))}
                </ul>
              </div>
            </div>

            <div className={aStyles.howToCard} style={{ marginBottom: 16 }}>
              <h3 className={aStyles.howToTitle}>How to improve</h3>
              <div className={aStyles.howToList}>
                {activeSummary.improvements.map((imp, i) => (
                  <div key={i} className={aStyles.howToItem}>
                    <span className={aStyles.howToNum}>{i + 1}</span>
                    <div className={aStyles.howToContent}>
                      <span className={aStyles.howToArea}>{imp.area}</span>
                      <p className={aStyles.howToGuidance}>{imp.guidance}</p>
                    </div>
                  </div>
                ))}
              </div>
            </div>

            {activeSummary.drills?.length > 0 && (
              <div className={aStyles.howToCard}>
                <h3 className={aStyles.howToTitle}>Recommended practice</h3>
                <div className={aStyles.howToList}>
                  {activeSummary.drills.map((d, i) => {
                    const flag = d.flagIndex != null ? take?.flags?.[d.flagIndex] : null
                    const hasTs = flag?.timestamp_start != null && flag?.timestamp_end != null
                    const drillLooping = isLooping && hasTs && loopRef.current?.start === Number(flag.timestamp_start)
                    return (
                      <div key={i} className={aStyles.howToItem}>
                        <span className={aStyles.howToNum}>{i + 1}</span>
                        <div className={aStyles.howToContent}>
                          <span className={aStyles.howToArea}>{d.name}</span>
                          <p className={aStyles.howToGuidance}>{d.duration} · {d.frequency}</p>
                        </div>
                        {hasTs && (
                          <button className={`${aStyles.loopBtn} ${drillLooping ? aStyles.loopBtnActive : ''}`}
                            onClick={() => { playTick(); drillLooping ? stopLoop() : startLoop(flag) }}>
                            <svg viewBox="0 0 24 24" width="12" height="12" fill="none" stroke="currentColor" strokeWidth="2.5" strokeLinecap="round" strokeLinejoin="round">
                              <path d="M21.5 2v6h-6M21.34 15.57a10 10 0 1 1-.57-8.38l5.67-5.67" />
                            </svg>
                            {drillLooping ? 'Stop' : 'Loop'}
                          </button>
                        )}
                      </div>
                    )
                  })}
                </div>
              </div>
            )}
          </>
        ) : null}

        {!isDemoTake && practiceTargets.length > 0 && (
          <div className={aStyles.howToCard} style={{ marginTop: 16 }}>
            <h3 className={aStyles.howToTitle}>Practice suggestions from your sheet music</h3>
            {practiceInsights?.scope?.partial && (
              <p className={aStyles.howToGuidance} style={{ marginBottom: 14 }}>
                {practiceInsights.scope.note || 'Scoped to the portion of the score that could be read — not the complete piece.'}
              </p>
            )}
            <div className={aStyles.howToList}>
              {practiceTargets.map((t, i) => {
                const measureLabel = t.measureEnd > t.measureStart
                  ? `Measures ${t.measureStart}–${t.measureEnd}`
                  : `Measure ${t.measureStart}`
                const voiceLabel = t.part != null
                  ? ` · Part ${t.part + 1}${t.voice != null ? `, Voice ${t.voice + 1}` : ''}`
                  : ''
                return (
                  <div key={i} className={aStyles.howToItem}>
                    <span className={aStyles.howToNum}>{i + 1}</span>
                    <div className={aStyles.howToContent}>
                      <span className={aStyles.howToArea}>
                        {measureLabel}{voiceLabel} · {PRACTICE_CHARACTERISTIC_LABEL[t.characteristic] || 'Notable passage'}
                      </span>
                      <p className={aStyles.howToGuidance}>{t.suggestion}</p>
                      <span className={aStyles.summaryEyebrow} style={{ marginTop: 6, marginBottom: 0 }}>
                        Based on your sheet music
                      </span>
                    </div>
                  </div>
                )
              })}
            </div>
          </div>
        )}
      </div>

      </div>

      {/* ── Explain screen ──────────────────────────────────────────────────
          Absolutely positioned inside .page (which is position:relative), NOT
          fixed: a fixed overlay would sit under AppShell's 72px sidebar, and
          /#/demo renders outside AppShell so that bug would not show up in the
          demo. Covering the analysis area is also the right scope — the back
          button returns you to the analysis, not out of the app. */}
      {explainFlag && (
        <div className={aStyles.explainScreen} role="dialog" aria-modal="true"
             aria-label={`Explanation: ${explainFlag.title}`}>
          <div className={aStyles.explainHeader}>
            <button className={aStyles.explainBack} onClick={closeExplain}>
              <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor"
                   strokeWidth="2.5" strokeLinecap="round" strokeLinejoin="round">
                <path d="M19 12H5M12 19l-7-7 7-7" />
              </svg>
              Back
            </button>
            <div className={aStyles.explainHeaderInfo}>
              <span className={aStyles.explainMeta}>
                M. {explainFlag.measure}{explainFlag.measure_end ? `–${explainFlag.measure_end}` : ''}
                {' · '}{(explainFlag.type ?? '').toUpperCase()}
              </span>
              <h2 className={aStyles.explainTitle}>{explainFlag.title}</h2>
            </div>
          </div>

          <div className={aStyles.explainBody} ref={explainScrollRef}>
            {explainTurns.map((t, i) => (
              t.role === 'user' ? (
                <div key={i} className={aStyles.explainQuestion}>{t.content}</div>
              ) : (
                <div key={i} className={aStyles.explainAnswer}>{renderExplainText(t.content)}</div>
              )
            ))}
            {explainLoading && (
              <div className={aStyles.explainThinking}>
                <span className={aStyles.explainDot} /><span className={aStyles.explainDot} />
                <span className={aStyles.explainDot} />
              </div>
            )}
          </div>

          <div className={aStyles.explainAsk}>
            <input
              className={aStyles.explainInput}
              value={explainInput}
              onChange={e => setExplainInput(e.target.value)}
              onKeyDown={e => { if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); sendExplainQuestion() } }}
              placeholder="Ask a follow-up about this issue…"
              disabled={explainLoading}
            />
            <button className={aStyles.explainSend}
                    onClick={sendExplainQuestion}
                    disabled={explainLoading || !explainInput.trim()}>
              <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor"
                   strokeWidth="2.5" strokeLinecap="round" strokeLinejoin="round">
                <path d="M5 12h14M12 5l7 7-7 7" />
              </svg>
            </button>
          </div>
        </div>
      )}

      {showAnalysisIntro && (
        <AnalysisOnboarding onClose={() => setShowAnalysisIntro(false)} />
      )}

      {showScoreCorrection && (
        <ScoreCorrectionModal
          scorePath={take?.score_path || null}
          scorePaths={take?.score_paths?.length ? take.score_paths : null}
          canReanalyze={Boolean(take?.video_path) && !isDemoTake}
          onReanalyze={kickoffReanalysis}
          onCorrected={() => setShowScoreCorrection(false)}
          onClose={() => setShowScoreCorrection(false)}
        />
      )}
    </div>
  )
}
