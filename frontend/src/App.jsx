import { useEffect, useRef, useState } from 'react'
import { api } from './services/api'
import './App.css'

const navigation = [
  { id: 'overview', label: 'Overview', marker: 'OV' },
  { id: 'live', label: 'Live Meeting', marker: 'LI' },
  { id: 'meetings', label: 'Meetings', marker: 'MT' },
  { id: 'tasks', label: 'Action items', marker: 'AC' },
]

const languageNames = { en: 'English', hi: 'Hindi', mr: 'Marathi' }
const todayISODate = () => new Date().toISOString().slice(0, 10)

function formatDate(value) {
  if (!value) return 'Date not set'
  const parsed = new Date(`${value.slice(0, 10)}T00:00:00`)
  return Number.isNaN(parsed.getTime())
    ? value
    : new Intl.DateTimeFormat('en', { day: 'numeric', month: 'short', year: 'numeric' }).format(parsed)
}

function formatDuration(seconds) {
  const minutes = Math.floor(seconds / 60).toString().padStart(2, '0')
  const remainingSeconds = (seconds % 60).toString().padStart(2, '0')
  return `${minutes}:${remainingSeconds}`
}

function formatBytes(bytes) {
  if (!bytes) return '0 bytes'
  return bytes < 1024 * 1024
    ? `${Math.ceil(bytes / 1024)} KB`
    : `${(bytes / (1024 * 1024)).toFixed(1)} MB`
}

async function sha256Hex(blob) {
  if (!window.crypto?.subtle) {
    throw new Error('This browser cannot verify the audio upload securely. Use current Chrome and retry.')
  }
  const digest = await window.crypto.subtle.digest('SHA-256', await blob.arrayBuffer())
  return Array.from(new Uint8Array(digest), (byte) => byte.toString(16).padStart(2, '0')).join('')
}

async function validateRecordingBlob(blob, expectedDuration) {
  const signature = new Uint8Array(await blob.slice(0, 4).arrayBuffer())
  const mediaType = blob.type.toLowerCase()
  const isWebm = mediaType.includes('webm')
    && signature.every((byte, index) => byte === [0x1a, 0x45, 0xdf, 0xa3][index])
  const isOgg = mediaType.includes('ogg')
    && String.fromCharCode(...signature) === 'OggS'
  const isMp4 = mediaType.includes('mp4')
    && String.fromCharCode(...new Uint8Array(await blob.slice(4, 8).arrayBuffer())) === 'ftyp'
  if (!isWebm && !isOgg && !isMp4) {
    throw new Error('The saved recording does not have a valid header for its reported audio format. It was not uploaded.')
  }

  const context = new window.AudioContext()
  try {
    const audio = await context.decodeAudioData(await blob.arrayBuffer())
    if (!audio.length || !Number.isFinite(audio.duration) || audio.duration <= 0) {
      throw new Error('The saved WebM contains no decodable audio. It was not uploaded.')
    }

    let peak = 0
    let squareSum = 0
    let sampleCount = 0
    const sampleStride = Math.max(1, Math.floor(audio.length / 1_000_000))
    const windowSize = Math.max(1, Math.floor(audio.sampleRate / 10))
    let activeWindows = 0
    for (let channel = 0; channel < audio.numberOfChannels; channel += 1) {
      const samples = audio.getChannelData(channel)
      for (let index = 0; index < samples.length; index += sampleStride) {
        const magnitude = Math.abs(samples[index])
        peak = Math.max(peak, magnitude)
        squareSum += samples[index] * samples[index]
        sampleCount += 1
      }
      for (let start = 0; start < samples.length; start += windowSize) {
        const end = Math.min(start + windowSize, samples.length)
        const stride = Math.max(1, Math.floor((end - start) / 2048))
        let windowSquares = 0
        let windowSamples = 0
        for (let index = start; index < end; index += stride) {
          windowSquares += samples[index] * samples[index]
          windowSamples += 1
        }
        if (Math.sqrt(windowSquares / windowSamples) > 0.0001) activeWindows += 1
      }
    }

    if (peak < 0.00001) {
      throw new Error('The saved recording decodes to silence. Confirm Meet is playing audio and Chrome shared tab audio, then record again.')
    }
    if (Math.abs(audio.duration - expectedDuration) > Math.max(3, expectedDuration * 0.1)) {
      throw new Error(`The decoded audio duration (${audio.duration.toFixed(1)} seconds) does not match the recording timer (${expectedDuration} seconds). The file may be incomplete; it was not uploaded.`)
    }

    const nonSilentPercent = Math.min(
      100,
      (activeWindows / (audio.numberOfChannels * Math.ceil(audio.duration * 10))) * 100,
    )
    return {
      duration: audio.duration,
      sampleRate: audio.sampleRate,
      channelCount: audio.numberOfChannels,
      peakDbfs: 20 * Math.log10(peak),
      rmsDbfs: 20 * Math.log10(Math.sqrt(squareSum / sampleCount)),
      nonSilentPercent,
      validationError: nonSilentPercent < 10
        ? `Only ${nonSilentPercent.toFixed(1)}% of the decoded recording has measurable audio. This is too sparse to upload as a meeting recording; confirm Meet is playing through the selected tab with Share tab audio enabled, then record again.`
        : '',
    }
  } catch (validationError) {
    if (validationError instanceof Error && [
      'The saved recording',
      'The saved WebM',
    'The saved recording decodes to silence',
    'The decoded audio',
    ].some((prefix) => validationError.message.startsWith(prefix))) {
      throw validationError
    }
    throw new Error('Chrome could not decode the saved audio for validation. The recording was not uploaded; retry in current Chrome or record again.')
  } finally {
    await context.close()
  }
}

function analysisLabel(source) {
  if (source === 'groq') return 'Groq AI'
  if (source === 'rule_based') return 'Local rule-based fallback'
  if (source === 'openai') return 'Previously generated (OpenAI)'
  return 'Not analyzed'
}

function processingLabel(status) {
  return ({
    created: 'Recording not uploaded',
    transcribing: 'Transcribing with Groq',
    analyzing: 'Generating MoM with Groq',
    transcript_ready: 'Transcript ready',
    transcription_failed: 'Transcription failed',
    analysis_failed: 'MoM generation failed',
    completed: 'Completed',
  })[status] || 'Not started'
}

