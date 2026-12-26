/**
 * Wizard Progress Bar
 */

import './ProgressBar.css';

const STEPS = [
  'Hardware',
  'Loadout',
  'Secrets',
  'Network',
  'Provision',
  'Validate',
  'Complete'
];

export default function ProgressBar({ currentStep, completed }) {
  return (
    <div className="wizard-progress-container">
      <ol className="wizard-progress-bar" aria-label="Setup progress">
        {STEPS.map((step, i) => {
          const done = i < currentStep || completed.includes(i);
          return (
            <li
              key={i}
              className={`wizard-progress-step ${
                i === currentStep ? 'active' : ''
              } ${done ? 'completed' : ''}`}
              aria-current={i === currentStep ? 'step' : undefined}
            >
              {/* The tick says nothing aloud; the hidden text below does. */}
              <div className="step-circle" aria-hidden={done || undefined}>
                {done ? '✓' : i + 1}
              </div>
              <div className="step-label">{step}</div>
              {done && <span className="visually-hidden">completed</span>}
            </li>
          );
        })}
      </ol>
    </div>
  );
}
