// What a training wizard hands over: the settings to put in the trainer's config
// file and, should jobs ever be supported, the request. Both are built from the
// wizard's values (utils/trainingConfig.js), and only once fieldProblems() finds
// nothing wrong with them.
import { BASE_MODELS_TEXT } from './trainingConfig';

// Where the text dataset goes on the host. compose.training.yml mounts
// /data/datasets/text at /workspace/datasets in the axolotl container.
export const TEXT_DATASET_DIR = '/data/datasets/text/formatted';
const inContainer = (hostPath) => hostPath.replace(/^\/data\/datasets\/text\//, '/workspace/datasets/');

// The typed number as YAML and TOML both read it: kept as typed when it has a
// form they accept, else rewritten ("1." and ".5" are not TOML).
export const numberText = (text) => {
  const typed = text.trim();
  return /^(0|[1-9]\d*)(\.\d+)?(e[+-]?\d+)?$/i.test(typed) ? typed : String(Number(typed));
};

export function textRequest(values) {
  return {
    engine: 'axolotl',
    dataset_path: values.dataset_path,
    base_model: values.base_model,
    lora_r: values.lora_r,
    lora_alpha: values.lora_alpha,
    learning_rate: Number(values.learning_rate),
    num_epochs: Number(values.num_epochs),
    micro_batch_size: Number(values.micro_batch_size),
    gradient_accumulation_steps: Number(values.gradient_accumulation_steps),
  };
}

// The keys of configs/axolotl/qlora_4gpu.yml the wizard's choices stand for.
export function axolotlSettings(values) {
  const path = inContainer(values.dataset_path);
  const slash = path.lastIndexOf('/');
  const file = path.slice(slash + 1);
  const model = BASE_MODELS_TEXT.find((m) => m.id === values.base_model);
  return [
    `# base model: ${model.repo} (Hugging Face)`,
    // The folder name the Models tab suggests for a download.
    `base_model: /workspace/models/${model.repo.split('/').pop().toLowerCase()}`,
    'datasets:',
    `  - path: ${path.slice(0, slash)}`,
    '    type: alpaca',
    '    data_files:',
    // A JSON string is a quoted YAML scalar.
    `      - ${/^[\w-][\w.-]*\.jsonl?$/.test(file) ? file : JSON.stringify(file)}`,
    `lora_r: ${values.lora_r}`,
    `lora_alpha: ${values.lora_alpha}`,
    `learning_rate: ${numberText(values.learning_rate)}`,
    `num_epochs: ${Number(values.num_epochs)}`,
    `micro_batch_size: ${Number(values.micro_batch_size)}`,
    `gradient_accumulation_steps: ${Number(values.gradient_accumulation_steps)}`,
    '# inside fsdp_config, this line has to read:',
    `#   fsdp_transformer_layer_cls_to_wrap: ${model.layerClass}`,
  ].join('\n');
}

export function imageRequest(values) {
  return {
    engine: 'kohya',
    base_model: values.base_model,
    network_dim: Number(values.network_dim),
    max_train_steps: Number(values.max_train_steps),
    learning_rate: Number(values.learning_rate),
    resolution: values.resolution,
  };
}

// The command in the first lines of configs/kohya/sdxl_lora.toml.
export const KOHYA_COMMAND = 'docker exec -w /app/sd-scripts kohya accelerate launch --num_processes 1 '
  + '--mixed_precision bf16 sdxl_train_network.py --config_file /configs/sdxl_lora.toml';

const SDXL_BASE = '/models/checkpoints/sdxl-base/sd_xl_base_1.0.safetensors';

// The keys of configs/kohya/sdxl_lora.toml the wizard's choices stand for, or null
// for a base model that file and its command cannot train (SD 3.5).
export function kohyaSettings(values) {
  if (values.base_model === 'sd-3.5-medium') return null;
  return [
    values.base_model === 'sdxl-turbo'
      ? '# pretrained_model_name_or_path = the path of your SDXL Turbo checkpoint'
      : `pretrained_model_name_or_path = "${SDXL_BASE}"`,
    `resolution = "${values.resolution},${values.resolution}"`,
    '# delete the max_train_epochs line: it overrides max_train_steps',
    `max_train_steps = ${Number(values.max_train_steps)}`,
    `learning_rate = ${numberText(values.learning_rate)}`,
    `network_dim = ${Number(values.network_dim)}`,
  ].join('\n');
}