function App() {
  const [activeView, setActiveView] = useState('overview')
  const [meetings, setMeetings] = useState([])
  const [tasks, setTasks] = useState([])
  const [selectedMeeting, setSelectedMeeting] = useState(null)
  const [apiOnline, setApiOnline] = useState(false)
  const [loading, setLoading] = useState(true)
  const [submitting, setSubmitting] = useState(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [title, setTitle] = useState('')
  const [meetingDate, setMeetingDate] = useState(todayISODate)
  const [participants, setParticipants] = useState('')
  const [language, setLanguage] = useState('en')
  const [transcript, setTranscript] = useState('')
  const [liveTitle, setLiveTitle] = useState('')
  const [liveParticipants, setLiveParticipants] = useState('')
  const [liveLanguage, setLiveLanguage] = useState('en')
  const [liveStage, setLiveStage] = useState('idle')
  const [recordingSeconds, setRecordingSeconds] = useState(0)
  const [sharedTabAudio, setSharedTabAudio] = useState(false)
  const [audioSignalDetected, setAudioSignalDetected] = useState(false)
  const [audioCaptureState, setAudioCaptureState] = useState('idle')
  const [audioLevels, setAudioLevels] = useState({ rmsDbfs: null, peakDbfs: null })
  const [pendingRecording, setPendingRecording] = useState(null)
  const [actualAudioDuration, setActualAudioDuration] = useState(null)
  const [audioReviewConfirmed, setAudioReviewConfirmed] = useState(false)
  const [audioReviewPlayed, setAudioReviewPlayed] = useState(false)
  const recorderRef = useRef(null)
  const displayStreamRef = useRef(null)
  const audioChunksRef = useRef([])
  const liveMeetingIdRef = useRef(null)
  const recordingStartedAtRef = useRef(0)
  const audioSignalDetectedRef = useRef(false)
  const recordingFailureRef = useRef('')
  const audioContextRef = useRef(null)
  const audioMonitorFrameRef = useRef(null)
  const audioMonitorTrackRef = useRef(null)
  const audioMetricsUpdatedAtRef = useRef(0)
  const audioMetricsLoggedAtRef = useRef(0)
  const previousAudioLevelRef = useRef('unknown')
  const pendingRecordingUrlRef = useRef(null)
  const uploadInProgressRef = useRef(false)

  async function refreshData() {
    try {
      const [meetingRows, taskRows] = await Promise.all([api.meetings(), api.tasks()])
      setMeetings(meetingRows)
      setTasks(taskRows)
      setApiOnline(true)
      setError('')
    } catch (requestError) {
      setApiOnline(false)
      setError(requestError.message)
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => {
    let active = true
    Promise.all([api.meetings(), api.tasks()])
      .then(([meetingRows, taskRows]) => {
        if (!active) return
        setMeetings(meetingRows)
        setTasks(taskRows)
        setApiOnline(true)
      })
      .catch((requestError) => {
        if (!active) return
        setApiOnline(false)
        setError(requestError.message)
      })
      .finally(() => {
        if (active) setLoading(false)
      })
    return () => { active = false }
  }, [])

  useEffect(() => {
    if (liveStage !== 'recording') return undefined
    const timer = window.setInterval(() => {
      setRecordingSeconds(Math.floor((Date.now() - recordingStartedAtRef.current) / 1000))
    }, 1000)
    return () => window.clearInterval(timer)
  }, [liveStage])

  useEffect(() => () => {
    if (pendingRecordingUrlRef.current) URL.revokeObjectURL(pendingRecordingUrlRef.current)
  }, [])

  function startCreateMeeting() {
    setTitle('')
    setMeetingDate(todayISODate())
    setParticipants('')
    setLanguage('en')
    setTranscript('')
    setError('')
    setNotice('')
    setActiveView('create')
  }

  async function openMeeting(meetingId) {
    setError('')
    try {
      setSelectedMeeting(await api.meeting(meetingId))
      setActiveView('detail')
    } catch (requestError) {
      setError(requestError.message)
    }
  }

  async function submitMeeting(event) {
    event.preventDefault()
    setSubmitting(true)
    setError('')
    setNotice('')
    let savedMeeting
    try {
      savedMeeting = await api.createMeeting({
        title,
        meeting_date: meetingDate,
        participants: participants.split(',').map((name) => name.trim()).filter(Boolean),
        language,
        transcript,
      })
      setSelectedMeeting(savedMeeting)
      setActiveView('detail')
      const processedMeeting = await api.processMeeting(savedMeeting.id)
      setSelectedMeeting(processedMeeting)
      setNotice('Meeting saved and minutes generated.')
      await refreshData()
    } catch (requestError) {
      const failureMessage = requestError.message
      if (savedMeeting) {
        setSelectedMeeting(await api.meeting(savedMeeting.id).catch(() => savedMeeting))
        setActiveView('detail')
        await refreshData()
      }
      setError(failureMessage)
    } finally {
      setSubmitting(false)
    }
  }

  async function loadSampleTranscript() {
    try {
      const response = await fetch('/sample_transcript.txt')
      if (!response.ok) throw new Error('Sample transcript could not be loaded.')
      setTranscript(await response.text())
      setNotice('Sample transcript loaded. Update the title or participants if needed.')
    } catch (requestError) {
      setError(requestError.message)
    }
  }

  function releaseDisplayStream() {
    displayStreamRef.current?.getTracks().forEach((track) => track.stop())
    displayStreamRef.current = null
  }

  function stopAudioMonitor() {
    if (audioMonitorTrackRef.current) {
      audioMonitorTrackRef.current.stop()
      audioMonitorTrackRef.current = null
    }
    if (audioMonitorFrameRef.current) {
      window.cancelAnimationFrame(audioMonitorFrameRef.current)
      audioMonitorFrameRef.current = null
    }
    if (audioContextRef.current) {
      void audioContextRef.current.close()
      audioContextRef.current = null
    }
  }

  async function monitorAudioTrack(track, audioContext) {
    if (!audioContext) {
      setAudioCaptureState('unavailable')
      return false
    }
    if (audioContext.state !== 'running') await audioContext.resume()
    if (audioContext.state !== 'running') {
      setAudioCaptureState('unavailable')
      return false
    }

    const monitorTrack = track.clone()
    audioMonitorTrackRef.current = monitorTrack
    const analyser = audioContext.createAnalyser()
    analyser.fftSize = 2048
    const source = audioContext.createMediaStreamSource(new MediaStream([monitorTrack]))
    const silentMonitor = audioContext.createGain()
    silentMonitor.gain.value = 0
    source.connect(analyser)
    analyser.connect(silentMonitor)
    silentMonitor.connect(audioContext.destination)
    const samples = new Float32Array(analyser.fftSize)
    const checkAudioSignal = () => {
      if (monitorTrack.readyState !== 'live' || !recorderRef.current || recorderRef.current.state !== 'recording') {
        audioMonitorFrameRef.current = null
        return
      }
      analyser.getFloatTimeDomainData(samples)
      let energy = 0
      let peak = 0
      for (const sample of samples) {
        const magnitude = Math.abs(sample)
        energy += sample * sample
        peak = Math.max(peak, magnitude)
      }
      const rms = Math.sqrt(energy / samples.length)
      const rmsDbfs = rms > 0 ? 20 * Math.log10(rms) : -Infinity
      const peakDbfs = peak > 0 ? 20 * Math.log10(peak) : -Infinity
      const hasSignal = rmsDbfs > -75 || peakDbfs > -60
      const levelState = hasSignal ? 'signal' : 'silent'
      const now = Date.now()
      if (now - audioMetricsUpdatedAtRef.current >= 250) {
        audioMetricsUpdatedAtRef.current = now
        setAudioLevels({ rmsDbfs, peakDbfs })
      }
      if (levelState !== previousAudioLevelRef.current) {
        previousAudioLevelRef.current = levelState
        setAudioCaptureState(hasSignal ? 'detected' : 'silent')
        console.info('[Meet2Act] Captured tab audio level changed', {
          recorderState: recorderRef.current?.state,
          readyState: monitorTrack.readyState,
          enabled: monitorTrack.enabled,
          muted: monitorTrack.muted,
          rmsDbfs: Number.isFinite(rmsDbfs) ? Number(rmsDbfs.toFixed(1)) : '-Infinity',
          peakDbfs: Number.isFinite(peakDbfs) ? Number(peakDbfs.toFixed(1)) : '-Infinity',
        })
      }
      if (hasSignal && !audioSignalDetectedRef.current) {
        audioSignalDetectedRef.current = true
        setAudioSignalDetected(true)
      }
      if (now - audioMetricsLoggedAtRef.current >= 2000) {
        audioMetricsLoggedAtRef.current = now
        console.info('[Meet2Act] Captured tab audio samples', {
          recorderState: recorderRef.current?.state,
          readyState: monitorTrack.readyState,
          enabled: monitorTrack.enabled,
          muted: monitorTrack.muted,
          settings: {
            sampleRate: monitorTrack.getSettings().sampleRate,
            channelCount: monitorTrack.getSettings().channelCount,
            displaySurface: monitorTrack.getSettings().displaySurface,
          },
          rmsDbfs: Number.isFinite(rmsDbfs) ? Number(rmsDbfs.toFixed(1)) : '-Infinity',
          peakDbfs: Number.isFinite(peakDbfs) ? Number(peakDbfs.toFixed(1)) : '-Infinity',
        })
      }
      audioMonitorFrameRef.current = window.requestAnimationFrame(checkAudioSignal)
    }
    checkAudioSignal()
    return true
  }

  async function uploadRecording(recording) {
    const {
      file: audioFile,
      duration,
      signalDetected,
      audioDiagnostics,
      audioValidation,
    } = recording
    let meetingId = recording.meetingId || null
    let uploadStage = 'meeting setup'
    let audioAccepted = false
    setSubmitting(true)
    setError('')
    setNotice('')
    setLiveStage('uploading')
    try {
      if (!(audioFile instanceof Blob) || !audioFile.size) {
        throw new Error('The confirmed recording is missing or empty. It was not uploaded.')
      }
      const expectedAudioHash = await sha256Hex(audioFile)
      const meeting = meetingId
        ? await api.meeting(meetingId)
        : await api.createMeeting({
          title: liveTitle.trim(),
          meeting_date: todayISODate(),
          participants: liveParticipants.split(',').map((name) => name.trim()).filter(Boolean),
          language: liveLanguage,
          transcript: '',
          client_request_id: recording.clientRequestId,
        })
      meetingId = meeting.id
      liveMeetingIdRef.current = meetingId
      setPendingRecording((current) => current?.file === audioFile
        ? { ...current, meetingId }
        : current)
      setActualAudioDuration({ meetingId, seconds: audioValidation.duration })
      setSelectedMeeting(meeting)
      uploadStage = 'audio upload'
      const uploaded = await api.uploadAudio(
        meetingId,
        audioFile,
        duration,
        audioValidation.duration,
        signalDetected,
        audioDiagnostics.trackCount,
        audioDiagnostics.trackState,
      )
      if (uploaded.audio_size_bytes !== audioFile.size || uploaded.audio_sha256 !== expectedAudioHash) {
        throw new Error('Meet2Act did not confirm the original audio bytes. The recording is retained here; retry the upload.')
      }
      audioAccepted = true
      setSelectedMeeting(uploaded)
      if (pendingRecordingUrlRef.current) URL.revokeObjectURL(pendingRecordingUrlRef.current)
      pendingRecordingUrlRef.current = null
      setPendingRecording(null)
      setAudioReviewConfirmed(false)
      setAudioReviewPlayed(false)
      uploadStage = 'transcription'
      setLiveStage('transcribing')
      let transcriptStatus = await api.meetingTranscript(meetingId)
      let checks = 0
      while (['transcribing', 'analyzing'].includes(transcriptStatus.processing_status) && checks < 240) {
        if (transcriptStatus.processing_status === 'analyzing') setLiveStage('analyzing')
        await new Promise((resolve) => window.setTimeout(resolve, 1000))
        transcriptStatus = await api.meetingTranscript(meetingId)
        checks += 1
      }
      if (transcriptStatus.processing_status === 'transcription_failed') {
        throw new Error(`Groq transcription failed: ${transcriptStatus.processing_error || 'No transcript was returned.'}`)
      }
      if (transcriptStatus.processing_status === 'analysis_failed') {
        throw new Error(`Groq MoM generation failed: ${transcriptStatus.processing_error || 'The transcript was saved.'}`)
      }
      if (['transcribing', 'analyzing'].includes(transcriptStatus.processing_status)) {
        throw new Error('Audio processing took too long. Open the meeting from history to check its saved status.')
      }
      if (!transcriptStatus.transcript) {
        throw new Error('Transcription did not return any speech. Check that the selected tab had audible meeting audio.')
      }
      uploadStage = 'MoM generation'
      setLiveStage('analyzing')
      const analysis = transcriptStatus.processing_status === 'completed'
        ? await api.meeting(meetingId)
        : await api.processMeeting(meetingId)
      setSelectedMeeting(analysis)
      setLiveStage('complete')
      setActiveView('detail')
      setNotice('Recording transcribed and meeting minutes generated.')
      await refreshData()
    } catch (requestError) {
      let failureMessage = `${uploadStage} failed: ${requestError.message}`
      setLiveStage('failed')
      if (meetingId) {
        const savedMeeting = await api.meeting(meetingId).catch(() => null)
        if (savedMeeting) {
          setSelectedMeeting(savedMeeting)
          audioAccepted = audioAccepted || (
            savedMeeting.audio_size_bytes === audioFile.size
            && savedMeeting.audio_sha256
            && savedMeeting.audio_sha256 === await sha256Hex(audioFile)
          )
        }
        if (audioAccepted) {
          if (pendingRecordingUrlRef.current) URL.revokeObjectURL(pendingRecordingUrlRef.current)
          pendingRecordingUrlRef.current = null
          setPendingRecording(null)
          setAudioReviewConfirmed(false)
          setAudioReviewPlayed(false)
          setActiveView('detail')
        } else {
          setPendingRecording((current) => current?.file === audioFile
            ? { ...current, meetingId }
            : current)
          setLiveStage('review_audio')
          setActiveView('live')
        }
        await refreshData()
      } else {
        setLiveStage('review_audio')
      }
      setError(failureMessage)
    } finally {
      liveMeetingIdRef.current = null
      setSubmitting(false)
    }
  }

  function discardPendingRecording() {
    if (pendingRecordingUrlRef.current) URL.revokeObjectURL(pendingRecordingUrlRef.current)
    pendingRecordingUrlRef.current = null
    setPendingRecording(null)
    setAudioReviewConfirmed(false)
    setAudioReviewPlayed(false)
    setLiveStage('idle')
    setAudioSignalDetected(false)
    audioSignalDetectedRef.current = false
    setAudioCaptureState('idle')
  }

  async function uploadPendingRecording() {
    if (
      uploadInProgressRef.current
      || !pendingRecording
      || pendingRecording.validationError
      || !audioReviewConfirmed
    ) return
    uploadInProgressRef.current = true
    try {
      await uploadRecording(pendingRecording)
    } finally {
      uploadInProgressRef.current = false
    }
  }

  async function startLiveRecording() {
    setError('')
    setNotice('')
    if (!liveTitle.trim()) {
      setError('Enter a meeting title before starting the recording.')
      return
    }
    if (!navigator.mediaDevices?.getDisplayMedia || !window.MediaRecorder) {
      setError('This browser does not support tab-audio recording. Use an up-to-date Chrome desktop browser.')
      setLiveStage('failed')
      return
    }

    setLiveStage('requesting')
    setSharedTabAudio(false)
    setAudioSignalDetected(false)
    setAudioCaptureState('starting')
    if (pendingRecordingUrlRef.current) URL.revokeObjectURL(pendingRecordingUrlRef.current)
    pendingRecordingUrlRef.current = null
    setPendingRecording(null)
    setAudioReviewConfirmed(false)
    setAudioReviewPlayed(false)
    audioSignalDetectedRef.current = false
    recordingFailureRef.current = ''
    liveMeetingIdRef.current = null
    audioChunksRef.current = []
    setRecordingSeconds(0)
    try {
      let audioContext = null
      try {
        audioContext = window.AudioContext ? new window.AudioContext() : null
      } catch {
        setAudioCaptureState('unavailable')
      }
      audioContextRef.current = audioContext
      if (audioContext) void audioContext.resume().catch(() => undefined)
      const displayStream = await navigator.mediaDevices.getDisplayMedia({
        video: true,
        audio: true,
      })
      displayStreamRef.current = displayStream
      const videoTrack = displayStream.getVideoTracks()[0]
      const selectedSurface = videoTrack?.getSettings().displaySurface
      if (selectedSurface !== 'browser') {
        releaseDisplayStream()
        setLiveStage('failed')
        throw new Error('Chrome did not confirm a browser-tab capture. Stop and select the Google Meet tab in the share picker.')
      }
      const audioTracks = displayStream.getAudioTracks()
      if (!audioTracks.length) {
        releaseDisplayStream()
        setLiveStage('failed')
        setAudioCaptureState('missing')
        throw new Error('No tab audio was shared. Select the Google Meet tab and enable “Share tab audio” in Chrome’s picker.')
      }
      console.info('[Meet2Act] Chrome display capture returned tab audio', {
        displaySurface: selectedSurface,
        videoTrackCount: displayStream.getVideoTracks().length,
        audioTrackCount: audioTracks.length,
        audioTracks: audioTracks.map((track) => ({
          readyState: track.readyState,
          enabled: track.enabled,
          muted: track.muted,
          settings: {
            sampleRate: track.getSettings().sampleRate,
            channelCount: track.getSettings().channelCount,
            displaySurface: track.getSettings().displaySurface,
          },
        })),
      })
      if (audioTracks.some((track) => track.readyState !== 'live' || !track.enabled)) {
        releaseDisplayStream()
        setLiveStage('failed')
        throw new Error('Chrome returned a non-live or disabled tab-audio track. No microphone fallback is available; enable Share tab audio and try again.')
      }
      audioTracks.forEach((track) => {
        track.addEventListener('mute', () => setAudioCaptureState('muted'))
        track.addEventListener('unmute', () => setAudioCaptureState('waiting'))
        track.addEventListener('ended', () => setAudioCaptureState('ended'))
      })

      const audioStream = new MediaStream(audioTracks)
      if (audioStream.getAudioTracks().length !== audioTracks.length || audioStream.getVideoTracks().length !== 0) {
        releaseDisplayStream()
        setLiveStage('failed')
        throw new Error('The selected tab audio stream could not be isolated for recording. No recording was uploaded.')
      }
      const supportedTypes = ['audio/webm;codecs=opus', 'audio/webm']
      const mimeType = supportedTypes.find((type) => MediaRecorder.isTypeSupported(type))
      if (!mimeType) {
        releaseDisplayStream()
        setLiveStage('failed')
        throw new Error('This browser cannot record the selected tab as WebM/Opus audio. Update Chrome and try again.')
      }
      const recorder = new MediaRecorder(audioStream, { mimeType })
      recorderRef.current = recorder
      console.info('[Meet2Act] MediaRecorder configured', {
        mimeType: recorder.mimeType,
        state: recorder.state,
        inputAudioTrackCount: audioStream.getAudioTracks().length,
        inputVideoTrackCount: audioStream.getVideoTracks().length,
      })
      recorder.ondataavailable = (event) => {
        if (event.data.size > 0) audioChunksRef.current.push(event.data)
      }
      recorder.onerror = () => {
        recordingFailureRef.current = 'The browser could not record the shared tab audio. Check Chrome permissions and try again.'
        setError(recordingFailureRef.current)
        if (recorder.state !== 'inactive') recorder.stop()
      }
      recorder.onstop = async () => {
        const chunkCount = audioChunksRef.current.length
        const chunkBytes = audioChunksRef.current.reduce((total, chunk) => total + chunk.size, 0)
        const selectedTrackSettings = audioTracks.map((track) => track.getSettings())
        const audioDiagnostics = {
          trackCount: audioTracks.length,
          trackState: audioTracks.map((track, index) => {
            const settings = selectedTrackSettings[index]
            const details = [
              settings.sampleRate ? `${settings.sampleRate}Hz` : '',
              settings.channelCount ? `${settings.channelCount}ch` : '',
              selectedSurface ? `surface=${selectedSurface}` : '',
            ].filter(Boolean).join('/')
            return `${track.readyState}/${track.enabled ? 'enabled' : 'disabled'}/${track.muted ? 'muted' : 'unmuted'}${details ? ` (${details})` : ''}`
          }).join(', ') || 'no audio tracks',
        }
        console.info('[Meet2Act] MediaRecorder stopped after final dataavailable event', {
          chunks: chunkCount,
          bytes: chunkBytes,
          mimeType: recorder.mimeType,
          tracks: audioTracks.map((track) => ({
            readyState: track.readyState,
            enabled: track.enabled,
            muted: track.muted,
            settings: {
              sampleRate: track.getSettings().sampleRate,
              channelCount: track.getSettings().channelCount,
              displaySurface: track.getSettings().displaySurface,
            },
          })),
        })
        releaseDisplayStream()
        stopAudioMonitor()
        const measuredDuration = (Date.now() - recordingStartedAtRef.current) / 1000
        const duration = Math.max(1, Math.round(measuredDuration))
        setRecordingSeconds(duration)
        const chunks = audioChunksRef.current
        audioChunksRef.current = []
        setSharedTabAudio(false)
        if (recordingFailureRef.current) {
          setLiveStage('failed')
          return
        }
        if (measuredDuration < 3) {
          setError('Recording was too short to process reliably. Record at least 3 seconds and try again.')
          setLiveStage('failed')
          return
        }
        if (!chunks.length) {
          setError('The recording contains no audio data. Confirm tab audio sharing and record again.')
          setLiveStage('failed')
          releaseDisplayStream()
          return
        }

        const blob = new Blob(chunks, { type: recorder.mimeType || mimeType })
        if (blob.size !== chunkBytes) {
          setError('The completed audio file size did not match its collected chunks. It was not uploaded.')
          setLiveStage('failed')
          return
        }
        if (!blob.size) {
          setError('The recording file is empty. Confirm tab audio sharing and record again.')
          setLiveStage('failed')
          releaseDisplayStream()
          return
        }
        if (blob.size > 25 * 1024 * 1024) {
          setError(`Recording is ${formatBytes(blob.size)}; the maximum upload size is 25 MB. Record a shorter segment.`)
          setLiveStage('failed')
          return
        }
        const contentType = blob.type.split(';', 1)[0].toLowerCase()
        if (!['audio/webm', 'audio/ogg', 'audio/mp4'].includes(contentType)) {
          setError(`The browser produced an unsupported recording type (${contentType || 'unknown'}). Try Chrome with WebM/Opus support.`)
          setLiveStage('failed')
          return
        }
        if (duration < 10 || blob.size < duration * 700) {
          setNotice('The recording is unusually short or small. Check that the transcript includes the full conversation before relying on its minutes.')
        }
        const extension = blob.type.includes('ogg') ? 'ogg' : blob.type.includes('mp4') ? 'm4a' : 'webm'
        const audioFile = new File([blob], `meet2act-recording-${Date.now()}.${extension}`, { type: blob.type })
        recorderRef.current = null
        let audioValidation = null
        let validationError = ''
        try {
          audioValidation = await validateRecordingBlob(blob, duration)
          validationError = audioValidation.validationError
        } catch (validationFailure) {
          validationError = validationFailure.message
        }
        const previewUrl = URL.createObjectURL(blob)
        pendingRecordingUrlRef.current = previewUrl
        setPendingRecording({
          file: audioFile,
          duration,
          signalDetected: audioSignalDetectedRef.current,
          audioDiagnostics,
          audioValidation,
          clientRequestId: window.crypto.randomUUID(),
          validationError,
          url: previewUrl,
        })
        setAudioReviewConfirmed(false)
        setAudioReviewPlayed(false)
        setLiveStage('review_audio')
        if (validationError) setError(validationError)
        else setNotice('Play the saved recording and confirm you can hear the actual meeting conversation before uploading this exact file.')
      }
      recorder.start(1000)
      recordingStartedAtRef.current = Date.now()
      audioMetricsUpdatedAtRef.current = 0
      audioMetricsLoggedAtRef.current = 0
      previousAudioLevelRef.current = 'unknown'
      setAudioLevels({ rmsDbfs: null, peakDbfs: null })
      const monitorReady = await monitorAudioTrack(audioTracks[0], audioContext)
      if (!monitorReady) {
        console.warn('[Meet2Act] Audio analyser could not start; recording is retained for review but cannot be uploaded automatically.')
      }
      setSharedTabAudio(true)
      setLiveStage('recording')
      const stopOnTrackEnd = () => {
        if (recorder.state !== 'inactive') recorder.stop()
      }
      displayStream.getVideoTracks()[0]?.addEventListener('ended', stopOnTrackEnd, { once: true })
      audioTracks.forEach((track) => track.addEventListener('ended', stopOnTrackEnd, { once: true }))
      if (displayStream.getVideoTracks()[0]?.readyState === 'ended' || audioTracks.some((track) => track.readyState === 'ended')) {
        stopOnTrackEnd()
      }
    } catch (requestError) {
      stopAudioMonitor()
      releaseDisplayStream()
      setLiveStage('failed')
      if (requestError.name === 'NotAllowedError') {
        setError('Screen sharing was canceled or blocked. Allow sharing, then select the Google Meet tab and its audio.')
      } else {
        setError(requestError.message || 'Could not start recording. Check browser permissions and try again.')
      }
    }
  }

  function stopLiveRecording() {
    const recorder = recorderRef.current
    if (recorder && recorder.state !== 'inactive') recorder.stop()
  }

  function downloadTranscript(meeting) {
    if (!meeting.transcript) {
      setError('There is no transcript to download yet.')
      return
    }
    const blob = new Blob([meeting.transcript], { type: 'text/plain;charset=utf-8' })
    const url = URL.createObjectURL(blob)
    const link = document.createElement('a')
    link.href = url
    link.download = `${meeting.title.trim().replace(/[^a-z0-9]+/gi, '-').replace(/^-|-$/g, '') || 'meeting'}-transcript.txt`
    link.click()
    window.setTimeout(() => URL.revokeObjectURL(url), 1000)
  }

  async function processMeeting(meetingId) {
    setSubmitting(true)
    setError('')
    try {
      const result = await api.processMeeting(meetingId)
      setSelectedMeeting(result)
      setNotice('Minutes generated successfully.')
      await refreshData()
    } catch (requestError) {
      setError(requestError.message)
      if (selectedMeeting?.id === meetingId) {
        setSelectedMeeting(await api.meeting(meetingId).catch(() => selectedMeeting))
      }
    } finally {
      setSubmitting(false)
    }
  }

  async function retrySavedRecording(meetingId) {
    setSubmitting(true)
    setLiveStage('transcribing')
    setError('')
    try {
      await api.retryTranscription(meetingId)
      let transcriptStatus = await api.meetingTranscript(meetingId)
      let checks = 0
      while (['transcribing', 'analyzing'].includes(transcriptStatus.processing_status) && checks < 240) {
        if (transcriptStatus.processing_status === 'analyzing') setLiveStage('analyzing')
        await new Promise((resolve) => window.setTimeout(resolve, 1000))
        transcriptStatus = await api.meetingTranscript(meetingId)
        checks += 1
      }
      if (['transcription_failed', 'analysis_failed'].includes(transcriptStatus.processing_status)) {
        throw new Error(transcriptStatus.processing_error || 'Audio processing failed.')
      }
      if (transcriptStatus.processing_status !== 'completed') {
        throw new Error('Audio processing took too long. Check the meeting status and retry.')
      }
      setSelectedMeeting(await api.meeting(meetingId))
      setLiveStage('complete')
      setNotice('Saved audio transcribed and meeting minutes generated.')
      await refreshData()
    } catch (requestError) {
      setError(requestError.message)
      setLiveStage('failed')
      const savedMeeting = await api.meeting(meetingId).catch(() => null)
      if (savedMeeting) setSelectedMeeting(savedMeeting)
    } finally {
      setSubmitting(false)
    }
  }

  async function changeTaskStatus(task) {
    setError('')
    try {
      await api.updateTask(task.id, task.status === 'Completed' ? 'Pending' : 'Completed')
      await refreshData()
      if (selectedMeeting) setSelectedMeeting(await api.meeting(selectedMeeting.id))
    } catch (requestError) {
      setError(requestError.message)
    }
  }

  async function removeTask(taskId) {
    setError('')
    try {
      await api.deleteTask(taskId)
      await refreshData()
      if (selectedMeeting) setSelectedMeeting(await api.meeting(selectedMeeting.id))
    } catch (requestError) {
      setError(requestError.message)
    }
  }

  async function removeMeeting(meetingId) {
    if (!window.confirm('Delete this meeting and its action items?')) return
    setError('')
    try {
      await api.deleteMeeting(meetingId)
      setSelectedMeeting(null)
      setActiveView('meetings')
      setNotice('Meeting deleted.')
      await refreshData()
    } catch (requestError) {
      setError(requestError.message)
    }
  }

  async function downloadMeeting(meeting) {
    try {
      const mom = meeting.analysis_source
        ? meeting
        : await api.meetingMom(meeting.id)
      const lines = [
        `MINUTES OF MEETING: ${mom.title}`,
        `Date: ${formatDate(mom.meeting_date)}`,
        `Participants: ${mom.participants.join(', ') || 'Not specified'}`,
        `Language: ${languageNames[mom.language] || mom.language}`,
        `Analysis: ${analysisLabel(mom.analysis_source)}`,
        '',
        'SUMMARY', mom.summary || 'No summary generated.',
        '',
        'DISCUSSION POINTS', ...(mom.key_points || []).map((point) => `- ${point}`),
        '',
        'DECISIONS', ...(mom.decisions || []).map((decision) => `- ${decision}`),
        '',
        'ACTION ITEMS', ...(mom.tasks || []).map((task) =>
          `- ${task.task} | Assigned to: ${task.assigned_to} | Deadline: ${task.deadline || 'Not specified'} | ${task.status}`),
      ]
      const blob = new Blob([lines.join('\n')], { type: 'text/plain;charset=utf-8' })
      const url = URL.createObjectURL(blob)
      const link = document.createElement('a')
      link.href = url
      link.download = `${mom.title.trim().replace(/[^a-z0-9]+/gi, '-').replace(/^-|-$/g, '') || 'meeting'}-mom.txt`
      link.click()
      window.setTimeout(() => URL.revokeObjectURL(url), 1000)
    } catch (requestError) {
      setError(requestError.message)
    }
  }

  const viewTitle = activeView === 'detail'
    ? selectedMeeting?.title || 'Meeting details'
    : activeView === 'create'
      ? 'Create meeting'
      : navigation.find((item) => item.id === activeView)?.label || 'Overview'
  const generatedCount = meetings.filter((meeting) => meeting.analysis_source).length
  const pendingCount = tasks.filter((task) => task.status === 'Pending').length

  function renderTaskRows(rows, showMeeting = true) {
    if (!rows.length) return <div className="empty-state">No action items yet.</div>
    return (
      <div className="table-scroll">
        <table>
          <thead>
            <tr>
              <th>Action item</th>
              {showMeeting && <th>Meeting</th>}
              <th>Assigned to</th>
              <th>Deadline</th>
              <th>Status</th>
              <th aria-label="Actions" />
            </tr>
          </thead>
          <tbody>
            {rows.map((task) => (
              <tr key={task.id}>
                <td className="task-title">{task.task}</td>
                {showMeeting && (
                  <td>
                    <button className="text-button" onClick={() => openMeeting(task.meeting_id)}>
                      {task.meeting_title}
                    </button>
                  </td>
                )}
                <td>{task.assigned_to || 'Unassigned'}</td>
                <td>{task.deadline || <span className="muted">Not specified</span>}</td>
                <td><span className={`status-pill ${task.status === 'Completed' ? 'is-complete' : ''}`}>{task.status}</span></td>
                <td className="row-actions">
                  <button className="quiet-button" onClick={() => changeTaskStatus(task)}>
                    {task.status === 'Completed' ? 'Reopen' : 'Complete'}
                  </button>
                  <button className="icon-button danger-text" aria-label="Delete action item" title="Delete action item" onClick={() => removeTask(task.id)}>×</button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    )
  }

  function renderMeetingRows(rows) {
    if (!rows.length) {
      return (
        <div className="empty-state">
          <strong>No meetings recorded</strong>
          <span>Create a meeting and add a transcript to generate its minutes.</span>
          <button className="button button-primary" onClick={startCreateMeeting}>Create meeting</button>
        </div>
      )
    }
    return (
      <div className="table-scroll">
        <table>
          <thead><tr><th>Meeting</th><th>Date</th><th>Participants</th><th>Action items</th><th>Minutes</th><th /></tr></thead>
          <tbody>
            {rows.map((meeting) => (
              <tr key={meeting.id}>
                <td><button className="meeting-link" onClick={() => openMeeting(meeting.id)}>{meeting.title}</button></td>
                <td>{formatDate(meeting.meeting_date)}</td>
                <td>{meeting.participants.length || '—'}</td>
                <td>{meeting.task_count || 0}</td>
                <td><span className={`status-pill ${meeting.analysis_source ? 'is-complete' : ''}`}>{meeting.analysis_source ? analysisLabel(meeting.analysis_source) : processingLabel(meeting.processing_status)}</span></td>
                <td><button className="icon-button danger-text" aria-label={`Delete ${meeting.title}`} title="Delete meeting" onClick={() => removeMeeting(meeting.id)}>×</button></td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    )
  }

  function renderDashboard() {
    const recentMeetings = meetings.slice(0, 5)
    return (
      <>
        <section className="welcome-row">
          <div>
            <p className="eyebrow">Workspace overview</p>
            <h2>Turn conversations into clear next steps.</h2>
            <p className="muted">Your meetings, minutes and follow-ups in one place.</p>
          </div>
          <button className="button button-primary" onClick={startCreateMeeting}><span aria-hidden="true">＋</span> Create meeting</button>
        </section>

        <section className="metric-grid" aria-label="Workspace statistics">
          <article className="metric-card"><span>Total meetings</span><strong>{meetings.length}</strong><small>Saved in your workspace</small></article>
          <article className="metric-card"><span>Generated minutes</span><strong>{generatedCount}</strong><small>Meetings analyzed</small></article>
          <article className="metric-card"><span>Action items</span><strong>{tasks.length}</strong><small>Extracted from transcripts</small></article>
          <article className="metric-card"><span>Still pending</span><strong>{pendingCount}</strong><small>Across all meetings</small></article>
        </section>

        <section className="panel">
          <div className="panel-heading">
            <div><h3>Recent meetings</h3><p>Latest transcripts and generated minutes</p></div>
            <button className="text-button" onClick={() => setActiveView('meetings')}>View all meetings <span aria-hidden="true">→</span></button>
          </div>
          {renderMeetingRows(recentMeetings)}
        </section>
      </>
    )
  }

  function renderCreateForm() {
    return (
      <section className="panel form-panel">
        <div className="panel-heading"><div><h3>Meeting details</h3><p>Add the transcript to generate a structured MoM.</p></div></div>
        <form onSubmit={submitMeeting} className="meeting-form">
          <label>Meeting title<input value={title} onChange={(event) => setTitle(event.target.value)} maxLength="200" required placeholder="e.g. Product planning review" /></label>
          <div className="form-grid">
            <label>Meeting date<input type="date" value={meetingDate} onChange={(event) => setMeetingDate(event.target.value)} required /></label>
            <label>Transcript language<select value={language} onChange={(event) => setLanguage(event.target.value)}><option value="en">English</option><option value="hi">Hindi</option><option value="mr">Marathi</option></select></label>
          </div>
          <label>Participants <span className="label-hint">Separate names with commas</span><input value={participants} onChange={(event) => setParticipants(event.target.value)} placeholder="e.g. Maya, Arjun, Priya" /></label>
          <div className="transcript-field"><div className="field-heading"><label htmlFor="meeting-transcript">Meeting transcript</label><button type="button" className="text-button" onClick={loadSampleTranscript}>Load sample</button></div><textarea id="meeting-transcript" value={transcript} onChange={(event) => setTranscript(event.target.value)} required minLength="5" rows="10" placeholder="Paste the meeting transcript here..." /></div>
          <label className="upload-control">Or choose a .txt transcript<input type="file" accept=".txt,text/plain" onChange={async (event) => {
            const file = event.target.files?.[0]
            if (file) setTranscript(await file.text())
          }} /></label>
          <div className="form-footer"><span className="muted">The transcript is stored with this meeting in your local SQLite database.</span><button className="button button-primary" type="submit" disabled={submitting}>{submitting ? <><span className="spinner" /> Generating minutes...</> : 'Generate MoM'}</button></div>
        </form>
      </section>
    )
  }

  function renderLiveMeeting() {
    const activeStages = ['requesting', 'recording', 'review_audio', 'uploading', 'transcribing', 'analyzing']
    const busy = activeStages.includes(liveStage)
    const currentStep = {
      requesting: 0,
      recording: 0,
      review_audio: 1,
      uploading: 2,
      transcribing: 3,
      analyzing: 4,
      complete: 5,
    }[liveStage] ?? -1
    const steps = ['Record Meet tab audio', 'Review audio', 'Upload audio', 'Transcribe with Groq', 'Generate MoM with Groq']

    return (
      <div className="live-layout">
        <section className="panel live-setup">
          <div className="panel-heading"><div><h3>Meeting details</h3><p>Set the meeting information before sharing a tab.</p></div></div>
          <div className="meeting-form">
            <label>Meeting title<input value={liveTitle} onChange={(event) => setLiveTitle(event.target.value)} disabled={busy} maxLength="200" placeholder="e.g. Weekly project review" /></label>
            <label>Participants <span className="label-hint">Separate names with commas</span><input value={liveParticipants} onChange={(event) => setLiveParticipants(event.target.value)} disabled={busy} placeholder="e.g. Maya, Arjun, Priya" /></label>
            <label>Meeting language<select value={liveLanguage} onChange={(event) => setLiveLanguage(event.target.value)} disabled={busy}><option value="en">English</option><option value="hi">Hindi</option><option value="mr">Marathi</option></select></label>
          </div>
          <div className="live-guidance"><strong>Before you start</strong><ol><li>Open Google Meet or a YouTube video in a separate Chrome tab and make sure its player is unmuted with audible volume.</li><li>Return here, start recording, select that browser tab in Chrome, and enable <b>Share tab audio</b>.</li><li>Keep the selected tab playing audio until you stop the recording.</li></ol><p>Only audio supplied by Chrome for the selected tab is recorded. Meet2Act does not record your microphone or bypass browser permissions.</p></div>
        </section>

        <section className="panel recorder-panel">
          <div className="recorder-topline"><span className={`record-state-dot ${liveStage === 'recording' ? 'is-recording' : ''}`} /><span>{liveStage === 'recording' ? 'Recording shared tab' : liveStage === 'complete' ? 'Recording processed' : liveStage === 'failed' ? 'Recording needs attention' : 'Ready when you are'}</span></div>
          <div className={`record-timer ${liveStage === 'recording' ? 'is-recording' : ''}`} aria-live="polite">{formatDuration(recordingSeconds)}</div>
          <div className="record-audio-indicator">
            <span className={sharedTabAudio && audioSignalDetected ? 'audio-bars is-active' : 'audio-bars'}><i /><i /><i /><i /><i /></span>
            <span>
              {sharedTabAudio
                ? audioCaptureState === 'muted'
                  ? 'Chrome audio track is muted or disabled'
                  : audioCaptureState === 'silent'
                    ? 'AnalyserNode receives silence from the shared tab track'
                    : audioCaptureState === 'detected'
                      ? 'AnalyserNode sees audio samples; speech still needs playback verification'
                      : audioCaptureState === 'unavailable'
                        ? 'Audio analyser unavailable; playback validation still required'
                        : 'Meet tab connected; checking actual audio samples…'
                : audioCaptureState === 'missing'
                  ? 'Chrome did not share an audio track'
                  : 'Tab audio not connected yet'}
            </span>
          </div>
          {sharedTabAudio && (
            <p className="audio-level-readout">
              RMS {audioLevels.rmsDbfs === null || !Number.isFinite(audioLevels.rmsDbfs) ? '—' : `${audioLevels.rmsDbfs.toFixed(1)} dBFS`}
              {' · '}
              peak {audioLevels.peakDbfs === null || !Number.isFinite(audioLevels.peakDbfs) ? '—' : `${audioLevels.peakDbfs.toFixed(1)} dBFS`}
            </p>
          )}
          {liveStage === 'recording' ? (
            <button className="button button-danger record-button" onClick={stopLiveRecording}><span className="stop-square" /> Stop recording</button>
          ) : liveStage !== 'review_audio' && (
            <button className="button button-primary record-button" onClick={startLiveRecording} disabled={busy || !liveTitle.trim()}><span className="record-circle" />{liveStage === 'requesting' ? 'Waiting for Chrome...' : 'Start recording'}</button>
          )}
          {liveStage === 'review_audio' && pendingRecording && (
            <div className="recording-review">
              <p><strong>Listen before uploading.</strong> Play the complete recording and confirm you can hear the actual meeting conversation, not just silence or a short phrase. The browser’s signal meter is not proof of speech.</p>
              <small>{formatDuration(pendingRecording.duration)} · {formatBytes(pendingRecording.file.size)} · {pendingRecording.file.type || 'audio format unknown'}</small>
              {pendingRecording.audioValidation && (
                <small>
                  Decoded: {formatDuration(Math.round(pendingRecording.audioValidation.duration))} · {pendingRecording.audioValidation.sampleRate} Hz · {pendingRecording.audioValidation.channelCount} channel(s) · peak {pendingRecording.audioValidation.peakDbfs.toFixed(1)} dBFS
                </small>
              )}
              {pendingRecording.audioValidation && (
                <small>Non-silent decoded audio: {pendingRecording.audioValidation.nonSilentPercent.toFixed(1)}% of duration. This measures signal level, not speech.</small>
              )}
              {pendingRecording.validationError && <p className="audio-validation-error">{pendingRecording.validationError}</p>}
              <audio controls preload="metadata" src={pendingRecording.url} onEnded={() => setAudioReviewPlayed(true)}>Your browser cannot play this recording.</audio>
              <label className="audio-review-confirm">
                <input
                  type="checkbox"
                  checked={audioReviewConfirmed}
                  disabled={!audioReviewPlayed || Boolean(pendingRecording.validationError)}
                  onChange={(event) => setAudioReviewConfirmed(event.target.checked)}
                />
                I listened to the complete recording and can hear the meeting conversation.
              </label>
              <div className="recording-review-actions">
                <button className="button button-secondary" type="button" disabled={submitting} onClick={discardPendingRecording}>Discard and record again</button>
                <button className="button button-primary" type="button" disabled={submitting || !audioReviewConfirmed || Boolean(pendingRecording.validationError)} onClick={uploadPendingRecording}>
                  {submitting ? 'Uploading exact audio…' : pendingRecording.meetingId ? 'Retry upload to this meeting' : 'Upload this exact audio to Groq'}
                </button>
              </div>
            </div>
          )}
          <p className="record-helper">Chrome will ask what to share. Select the Meet or YouTube browser tab (not the whole screen or app window) and enable Share tab audio.</p>
          <div className="processing-steps" aria-label="Recording processing status">
            {steps.map((step, index) => <div key={step} className={`processing-step ${index < currentStep ? 'is-done' : index === currentStep ? 'is-current' : ''}`}><span>{index < currentStep ? '✓' : index + 1}</span>{step}</div>)}
          </div>
          <p className="live-status" role="status">{{
            idle: 'The recording will be sent to Groq Whisper after you stop.',
            requesting: 'Choose a Chrome tab and enable its audio in the share picker.',
            recording: 'Recording in progress. Stop when the meeting has finished.',
            uploading: 'Uploading audio to Meet2Act…',
            review_audio: pendingRecording?.meetingId
              ? 'The confirmed recording is retained. Retry its upload to the same meeting.'
              : 'Listen to the complete recording and confirm it before uploading.',
            transcribing: 'Transcribing audio with Groq Whisper…',
            analyzing: 'Transcript received. Generating the MoM with Groq…',
            complete: 'Groq transcription and MoM are saved to meeting history.',
            failed: 'Check the message above. Retry the saved audio from meeting history or use manual transcript input.',
          }[liveStage] || 'Ready to record.'}</p>
          {liveStage === 'complete' && selectedMeeting && <button className="text-button live-result-link" onClick={() => setActiveView('detail')}>Open transcript and minutes →</button>}
          {liveStage === 'failed' && error.includes('GROQ_API_KEY') && <p className="live-config-note">Add your Groq key as <code>GROQ_API_KEY</code> in <code>backend/.env</code>, then restart the backend. The key stays on the server.</p>}
          <p className="audio-limit-note">Maximum audio upload: 25 MB per recording. Longer meetings may need to be recorded in shorter segments.</p>
        </section>
      </div>
    )
  }

  function renderMeetingDetail() {
    if (!selectedMeeting) return <div className="empty-state">Choose a meeting from history to view its minutes.</div>
    const hasAnalysis = Boolean(selectedMeeting.analysis_source)
    return (
      <>
        <div className="detail-toolbar">
          <button className="text-button" onClick={() => setActiveView('meetings')}>← Meeting history</button>
          <div className="toolbar-actions">
            {hasAnalysis && <button className="button button-secondary" onClick={() => downloadMeeting(selectedMeeting)}>Download MoM (.txt)</button>}
            <button className="button button-danger" onClick={() => removeMeeting(selectedMeeting.id)}>Delete meeting</button>
          </div>
        </div>
        <section className="meeting-meta panel">
          <div><span className="eyebrow">{formatDate(selectedMeeting.meeting_date)} · {languageNames[selectedMeeting.language] || selectedMeeting.language}</span><h2>{selectedMeeting.title}</h2><p>{selectedMeeting.participants.join(' · ') || 'Participants not specified'}</p></div>
          <span className={`source-pill ${selectedMeeting.analysis_source === 'groq' ? 'source-ai' : ''}`}>{analysisLabel(selectedMeeting.analysis_source)}</span>
        </section>

        <section className="processing-status-grid" aria-label="Meeting processing status">
          <article className="processing-status-card"><span>Recording</span><strong>{selectedMeeting.audio_filename ? `Captured · ${formatDuration(selectedMeeting.recording_duration_seconds || 0)}` : 'Manual transcript'}</strong></article>
          <article className="processing-status-card"><span>Transcription</span><strong>{selectedMeeting.processing_status === 'transcription_failed' ? 'Needs review' : selectedMeeting.transcript ? 'Completed' : processingLabel(selectedMeeting.processing_status)}</strong></article>
          <article className="processing-status-card"><span>AI analysis</span><strong>{hasAnalysis ? analysisLabel(selectedMeeting.analysis_source) : selectedMeeting.processing_status === 'analysis_failed' ? 'Failed' : selectedMeeting.transcript ? processingLabel(selectedMeeting.processing_status) : 'Waiting for transcript'}</strong></article>
        </section>

        {selectedMeeting.audio_filename && (
          <section className="panel saved-audio-panel">
            <div className="panel-heading"><div><h3>Saved recording</h3><p>Playback uses the exact audio file stored by the backend.</p></div></div>
            <div className="audio-metadata-grid">
              <span><b>Recorded time</b>{formatDuration(selectedMeeting.recording_duration_seconds || 0)}</span>
              <span><b>Audio duration</b>{!selectedMeeting.audio_available ? 'Unavailable (file missing)' : selectedMeeting.audio_duration_seconds > 0 ? formatDuration(Math.round(selectedMeeting.audio_duration_seconds)) : actualAudioDuration?.meetingId === selectedMeeting.id ? actualAudioDuration.error ? 'Unavailable' : formatDuration(Math.round(actualAudioDuration.seconds)) : 'Reading file metadata…'}</span>
              <span><b>File size</b>{formatBytes(selectedMeeting.audio_size_bytes || 0)}</span>
              <span><b>Audio tracks</b>{selectedMeeting.audio_track_count > 0 ? selectedMeeting.audio_track_count : 'Not recorded'}</span>
              <span><b>Track state at stop</b>{selectedMeeting.audio_track_state && selectedMeeting.audio_track_state !== 'unknown' ? selectedMeeting.audio_track_state : 'Not recorded'}</span>
              <span><b>Groq response text</b>{selectedMeeting.transcription_response_length || selectedMeeting.transcript?.length || 0} characters</span>
            </div>
            {selectedMeeting.audio_available ? (
              <audio
                className="saved-audio-player"
                controls
                preload="metadata"
                src={api.meetingAudioUrl(selectedMeeting.id)}
                onLoadedMetadata={(event) => {
                  const duration = event.currentTarget.duration
                  if (Number.isFinite(duration)) {
                    setActualAudioDuration({ meetingId: selectedMeeting.id, seconds: duration })
                  } else {
                    setActualAudioDuration({ meetingId: selectedMeeting.id, error: true })
                  }
                }}
                onError={() => setActualAudioDuration({ meetingId: selectedMeeting.id, error: true })}
              >
                Your browser cannot play this saved recording.
              </audio>
            ) : (
              <p className="audio-unavailable-note">The saved audio file is missing. This recording was processed before playback retention was enabled, so its original audio cannot be recovered from the transcript or file hash.</p>
            )}
          </section>
        )}

        <section className="panel transcript-panel">
          <div className="panel-heading"><div><h3>Transcript</h3><p>{selectedMeeting.audio_filename ? `${selectedMeeting.audio_content_type || 'Unknown audio type'} · ${selectedMeeting.audio_signal_detected ? 'audio energy threshold crossed (not speech verification)' : 'audio energy not confirmed'} · ${processingLabel(selectedMeeting.processing_status)}` : 'Manually supplied transcript'}</p></div><div className="toolbar-actions">{selectedMeeting.audio_available && (['transcription_failed', 'analysis_failed'].includes(selectedMeeting.processing_status) || !selectedMeeting.audio_signal_detected) && <button className="button button-secondary" disabled={submitting} onClick={() => retrySavedRecording(selectedMeeting.id)}>{submitting ? 'Retrying…' : 'Retry saved audio'}</button>}{selectedMeeting.transcript && <button className="button button-secondary" onClick={() => downloadTranscript(selectedMeeting)}>Download transcript (.txt)</button>}</div></div>
          {selectedMeeting.processing_error && <p className="transcript-error">{selectedMeeting.processing_error}</p>}
          {selectedMeeting.audio_filename && selectedMeeting.recording_duration_seconds < 10 && <p className="short-recording-warning">This recording is unusually short. Verify the transcript contains the full conversation before relying on its minutes.</p>}
          <pre className="transcript-text">{selectedMeeting.transcript || 'Transcript is not available yet.'}</pre>
        </section>

        {!hasAnalysis ? (
          <section className="panel unprocessed-panel"><h3>{selectedMeeting.processing_status === 'analysis_failed' ? 'MoM generation failed' : selectedMeeting.processing_status === 'transcription_failed' ? 'Transcription failed' : 'Transcript saved'}</h3><p className="muted">{selectedMeeting.processing_status === 'analysis_failed' ? 'The transcript is preserved. Retry MoM generation without recording or transcribing again.' : selectedMeeting.processing_status === 'transcription_failed' ? 'Transcription did not complete. The audio has been retained; retry transcription or record the Meet tab again.' : 'This meeting has not been analyzed yet. Generate its minutes when ready.'}</p><button className="button button-primary" disabled={submitting || !selectedMeeting.transcript || selectedMeeting.processing_status === 'transcription_failed'} onClick={() => processMeeting(selectedMeeting.id)}>{submitting ? 'Generating MoM…' : selectedMeeting.processing_status === 'analysis_failed' ? 'Retry MoM generation' : 'Generate MoM'}</button></section>
        ) : (
          <>
            <section className="panel mom-summary"><div className="panel-heading"><div><p className="eyebrow">Minutes of meeting</p><h3>Summary</h3></div><span className="source-note">{selectedMeeting.analysis_source === 'groq' ? 'Generated using Groq AI' : selectedMeeting.analysis_source === 'rule_based' ? 'Local rule-based fallback' : analysisLabel(selectedMeeting.analysis_source)}</span></div><p className="summary-copy">{selectedMeeting.summary}</p></section>
            <div className="mom-grid">
              <section className="panel"><div className="panel-heading"><div><h3>Discussion points</h3><p>Topics covered in the meeting</p></div></div>{selectedMeeting.key_points.length ? <ul className="bullet-list">{selectedMeeting.key_points.map((point, index) => <li key={`${index}-${point}`}>{point}</li>)}</ul> : <p className="muted">No discussion points found.</p>}</section>
              <section className="panel"><div className="panel-heading"><div><h3>Decisions</h3><p>Agreements identified in the transcript</p></div></div>{selectedMeeting.decisions.length ? <ul className="bullet-list decision-list">{selectedMeeting.decisions.map((decision, index) => <li key={`${index}-${decision}`}>{decision}</li>)}</ul> : <p className="muted">No explicit decisions found.</p>}</section>
            </div>
            <section className="panel"><div className="panel-heading"><div><h3>Action items</h3><p>Responsibilities, deadlines and current status</p></div></div>{renderTaskRows(selectedMeeting.tasks, false)}</section>
          </>
        )}
      </>
    )
  }

  return (
    <div className="app-layout">
      <aside className="sidebar">
        <button className="brand" onClick={() => setActiveView('overview')} aria-label="Meet2Act overview">
          <span className="brand-mark">M<span>2</span></span>
          <span className="brand-name">Meet2Act<small>Meeting intelligence</small></span>
        </button>
        <div className="sidebar-label">WORKSPACE</div>
        <nav className="main-nav" aria-label="Main navigation">
          {navigation.map((item) => <button key={item.id} className={`nav-link ${activeView === item.id ? 'active' : ''}`} onClick={() => { setActiveView(item.id); setError(''); setNotice('') }}><span className="nav-marker">{item.marker}</span>{item.label}{item.id === 'tasks' && pendingCount > 0 && <span className="nav-count">{pendingCount}</span>}</button>)}
        </nav>
        <button className="sidebar-create" onClick={startCreateMeeting}><span>＋</span> New meeting</button>
        <div className="sidebar-bottom"><span className={`connection-dot ${apiOnline ? 'online' : ''}`} /><span>{apiOnline ? 'Local workspace connected' : 'Connecting to local API'}</span><small>SQLite · {languageNames.en} / हिंदी / मराठी</small></div>
      </aside>

      <main className="main-area">
        <header className="topbar"><div><span className="breadcrumb">MEET2ACT <span>/</span> {activeView === 'detail' ? 'MEETINGS' : viewTitle.toUpperCase()}</span><h1>{viewTitle}</h1></div><div className="topbar-right"><span className={`api-state ${apiOnline ? 'online' : ''}`}><i />{apiOnline ? 'API connected' : 'API offline'}</span><button className="user-chip" aria-label="Local project workspace">LO</button></div></header>
        <div className="content-area">
          {error && <div className="message message-error" role="alert"><span>{error}</span><button className="icon-button" onClick={() => setError('')} aria-label="Dismiss error">×</button></div>}
          {notice && <div className="message message-success" role="status"><span>{notice}</span><button className="icon-button" onClick={() => setNotice('')} aria-label="Dismiss notification">×</button></div>}
          {loading ? <div className="loading-state"><span className="spinner" /> Loading your workspace...</div> : !apiOnline ? <div className="offline-state"><h2>Cannot reach the Meet2Act API</h2><p>Start the FastAPI backend on port 8000, then refresh this page.</p><button className="button button-secondary" onClick={refreshData}>Retry connection</button></div> : (
            <>
              {activeView === 'overview' && renderDashboard()}
              {activeView === 'live' && renderLiveMeeting()}
              {activeView === 'meetings' && <section className="panel"><div className="panel-heading"><div><h3>Meeting history</h3><p>{meetings.length} saved {meetings.length === 1 ? 'meeting' : 'meetings'}</p></div><button className="button button-primary" onClick={startCreateMeeting}>＋ Create meeting</button></div>{renderMeetingRows(meetings)}</section>}
              {activeView === 'tasks' && <section className="panel"><div className="panel-heading"><div><h3>All action items</h3><p>{pendingCount} pending · {tasks.length - pendingCount} completed</p></div></div>{renderTaskRows(tasks)}</section>}
              {activeView === 'create' && renderCreateForm()}
              {activeView === 'detail' && renderMeetingDetail()}
            </>
          )}
        </div>
      </main>
    </div>
  )
}

export default App
