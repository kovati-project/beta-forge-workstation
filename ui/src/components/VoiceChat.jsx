/**
 * Voice Chat Panel - Speech-to-Text & Text-to-Speech
 */

import { useState, useEffect, useId, useRef } from 'react';
import { usePoll } from '../hooks/usePoll';
import { voiceAPI } from '../utils/voiceAPI';
import { micErrorText, sttState, voiceFailure, voiceProblems } from '../utils/voiceStatus';
import { BusyButton } from './BusyButton';
import { LiveStatus } from './LiveStatus';
import './VoiceChat.css';

// The status is read again while the page is open: a loadout switch starts or
// stops Whisper, and a service can come up or go down.
export const VOICE_STATUS_POLL_MS = 10000;

export function VoiceChat() {
  const transcriptId = useId();
  const [status, setStatus] = useState(null);
  const [isRecording, setIsRecording] = useState(false);
  const [transcript, setTranscript] = useState('');
  const [voices, setVoices] = useState([]);
  const [pickedVoice, setPickedVoice] = useState(null);
  const [history, setHistory] = useState([]);
  const [isLoading, setIsLoading] = useState(false);
  const [error, setError] = useState(null);     // of the last action
  // Services that are not ready, or why the status or the voices could not be read.
  const [statusProblem, setStatusProblem] = useState(null);
  const [voicesProblem, setVoicesProblem] = useState(null);
  const [playingId, setPlayingId] = useState(null);
  // The history entry the transcript box edits: its Speak says what the box holds.
  const [transcriptOf, setTranscriptOf] = useState(null);

  // The recording in progress ({ recorder, result, cancel } from voiceAPI) and
  // the Speak in progress ({ cancel, playback }), kept in refs so leaving the
  // page can release the microphone and stop playback.
  const recordingRef = useRef(null);
  const speakingRef = useRef(null);
  const mountedRef = useRef(true);
  const hadStatus = useRef(false);
  const voicesListed = useRef(false);

  // The user's pick while the list has it, else the first listed: the API puts the
  // configured voice (PIPER_VOICE) first. With no list none is sent, and the API
  // uses the configured one.
  const voice = voices.includes(pickedVoice) ? pickedVoice : voices[0];

  // Ends the Speak in progress: its audio stops and is released, its speakText()
  // returns at once (a paused audio never ends by itself), and a synthesis still
  // under way is dropped when it answers.
  const stopSpeaking = () => {
    const speaking = speakingRef.current;
    speakingRef.current = null;
    speaking?.playback?.stop();
    speaking?.cancel();
  };

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      recordingRef.current?.cancel();
      recordingRef.current = null;
      stopSpeaking();
    };
  }, []);

  // The voice services' status, now and then every VOICE_STATUS_POLL_MS (the
  // shared poll loop stops when the page is left). Piper lists the voices once, and
  // again after it was not ready: it may have come back with others.
  const readStatus = usePoll(async ({ active, signal }) => {
    let voiceStatus;
    try {
      voiceStatus = await voiceAPI.getStatus({ signal });
    } catch (err) {
      if (!active()) return;
      // The last status read stays on screen, said to be old.
      setStatusProblem(hadStatus.current
        ? `The voice status could not be read again: ${err.message}`
        : `Voice init failed: ${err.message}`);
      return;
    }
    if (!active()) return;
    hadStatus.current = true;
    setStatus(voiceStatus);
    setStatusProblem(voiceProblems(voiceStatus) || null);
    if (voiceStatus.piper !== 'ready') voicesListed.current = false;
    if (voiceStatus.piper !== 'ready' || voicesListed.current) return;

    try {
      const availableVoices = await voiceAPI.getVoices({ signal });
      if (!active()) return;
      voicesListed.current = true;
      setVoicesProblem(null);
      if (availableVoices && typeof availableVoices === 'object') {
        setVoices(Object.keys(availableVoices).slice(0, 5));
      }
    } catch (err) {
      if (active()) setVoicesProblem(`The voices could not be listed: ${err.message}`);
    }
  }, VOICE_STATUS_POLL_MS);

  const startRecording = async () => {
    try {
      setError(null);
      const recording = await voiceAPI.startRecording();
      if (!mountedRef.current) {
        recording.cancel();
        return;
      }
      recordingRef.current = recording;
      setIsRecording(true);
    } catch (err) {
      if (mountedRef.current) setError(micErrorText(err));
    }
  };

  const stopRecording = async () => {
    const recording = recordingRef.current;
    if (!recording) return;
    recordingRef.current = null;

    setIsRecording(false);
    setIsLoading(true);

    try {
      // Stop the recorder that captured the speech and wait for its last chunk;
      // the blob holds what was said.
      let audioBlob;
      try {
        recording.recorder.stop();
        audioBlob = await recording.result;
      } catch (err) {
        if (mountedRef.current) setError(micErrorText(err)); // "Recording failed: ..."
        return;
      }
      if (!audioBlob.size) {
        if (mountedRef.current) setError('Recording failed: no audio was captured from the microphone');
        return;
      }

      let result;
      try {
        result = await voiceAPI.transcribeAudio(audioBlob);
      } catch (err) {
        if (!mountedRef.current) return;
        setError(voiceFailure('Transcription failed', err));
        // A GPU or model fault marks Whisper as not ready: read the status now,
        // so that this page says so as Tools does, not one poll later.
        readStatus();
        return;
      }
      if (!mountedRef.current) return;
      const text = result.text || '';
      const id = Date.now();
      setTranscript(text);
      setTranscriptOf(id);
      setHistory(prev => [...prev, {
        id,
        type: 'user',
        text,
        timestamp: new Date().toLocaleTimeString(),
      }]);
    } finally {
      if (mountedRef.current) setIsLoading(false);
    }
  };

  // One Speak at a time: a Speak on another entry stops the one in progress
  // (loading or playing) and starts its own, so every other Speak button is
  // ready and does what it says. Resolves when this Speak has ended or was stopped.
  const speakText = (text, id) => {
    stopSpeaking();
    let cancel;
    const cancelled = new Promise((resolve) => { cancel = resolve; });
    const speaking = { cancel, playback: null };
    speakingRef.current = speaking;
    const current = () => mountedRef.current && speakingRef.current === speaking;
    setError(null);
    setPlayingId(id);

    const run = async () => {
      try {
        const audioBlob = await voiceAPI.synthesizeSpeech(text, voice);
        if (!current()) return; // stopped meanwhile: this answer is not played
        speaking.playback = voiceAPI.playAudio(audioBlob);
        await speaking.playback.done;
      } catch (err) {
        if (current()) setError(voiceFailure('Text-to-speech failed', err));
      } finally {
        if (current()) {
          speakingRef.current = null;
          setPlayingId(null);
        }
      }
    };
    return Promise.race([run(), cancelled]);
  };

  // The text Speak says for an entry: the transcript box's, as edited, for the
  // entry it shows. The entry keeps what Whisper heard.
  const spokenText = (item) => (item.edited ?? item.text);

  const editTranscript = (text) => {
    setTranscript(text);
    setHistory(prev => prev.map(item => (item.id === transcriptOf ? { ...item, edited: text } : item)));
  };

  const clearHistory = () => {
    setHistory([]);
    setTranscript('');
    setTranscriptOf(null);
  };

  // Speech-to-text runs only in loadouts that include whisper (#250); not an error.
  const stt = sttState(status);
  // Without an answer neither service is known to be offline.
  const problem = [statusProblem, voicesProblem].filter(Boolean).join('. ') || null;
  const unread = status ? null : problem ? 'Unknown' : 'Checking…';

  return (
    <div className="voice-chat-container">
      <div className="voice-header">
        <h2>Voice Chat</h2>
        <div className="voice-status">
          <span
            className={`status-badge ${unread ? '' : stt.state === 'ready' ? 'ready' : stt.state === 'unavailable' ? 'unavailable' : 'error'}`}
            title={stt.reason || undefined}
          >
            STT: {unread || stt.label}
          </span>
          <span className={`status-badge ${unread ? '' : status.piper === 'ready' ? 'ready' : 'error'}`}>
            TTS: {unread || (status.piper === 'ready' ? 'Ready' : 'Offline')}
          </span>
        </div>
      </div>

      <LiveStatus className="voice-error">{problem}</LiveStatus>
      {error && <div className="voice-error" role="alert">{error}</div>}
      {stt.state === 'unavailable' && (
        <div className="voice-unavailable" role="status">
          Speech-to-text is unavailable for the active loadout. {stt.reason}
        </div>
      )}

      <div className="voice-controls">
        <BusyButton
          className={`btn-record ${isRecording ? 'recording' : ''}`}
          onClick={isRecording ? stopRecording : startRecording}
          busy={isLoading}
          // A recording can always be stopped, also when Whisper went away meanwhile.
          disabled={!isRecording && status?.whisper !== 'ready'}
        >
          {isRecording ? (
            <>
              <span className="recording-dot"></span>
              Recording...
            </>
          ) : (
            <>
              🎤 Start
            </>
          )}
        </BusyButton>

        <select
          aria-label="Voice"
          value={voice ?? ''}
          onChange={(e) => setPickedVoice(e.target.value)}
          className="voice-select"
          disabled={status?.piper !== 'ready'}
        >
          {voices.length > 0 ? (
            voices.map(v => <option key={v} value={v}>{v.replace('en_US-', '')}</option>)
          ) : (
            <option value="">Default</option>
          )}
        </select>

        <button
          className="btn-clear"
          onClick={clearHistory}
          disabled={history.length === 0}
        >
          Clear
        </button>
      </div>

      {transcriptOf !== null && (
        <div className="voice-transcript">
          <label htmlFor={transcriptId}>Transcribed Text</label>
          <textarea
            id={transcriptId}
            value={transcript}
            onChange={(e) => editTranscript(e.target.value)}
            placeholder="Your speech will appear here..."
            rows="3"
          />
        </div>
      )}

      <div className="voice-history">
        <h3>History</h3>
        {history.length === 0 ? (
          <p className="empty">Start recording to begin voice chat...</p>
        ) : (
          history.map(item => (
            <div key={item.id} className={`history-item ${item.type}`}>
              <span className="timestamp">{item.timestamp}</span>
              <p>{spokenText(item).trim() ? spokenText(item) : item.text}</p>
              {item.type === 'user' && (
                <BusyButton
                  className="btn-speak"
                  onClick={() => speakText(spokenText(item), item.id)}
                  busy={playingId === item.id}
                  disabled={status?.piper !== 'ready' || !spokenText(item).trim()}
                >
                  {playingId === item.id ? '🔊 Playing...' : '🔊 Speak'}
                </BusyButton>
              )}
            </div>
          ))
        )}
      </div>

      {isLoading && (
        <div className="voice-loading">
          <div className="spinner"></div>
          <p>Processing audio...</p>
        </div>
      )}
    </div>
  );
}
