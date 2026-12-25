import { useState } from 'react';
import { TrainingModeSelector } from '../components/TrainingModeSelector';
import { TextLoRAWorkflow } from '../components/TextLoRAWorkflow';
import { ImageLoRAWorkflow } from '../components/ImageLoRAWorkflow';
import { LiveTrainingView } from '../components/LiveTrainingView';
import { PageHeader } from '../components/PageHeader';
import './Training.css';

export function Training() {
  const [mode, setMode] = useState(null); // 'text' | 'image' | null
  const [isLive, setIsLive] = useState(false);
  const [currentConfig, setCurrentConfig] = useState(null);
  // No status poll: /api/training/status reports container states, not jobs, so
  // there is nothing to resume a live view from.

  const handleModeSelect = (selectedMode) => {
    setMode(selectedMode);
  };

  // Only a job the backend confirmed (config.job, the start response) opens the
  // live view; without one there is nothing to watch or stop.
  const handleWorkflowSuccess = (config) => {
    if (!config?.job) return;
    setCurrentConfig(config);
    setIsLive(true);
  };

  const handleStopTraining = () => {
    setIsLive(false);
    setMode(null);
    setCurrentConfig(null);
  };

  return (
    <div className="training-page">
      <PageHeader title="Training" hidden />
      {isLive && currentConfig ? (
        <LiveTrainingView
          mode={mode}
          config={currentConfig}
          onStop={handleStopTraining}
        />
      ) : mode === null ? (
        <TrainingModeSelector onSelect={handleModeSelect} />
      ) : mode === 'text' ? (
        <TextLoRAWorkflow
          onSuccess={handleWorkflowSuccess}
          onBack={() => setMode(null)}
        />
      ) : (
        <ImageLoRAWorkflow
          onSuccess={handleWorkflowSuccess}
          onBack={() => setMode(null)}
        />
      )}
    </div>
  );
}
