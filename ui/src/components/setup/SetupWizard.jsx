/**
 * First-Boot Wizard Container
 */

import { useState, useCallback } from 'react';
import { useNavigate } from 'react-router-dom';
import { withoutSecrets, markGateDone } from '../../utils/setupAPI';
import { useStepFocus } from '../../hooks/useStepFocus';
import ProgressBar from './ProgressBar';
import Step1Hardware from './Step1Hardware';
import Step2Profile from './Step2Profile';
import Step3Secrets from './Step3Secrets';
import Step4Network from './Step4Network';
import Step5Provision from './Step5Provision';
import Step6Validate from './Step6Validate';
import Step7Handoff from './Step7Handoff';
import './SetupWizard.css';

const STEPS = [
  { name: 'Hardware', component: Step1Hardware },
  { name: 'Loadout', component: Step2Profile },
  { name: 'Secrets', component: Step3Secrets },
  { name: 'Network', component: Step4Network },
  { name: 'Provision', component: Step5Provision },
  { name: 'Validate', component: Step6Validate },
  { name: 'Complete', component: Step7Handoff },
];

function readJSON(key, fallback) {
  try {
    const saved = JSON.parse(sessionStorage.getItem(key));
    return saved ?? fallback;
  } catch {
    return fallback;
  }
}

// `opening`: the user brought the wizard up (Retry on the status error), so the
// heading of the step it opens on takes the focus.
export default function SetupWizard({ opening = false }) {
  const navigate = useNavigate();
  // Restore state from sessionStorage in the initial state, not in an effect: the effect
  // rendered step 1 first, which probed the hardware (and stored the result) even when the
  // wizard resumed on a later step.
  const [currentStep, setCurrentStep] = useState(() => {
    const step = parseInt(sessionStorage.getItem('setup_step'), 10);
    return Number.isInteger(step) && step >= 0 && step < STEPS.length ? step : 0;
  });
  const [completed, setCompleted] = useState(() => {
    const saved = readJSON('setup_completed', []);
    return Array.isArray(saved) ? saved.filter((i) => Number.isInteger(i)) : [];
  });
  const [stepData, setStepData] = useState(() => {
    const saved = readJSON('setup_data', {});
    if (!saved || typeof saved !== 'object') return {};
    // A tab from an older version may hold the generated secrets: drop them.
    const clean = withoutSecrets(saved);
    if (Object.keys(clean).length !== Object.keys(saved).length) {
      sessionStorage.setItem('setup_data', JSON.stringify(clean));
    }
    return clean;
  });

  // Next and Back take the pressed button off the page: the new step's heading
  // takes the keyboard focus. Not on the step the page loads on.
  const stepRef = useStepFocus(currentStep, { opening });

  const goTo = (step) => {
    setCurrentStep(step);
    sessionStorage.setItem('setup_step', step.toString());
  };

  const handleStepComplete = () => {
    const newCompleted = completed.includes(currentStep) ? completed : [...completed, currentStep];
    setCompleted(newCompleted);
    sessionStorage.setItem('setup_completed', JSON.stringify(newCompleted));
    if (currentStep < STEPS.length - 1) goTo(currentStep + 1);
  };

  // Stable identity: the steps list it in their effect dependencies, so a new
  // function on every render made Step 1 probe the hardware again after each
  // result it stored (an endless stream of POST /api/setup/probe).
  const handleStepData = useCallback((data) => {
    setStepData((prev) => {
      // Never stored or handed to the other steps: the secrets stay in Step 3.
      const next = withoutSecrets({ ...prev, ...data });
      sessionStorage.setItem('setup_data', JSON.stringify(next));
      return next;
    });
  }, []);

  const CurrentStepComponent = STEPS[currentStep].component;
  // No Back from the first step, nor from Complete (setup is already marked done there).
  const canGoBack = currentStep > 0 && currentStep < STEPS.length - 1;
  const canExit = currentStep < STEPS.length - 1;

  // Leave without marking setup complete. The steps done so far stay in this tab, so
  // opening /setup again resumes; the first-run gate stops redirecting for the session.
  const exit = () => {
    markGateDone();
    navigate('/dashboard');
  };

  return (
    <div className="setup-wizard-container">
      <ProgressBar currentStep={currentStep} completed={completed} />

      <div className="setup-wizard-main" ref={stepRef}>
        <CurrentStepComponent
          key={currentStep}
          onComplete={handleStepComplete}
          onData={handleStepData}
          {...stepData}
        />
        {(canGoBack || canExit) && (
          <div className="step-actions step-back">
            {canGoBack && (
              <button className="btn-secondary" onClick={() => goTo(currentStep - 1)}>
                ← Back: {STEPS[currentStep - 1].name}
              </button>
            )}
            {canExit && (
              <button className="btn-secondary" onClick={exit}>
                Skip for now: exit to dashboard
              </button>
            )}
          </div>
        )}
      </div>
    </div>
  );
}
