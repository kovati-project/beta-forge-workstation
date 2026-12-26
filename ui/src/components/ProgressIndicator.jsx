import './ProgressIndicator.css';

export function ProgressIndicator({ currentStep, totalSteps, stepNames }) {
  return (
    <ol className="progress-indicator" aria-label="Training steps">
      {stepNames.map((name, idx) => {
        const stepNum = idx + 1;
        let status = 'future';
        if (stepNum < currentStep) status = 'completed';
        if (stepNum === currentStep) status = 'current';

        return (
          <li
            key={stepNum}
            className={`progress-step progress-${status}`}
            aria-current={status === 'current' ? 'step' : undefined}
          >
            <span className="step-number">{stepNum}</span>
            <span className="step-name">{name}</span>
            {status === 'completed' && <span className="visually-hidden">completed</span>}
            {stepNum < totalSteps && <div className="step-connector" />}
          </li>
        );
      })}
    </ol>
  );
}
