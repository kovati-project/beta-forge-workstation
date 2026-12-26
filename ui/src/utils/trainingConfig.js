// Training configuration: what the two wizards collect, its limits, and the fixed
// facts about the trainers.

// A rough, fixed figure per base model for QLoRA (4-bit base). Not a measurement.
export const VRAM_ESTIMATES = {
  'qwen2.5-32b-instruct': 65,
  'qwen2.5-7b-instruct': 8,
  'qwen3-30b-a3b': 20,
  'llama-70b': 80,
  'mistral-large': 50,
};

// `repo`: the model's Hugging Face name. `layerClass`: the layer FSDP wraps, which
// configs/axolotl/qlora_4gpu.yml sets to Qwen2's (fsdp_transformer_layer_cls_to_wrap).
export const BASE_MODELS_TEXT = [
  { id: 'qwen2.5-32b-instruct', label: 'Qwen2.5-32B (recommended)', repo: 'Qwen/Qwen2.5-32B-Instruct', layerClass: 'Qwen2DecoderLayer' },
  { id: 'qwen2.5-7b-instruct', label: 'Qwen2.5-7B', repo: 'Qwen/Qwen2.5-7B-Instruct', layerClass: 'Qwen2DecoderLayer' },
  { id: 'qwen3-30b-a3b', label: 'Qwen3-30B-A3B', repo: 'Qwen/Qwen3-30B-A3B', layerClass: 'Qwen3MoeDecoderLayer' },
  { id: 'llama-70b', label: 'Llama 2 70B', repo: 'meta-llama/Llama-2-70b-hf', layerClass: 'LlamaDecoderLayer' },
  { id: 'mistral-large', label: 'Mistral Large', repo: 'mistralai/Mistral-Large-Instruct-2407', layerClass: 'MistralDecoderLayer' },
];

export const BASE_MODELS_IMAGE = [
  { id: 'sdxl-1.0', label: 'SDXL 1.0 (recommended)' },
  { id: 'sdxl-turbo', label: 'SDXL Turbo' },
  { id: 'sd-3.5-medium', label: 'SD 3.5 Medium' },
];

export const IMAGE_RESOLUTIONS = [1024, 768, 512];

// One shape per wizard. Every step reads and writes these keys, and the summary,
// the handover and the request are built from them (utils/trainingHandover.js).
// The names are the trainers' own where they have one (configs/axolotl,
// configs/kohya). A typed number is kept as its text, so that its field can be
// empty while it is retyped.
export const TEXT_LORA_INITIAL = {
  dataset_path: '',
  base_model: 'qwen2.5-32b-instruct',
  lora_r: 64,
  lora_alpha: 128,
  learning_rate: '2e-5',
  num_epochs: '3',
  micro_batch_size: '2',
  gradient_accumulation_steps: '4',
  interruption_accepted: false,
};

export const IMAGE_LORA_INITIAL = {
  base_model: 'sdxl-1.0',
  network_dim: '32',
  max_train_steps: '1000',
  learning_rate: '1e-4',
  resolution: 1024,
};

// [smallest, largest] of each typed whole number. The fields declare the same.
export const TEXT_LORA_LIMITS = {
  num_epochs: [1, 20],
  micro_batch_size: [1, 8],
  gradient_accumulation_steps: [1, 16],
};

export const IMAGE_LORA_LIMITS = {
  network_dim: [8, 128],
  max_train_steps: [100, 5000],
};

const isWholeNumber = (text, [min, max]) => /^\d+$/.test(text) && Number(text) >= min && Number(text) <= max;

const isLearningRate = (text) => /^(\d+(\.\d*)?|\.\d+)(e[+-]?\d+)?$/i.test(text)
  && Number(text) > 0 && Number(text) <= 1;

// What is wrong with the typed values, as {key: message}; {} when all can be used.
export function fieldProblems(values, limits) {
  const problems = {};
  for (const [key, range] of Object.entries(limits)) {
    if (!isWholeNumber(values[key].trim(), range)) {
      problems[key] = `Enter a whole number from ${range[0]} to ${range[1]}.`;
    }
  }
  if (!isLearningRate(values.learning_rate.trim())) {
    problems.learning_rate = 'Enter a number above 0 and at most 1, for example 2e-5.';
  }
  return problems;
}

export const TRAINING_PROFILES = {
  text: {
    name: 'training-lora-text',
    gpus: [0, 1, 2, 3],
    engine: 'axolotl',
  },
  image: {
    name: 'training-lora-image',
    gpus: [1, 2],
    engine: 'kohya',
  },
};
