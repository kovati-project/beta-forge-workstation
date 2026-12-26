import { Btn } from './Btn';
import { FieldProblem } from './FieldProblem';
import { TEXT_LORA_LIMITS, TRAINING_PROFILES, fieldProblems } from '../utils/trainingConfig';
import './TextLoRA3Config.css';

const SLIDERS = [
  { key: 'lora_r', label: 'LoRA Rank', min: 8, max: 128, step: 8 },
  { key: 'lora_alpha', label: 'LoRA Alpha', min: 16, max: 256, step: 16 },
];

const FIELDS = [
  { key: 'learning_rate', label: 'Learning Rate' },
  { key: 'num_epochs', label: 'Epochs' },
  { key: 'micro_batch_size', label: 'Micro Batch Size' },
  { key: 'gradient_accumulation_steps', label: 'Gradient Accumulation' },
];

const GPU_COUNT = TRAINING_PROFILES.text.gpus.length;

export function TextLoRA3Config({ values, onChange, onNext, onBack }) {
  const problems = fieldProblems(values, TEXT_LORA_LIMITS);
  const usable = Object.keys(problems).length === 0;
  const batch = ['micro_batch_size', 'gradient_accumulation_steps']
    .map((key) => (problems[key] ? '—' : Number(values[key])));
  const effectiveBatchSize = batch.includes('—') ? '—' : batch[0] * batch[1] * GPU_COUNT;

  return (
    <div className="text-lora-config">
      <h2 className="config-header" tabIndex={-1}>LoRA CONFIG</h2>

      <div className="config-grid">
        {SLIDERS.map(({ key, label, min, max, step }) => (
          <div className="config-field" key={key}>
            <label className="field-label" htmlFor={`text-lora-${key}`}>{label}</label>
            <div className="slider-group">
              <span className="slider-min">{min}</span>
              <input
                id={`text-lora-${key}`}
                type="range"
                min={min}
                max={max}
                step={step}
                value={values[key]}
                onChange={(e) => onChange({ [key]: Number(e.target.value) })}
                className="slider"
              />
              <span className="slider-max">{max}</span>
            </div>
            <div className="field-value">{values[key]}</div>
          </div>
        ))}

        {FIELDS.map(({ key, label }) => {
          const range = TEXT_LORA_LIMITS[key]; // none for the learning rate, a text field
          const id = `text-lora-${key}`;
          return (
            <div className="config-field" key={key}>
              <label className="field-label" htmlFor={id}>{label}</label>
              <input
                id={id}
                type={range ? 'number' : 'text'}
                min={range?.[0]}
                max={range?.[1]}
                value={values[key]}
                onChange={(e) => onChange({ [key]: e.target.value })}
                placeholder={range ? undefined : 'e.g. 2e-5'}
                className={range ? 'number-input' : 'text-input'}
                aria-invalid={problems[key] ? true : undefined}
                aria-describedby={problems[key] ? `${id}-problem` : undefined}
              />
              <FieldProblem id={`${id}-problem`} problem={problems[key]} />
            </div>
          );
        })}
      </div>

      <div className="effective-batch">
        <span className="batch-label">Effective batch size:</span>
        <span className="batch-value">
          {batch[0]} × {batch[1]} × {GPU_COUNT} = {effectiveBatchSize}
        </span>
      </div>

      <div className="button-row">
        <Btn variant="gray" size="sm" onClick={onBack}>
          ← Back
        </Btn>
        <Btn
          variant="cyan"
          size="sm"
          onClick={onNext}
          disabled={!usable}
        >
          Next →
        </Btn>
      </div>
    </div>
  );
}
