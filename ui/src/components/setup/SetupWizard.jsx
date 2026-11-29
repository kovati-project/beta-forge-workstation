/**
 * First-Boot Wizard Container
 */

import { useState, useCallback } from 'react';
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
  { name: 'Profile', component: Step2Profile },
  { name: 'Secrets', component: Step3Secrets },
  { name: 'Network', component: Step4Network },
  { name: 'Provision', component: Step5Provision },
  { name: 'Validate', component: Step6Validate },
  { name: 'Complete', component: Step7Handoff },
];

export default function SetupWizard() {
  // Restore state from sessionStorage in the initial state, not in an effect: the effect
  // rendered step 1 first, which probed the hardware (and stored the result) even when the
  // wizard resumed on a later step.
  const [currentStep, setCurrentStep] = useState(() => {
    const step = parseInt(sessionStorage.getItem('setup_step'), 10);
    return Number.isInteger(step) && step >= 0 && step < STEPS.length ? step : 0;
  });
  const [completed, setCompleted] = useState([]);
  const [stepData, setStepData] = useState(() => {
    try {
      const saved = JSON.parse(sessionStorage.getItem('setup_data'));
      return saved && typeof saved === 'object' ? saved : {};
    } catch {
      return {};
    }
  });

  const handleStepComplete = () => {
    // Mark step as completed
    const newCompleted = [...completed, currentStep];
    setCompleted(newCompleted);

    // Move to next step
    if (currentStep < STEPS.length - 1) {
      const nextStep = currentStep + 1;
      setCurrentStep(nextStep);
      sessionStorage.setItem('setup_step', nextStep.toString());
    }
  };

  // Stable identity: the steps list it in their effect dependencies, so a new
  // function on every render made Step 1 probe the hardware again after each
  // result it stored (an endless stream of POST /api/setup/probe).
  const handleStepData = useCallback((data) => {
    setStepData((prev) => {
      const next = { ...prev, ...data };
      sessionStorage.setItem('setup_data', JSON.stringify(next));
      return next;
    });
  }, []);

  const CurrentStepComponent = STEPS[currentStep].component;

  return (
    <div className="setup-wizard-container">
      <ProgressBar currentStep={currentStep} completed={completed} />

      <div className="setup-wizard-main">
        <CurrentStepComponent
          onComplete={handleStepComplete}
          onData={handleStepData}
          {...stepData}
        />
      </div>
    </div>
  );
}
