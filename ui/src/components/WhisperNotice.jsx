import { useApp } from '../context/AppContext';
import { whisperNotice } from '../utils/whisperNotice';
import './WhisperNotice.css';

// What the last loadout switch did to whisper-stt (it is outside the loadout's
// stacks, but a switch stops it when it needs its VRAM). Renders nothing when
// the switch left whisper alone.
export function WhisperNotice() {
  const { state } = useApp();
  const notice = whisperNotice(state.whisper);
  if (!notice) return null;

  return (
    <div className={`whisper-notice whisper-notice-${notice.tone}`} role="status">
      <div className="whisper-notice-text">{notice.text}</div>
      {notice.detail && <div className="whisper-notice-detail">{notice.detail}</div>}
    </div>
  );
}
