/**
 * Voice Chat Panel - Speech-to-Text & Text-to-Speech
 */

import { useState, useEffect, useId, useRef } from 'react';
import { voiceAPI } from '../utils/voiceAPI';
import { sttState, voiceProblems } from '../utils/voiceStatus';
import { LiveStatus } from './LiveStatus';
import './VoiceChat.css';

export function VoiceChat() {
  const transcriptId = useId();
  const [status, setStatus] = useState(null);
  const [isRecording, setIsRecording] = useState(false);
  const [transcript, setTranscript] = useState('');
  const [voices, setVoices] = useState([]);
  const [selectedVoice, setSelectedVoice] = useState('en_US-lessac-high');
  const [history, setHistory] = useState([]);
  const [isLoading, setIsLoading] = useState(false);
  const [error, setError] = useState(null);     // of the last action
  const [problem, setProblem] = useState(null); // a service that is not ready, found on opening
  const [playingId, setPlayingId] = useState(null);

  // The recording in progress ({ recorder, result, cancel } from voiceAPI) and
  // the audio playing, kept in refs so leaving the page can release the
  // microphone and stop playback.
  const recordingRef = useRef(null);
  const audioRef = useRef(null);
  const mountedRef = useRef(true);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      recordingRef.current?.cancel();
      recordingRef.current = null;
      audioRef.current?.pause();
      audioRef.current = null;
    };
  }, []);

  // Initialize voice services
  useEffect(() => {
    const init = async () => {
      try {
        const voiceStatus = await voiceAPI.getStatus();
        if (!mountedRef.current) return;
        setStatus(voiceStatus);
        const problems = voiceProblems(voiceStatus);
        if (problems) setProblem(problems);
        if (voiceStatus.piper !== 'ready') return; // it lists the voices

        const availableVoices = await voiceAPI.getVoices();
        if (!mountedRef.current) return;
        if (availableVoices && typeof availableVoices === 'object') {
          const voiceList = Object.keys(availableVoices).slice(0, 5);
          setVoices(voiceList);
        }
      } catch (err) {
        if (mountedRef.current) setProblem(`Voice init failed: ${err.message}`);
      }
    };

    init();
  }, []);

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
      setError(`Mic access denied: ${err.message}`);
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
      recording.recorder.stop();
      const audioBlob = await recording.result;
      if (!audioBlob.size) throw new Error('no audio was captured from the microphone');

      const result = await voiceAPI.transcribeAudio(audioBlob);
      if (!mountedRef.current) return;
      const text = result.text || '';
      setTranscript(text);
      setHistory(prev => [...prev, {
        id: Date.now(),
        type: 'user',
        text,
        timestamp: new Date().toLocaleTimeString(),
      }]);
    } catch (err) {
      if (mountedRef.current) setError(`Transcription failed: ${err.message}`);
    } finally {
      if (mountedRef.current) setIsLoading(false);
    }
  };

  const speakText = async (text, id) => {
    setError(null);
    setPlayingId(id);
    try {
      const audioBlob = await voiceAPI.synthesizeSpeech(text, selectedVoice);
      if (!mountedRef.current) return;
      audioRef.current?.pause();
      const { audio, done } = voiceAPI.playAudio(audioBlob);
      audioRef.current = audio;
      await done;
    } catch (err) {
      if (mountedRef.current) setError(`TTS failed: ${err.message}`);
    } finally {
      if (mountedRef.current) setPlayingId((current) => (current === id ? null : current));
    }
  };

  const clearHistory = () => {
    setHistory([]);
    setTranscript('');
  };

  // Speech-to-text runs only in loadouts that include whisper (#250); not an error.
  const stt = sttState(status);
  // Without an answer neither service is known to be offline.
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
        <button
          className={`btn-record ${isRecording ? 'recording' : ''}`}
          onClick={isRecording ? stopRecording : startRecording}
          disabled={status?.whisper !== 'ready' || isLoading}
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
        </button>

        <select
          aria-label="Voice"
          value={selectedVoice}
          onChange={(e) => setSelectedVoice(e.target.value)}
          className="voice-select"
          disabled={status?.piper !== 'ready'}
        >
          {voices.length > 0 ? (
            voices.map(v => <option key={v} value={v}>{v.replace('en_US-', '')}</option>)
          ) : (
            <option value="en_US-lessac-high">Default</option>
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

      {transcript && (
        <div className="voice-transcript">
          <label htmlFor={transcriptId}>Transcribed Text</label>
          <textarea
            id={transcriptId}
            value={transcript}
            onChange={(e) => setTranscript(e.target.value)}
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
              <p>{item.text}</p>
              {item.type === 'user' && (
                <button
                  className="btn-speak"
                  onClick={() => speakText(item.text, item.id)}
                  disabled={status?.piper !== 'ready' || playingId === item.id}
                >
                  {playingId === item.id ? '🔊 Playing...' : '🔊 Speak'}
                </button>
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
