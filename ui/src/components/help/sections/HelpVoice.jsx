import { Panel } from '../../Panel';

export function HelpVoice() {
  return (
    <div className="help-section">
      <div className="help-section-header">
        <h2 className="help-section-title">Voice</h2>
        <p className="help-section-subtitle">
          The Voice page provides in-browser speech-to-text (STT) via Whisper and text-to-speech (TTS) via Piper. Use it to transcribe audio or synthesize spoken output from any text.
        </p>
      </div>

      <Panel title="Prerequisites">
        <div className="help-body">
          <p>Both services must be running before the Voice page is functional:</p>
          <ul>
            <li><strong>Whisper STT</strong> (port 9099) — for speech-to-text transcription</li>
            <li><strong>Piper TTS</strong> (port 5000, this machine only) — for text-to-speech synthesis</li>
          </ul>
          <p>The badges at the top of the Voice page show <strong>STT</strong> (Whisper) and <strong>TTS</strong> (Piper) as Ready, Offline or Not in this loadout. If TTS is offline, go to <span className="help-code">/#/tools</span> → Voice I/O group and start Piper. Whisper cannot be started by hand: it comes with the loadout.</p>
          <div className="help-tip">
            <strong>Tip:</strong> Whisper uses GPU memory, so it is part of the loadouts: it runs on GPU 2 and starts and stops with a loadout switch. It is included in <span className="help-code">inference-4gpu</span>, <span className="help-code">inference-4gpu-large</span>, the Huihui bf16 loadouts and <span className="help-code">inference-huihui-fp8-dual</span>. In any other loadout (for example <span className="help-code">inference-pair-b</span>) the Voice page shows speech-to-text as "Not in this loadout"; switch to one of those to use it. Text-to-speech (Piper) runs on the CPU and is always available.
          </div>
        </div>
      </Panel>

      <Panel title="Recording Audio (Speech-to-Text)">
        <ol className="help-steps">
          <li className="help-step">
            <span className="help-step-number">1</span>
            <div className="help-step-body">
              <strong className="help-step-title">Allow microphone access</strong>
              The first time you use Voice, your browser will prompt for microphone permission. Click Allow. If you accidentally deny it, go to browser site settings and reset the permission.
            </div>
          </li>
          <li className="help-step">
            <span className="help-step-number">2</span>
            <div className="help-step-body">
              <strong className="help-step-title">Click Start</strong>
              Click <strong>🎤 Start</strong>. The button shows <strong>Recording...</strong> with a red dot while recording. Speak clearly into your microphone.
            </div>
          </li>
          <li className="help-step">
            <span className="help-step-number">3</span>
            <div className="help-step-body">
              <strong className="help-step-title">Click it again to stop</strong>
              The audio is sent to Whisper for transcription. The text appears in the <strong>Transcribed Text</strong> box, where you can edit it, and in the History below.
            </div>
          </li>
        </ol>
      </Panel>

      <Panel title="Text-to-Speech">
        <div className="help-body">
          <p>Each transcribed entry in the History has a <strong>🔊 Speak</strong> button. Clicking it sends the text to Piper TTS and plays the audio through your browser.</p>
          <p>Use the <strong>Voice</strong> dropdown next to the record button to change the TTS voice before playback; until you pick one, or when the one you picked is no longer listed, Speak uses the first in the list, which is the configured voice (<span className="help-code">PIPER_VOICE</span>) when Piper lists it. Available voices depend on which Piper voice models are installed; the list leaves out the <span className="help-code">en_US-</span> prefix (e.g., <span className="help-code">lessac-high</span> for <span className="help-code">en_US-lessac-high</span>), and shows <strong>Default</strong>, meaning the configured voice, while there is no list to choose from.</p>
        </div>
      </Panel>

      <Panel title="History">
        <div className="help-body">
          <p>A chronological list of all transcribed interactions in the current session. Each entry shows:</p>
          <ul>
            <li>Timestamp of the recording</li>
            <li>Transcribed text</li>
            <li>Speak button (re-synthesizes the text)</li>
          </ul>
          <p>Click <strong>Clear</strong> to wipe the history and the transcribed text. History is not persisted across page reloads.</p>
        </div>
      </Panel>
    </div>
  );
}
