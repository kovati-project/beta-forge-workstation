import { useEffect, useRef } from 'react';
import { Tag } from './Tag';
import './TrainingModeSelector.css';

// `focusMode`: the mode whose wizard was just left; its button takes the keyboard
// focus, which was on that wizard's Back button.
export function TrainingModeSelector({ onSelect, focusMode = null }) {
  const buttons = useRef({});
  useEffect(() => {
    buttons.current[focusMode]?.focus();
  }, [focusMode]);

  return (
    <div className="training-mode-selector">
      <div className="mode-header">Choose a Training Workflow</div>

      <div className="mode-cards">
        {/* Text LoRA */}
        <button
          ref={(el) => { buttons.current.text = el; }}
          className="mode-card mode-text"
          onClick={() => onSelect('text')}
        >
          <div className="mode-icon">◉</div>
          <div className="mode-title">Text Model</div>
          <div className="mode-subtitle">LLM LoRA via<br />Axolotl</div>
          <div className="mode-gpu-tag">
            <Tag variant="amber">GPU 0+1+2+3</Tag>
          </div>
        </button>

        {/* Image LoRA */}
        <button
          ref={(el) => { buttons.current.image = el; }}
          className="mode-card mode-image"
          onClick={() => onSelect('image')}
        >
          <div className="mode-icon">◈</div>
          <div className="mode-title">Image Model</div>
          <div className="mode-subtitle">Diffusion LoRA via<br />Kohya_ss</div>
          <div className="mode-gpu-tag">
            <Tag variant="purple">GPU 1+2</Tag>
          </div>
        </button>
      </div>
    </div>
  );
}
