import { useState } from 'react';
import { ProgressIndicator } from './ProgressIndicator';
import { TextLoRA1Dataset } from './TextLoRA1Dataset';
import { TextLoRA2BaseModel } from './TextLoRA2BaseModel';
import { TextLoRA3Config } from './TextLoRA3Config';
import { TextLoRA4GPU } from './TextLoRA4GPU';
import { TextLoRA5Launch } from './TextLoRA5Launch';
import { TEXT_LORA_INITIAL } from '../utils/trainingConfig';
import { useStepFocus } from '../hooks/useStepFocus';
import './TextLoRAWorkflow.css';

const STEPS = ['Dataset', 'Base Model', 'LoRA Config', 'GPU Assign', 'Launch'];

export function TextLoRAWorkflow({ onSuccess, onBack }) {
  const [step, setStep] = useState(1);
  // The wizard is only ever opened by choosing its mode, whose button is gone now.
  const stepsRef = useStepFocus(step, { opening: true });
  // Everything chosen lives here and each step edits it directly, so leaving a
  // step either way loses nothing.
  const [values, setValues] = useState(TEXT_LORA_INITIAL);

  const stepProps = {
    values,
    onChange: (patch) => setValues((prev) => ({ ...prev, ...patch })),
    onNext: () => setStep((prev) => Math.min(STEPS.length, prev + 1)),
    onBack: () => setStep((prev) => Math.max(1, prev - 1)),
  };

  return (
    <div className="text-lora-workflow">
      <ProgressIndicator currentStep={step} totalSteps={STEPS.length} stepNames={STEPS} />

      <div className="workflow-content" ref={stepsRef}>
        {step === 1 && <TextLoRA1Dataset {...stepProps} />}
        {step === 2 && <TextLoRA2BaseModel {...stepProps} />}
        {step === 3 && <TextLoRA3Config {...stepProps} />}
        {step === 4 && <TextLoRA4GPU {...stepProps} />}
        {step === 5 && (
          <TextLoRA5Launch values={values} onBack={stepProps.onBack} onLaunchSuccess={onSuccess} />
        )}
      </div>

      {step === 1 && (
        <button className="workflow-back-btn" onClick={onBack}>
          ← Back to mode selection
        </button>
      )}
    </div>
  );
}
