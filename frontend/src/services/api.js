const API_BASE_URL = import.meta.env.VITE_API_BASE_URL || '/api'

async function request(path, options = {}) {
  const isFormData = typeof FormData !== 'undefined' && options.body instanceof FormData
  let response
  try {
    response = await fetch(`${API_BASE_URL}${path}`, {
      ...options,
      headers: {
        ...(options.body && !isFormData ? { 'Content-Type': 'application/json' } : {}),
        ...options.headers,
      },
    })
  } catch {
    throw new Error('Could not reach the Meet2Act API. Check that the backend is running and reachable, then retry.')
  }

  if (response.status === 204) return null

  const responseText = await response.text()
  let data = {}
  try {
    data = responseText ? JSON.parse(responseText) : {}
  } catch {
    data = {}
  }
  if (!response.ok) {
    const message = typeof data.detail === 'string'
      ? data.detail
      : Array.isArray(data.detail)
        ? data.detail.map((item) => item.msg).filter(Boolean).join('; ')
        : responseText.slice(0, 300) || 'The request could not be completed.'
    throw new Error(`HTTP ${response.status}: ${message}`)
  }
  if (!responseText) return null
  try {
    return JSON.parse(responseText)
  } catch {
    throw new Error('The Meet2Act API returned an invalid response. Retry and check the backend logs.')
  }
}

export const api = {
  health: () => request('/health'),
  meetings: () => request('/meetings'),
  meeting: (id) => request(`/meetings/${id}`),
  createMeeting: (meeting) => request('/meetings', {
    method: 'POST',
    body: JSON.stringify(meeting),
  }),
  processMeeting: (id) => request(`/meetings/${id}/process`, { method: 'POST' }),
  meetingMom: (id) => request(`/meetings/${id}/mom`),
  meetingTranscript: (id) => request(`/meetings/${id}/transcript`),
  uploadAudio: (id, file, durationSeconds, audioDurationSeconds, audioSignalDetected, audioTrackCount, audioTrackState) => {
    if (!(file instanceof Blob) || !file.size) {
      throw new Error('The selected recording is empty or unavailable. Record again before uploading.')
    }
    const formData = new FormData()
    formData.append('file', file, file instanceof File ? file.name : 'recording.webm')
    formData.append('recording_duration_seconds', String(durationSeconds))
    formData.append('audio_duration_seconds', String(audioDurationSeconds))
    formData.append('audio_signal_detected', String(audioSignalDetected))
    formData.append('audio_track_count', String(audioTrackCount))
    formData.append('audio_track_state', audioTrackState)
    return request(`/meetings/${id}/audio`, { method: 'POST', body: formData })
  },
  meetingAudioUrl: (id) => `${API_BASE_URL}/meetings/${id}/audio`,
  retryTranscription: (id) => request(`/meetings/${id}/transcribe`, { method: 'POST' }),
  deleteMeeting: (id) => request(`/meetings/${id}`, { method: 'DELETE' }),
  tasks: () => request('/tasks'),
  updateTask: (id, status) => request(`/tasks/${id}`, {
    method: 'PATCH',
    body: JSON.stringify({ status }),
  }),
  deleteTask: (id) => request(`/tasks/${id}`, { method: 'DELETE' }),
}
