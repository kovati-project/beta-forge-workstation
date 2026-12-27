"""The training configs against what the pinned images understand (#22, #23).

Both trainers ignore a setting they do not know without a message, so a typo or a newer
name silently trains with something else. The key lists below were checked in the sources
of the pinned versions; when a pin moves, check them again and update PINS.
"""
import re
import shlex
import tomllib
from pathlib import Path, PurePosixPath

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
SERVICES = yaml.safe_load((ROOT / "docker" / "compose.training.yml").read_text(encoding="utf-8"))["services"]
KOHYA_TOML = ROOT / "configs" / "kohya" / "sdxl_lora.toml"
AXOLOTL = sorted((ROOT / "configs" / "axolotl").glob("*.yml"))

PINS = {"kohya": "kohya-ss-gui:v26.0.0", "axolotl": "main-py3.11-cu121-2.3.1@sha256:60a076ae"}

# sd-scripts 6721028c (kohya_ss v26.0.0): library/args.py, train_network.py
KOHYA_KEYS = {
    "pretrained_model_name_or_path", "v_parameterization", "train_data_dir", "resolution",
    "train_batch_size", "enable_bucket", "output_dir", "output_name", "save_every_n_epochs",
    "max_train_epochs", "learning_rate", "lr_scheduler", "optimizer_type", "mixed_precision",
    "gradient_checkpointing", "sdpa", "network_module", "network_dim", "network_alpha", "log_with",
    "logging_dir",
}
# axolotl d356740f (2024-11-10): utils/config/models/input/v0_4_1 (model_type is an alias there)
AXOLOTL_KEYS = {
    "base_model", "model_type", "tokenizer_type", "adapter", "load_in_4bit", "bf16", "tf32",
    "fsdp", "fsdp_config", "gradient_checkpointing", "gradient_checkpointing_kwargs",
    "datasets", "dataset_prepared_path", "val_set_size", "output_dir", "sequence_len",
    "sample_packing", "flash_attention", "micro_batch_size", "gradient_accumulation_steps", "num_epochs",
    "max_steps", "learning_rate", "lr_scheduler", "warmup_ratio", "optimizer", "lora_r",
    "lora_alpha", "lora_dropout", "lora_target_modules", "saves_per_epoch", "logging_steps",
}


def _kohya():
    # sd-scripts merges the sections into one set of options
    return {k: v for section in tomllib.loads(KOHYA_TOML.read_text(encoding="utf-8")).values()
            for k, v in section.items()}


def _axolotl(path):
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def _mounted(service, path):
    targets = [v.split(":")[1] for v in SERVICES[service]["volumes"]]
    return any(path == t or path.startswith(t + "/") for t in targets)


@pytest.mark.parametrize("service", PINS)
def test_the_pins_the_key_lists_were_checked_for(service):
    assert PINS[service] in SERVICES[service]["image"], (
        "the image moved: check the configs' settings against the new version, then update this file")


def test_kohya_settings_are_known_and_a_network_is_chosen():
    config = _kohya()
    assert set(config) <= KOHYA_KEYS
    assert config["network_module"] == "networks.lora"      # no default: training fails without it
    assert config["sdpa"] is True                           # default: no memory-saving attention


def test_kohya_paths_and_the_config_itself_are_mounted():
    config = _kohya()
    for key in ("pretrained_model_name_or_path", "train_data_dir", "output_dir", "logging_dir"):
        assert _mounted("kohya", config[key]), f"{key} = {config[key]}"
    assert "../configs/kohya:/configs:ro" in SERVICES["kohya"]["volumes"]
    command = KOHYA_TOML.read_text(encoding="utf-8").split("[", 1)[0]
    assert re.search(r"--config_file /configs/(\S+)", command).group(1) == KOHYA_TOML.name


def test_the_axolotl_configs_were_found():
    assert {p.name for p in AXOLOTL} >= {"qlora_4gpu.yml", "smoke_test.yml"}


@pytest.mark.parametrize("path", AXOLOTL, ids=lambda p: p.name)
def test_axolotl_settings_are_known_and_checkpointing_is_on(path):
    config = _axolotl(path)
    assert set(config) <= AXOLOTL_KEYS
    assert config["gradient_checkpointing"] is True


@pytest.mark.parametrize("path", AXOLOTL, ids=lambda p: p.name)
def test_packed_samples_do_not_attend_to_each_other(path):
    # axolotl d356740f keeps packed samples apart only with flash_attention (utils/models.py,
    # patch_for_multipack); otherwise it logs a warning and trains anyway.
    config = _axolotl(path)
    assert not config.get("sample_packing") or config.get("flash_attention") is True


@pytest.mark.parametrize("path", AXOLOTL, ids=lambda p: p.name)
def test_axolotl_paths_are_mounted(path):
    config = _axolotl(path)
    paths = [config["base_model"], config["output_dir"], *(d["path"] for d in config["datasets"])]
    assert all(_mounted("axolotl", p) for p in paths), paths


def test_a_training_start_reads_no_kept_prepared_data():
    # axolotl d356740f names prepared data after settings and each dataset's `path`, not its
    # files or content, and loads it only when dataset_prepared_path is set
    # (utils/data/sft.py). The empty one on the command line overrides what a config says,
    # also in a copy someone made of an older config.
    command = shlex.split(SERVICES["axolotl"]["command"])
    assert command[command.index("-m") + 1] == "axolotl.cli.train"
    assert command[-1] == "--dataset_prepared_path="


@pytest.mark.parametrize("path", AXOLOTL, ids=lambda p: p.name)
def test_axolotl_datasets_are_files_under_the_dataset_mount(path):
    # axolotl d356740f hands data_files to `datasets` as written, which looks a relative
    # one up in the working directory, not in `path` (utils/data/sft.py).
    mount = next(v.split(":")[1] for v in SERVICES["axolotl"]["volumes"]
                 if v.startswith("/data/datasets/text:"))
    for dataset in _axolotl(path)["datasets"]:
        files = dataset.get("data_files") or []
        locations = [dataset["path"], *([files] if isinstance(files, str) else files)]
        assert all(p.startswith(mount + "/") for p in locations), locations
        # A folder without data_files would be read as a saved Arrow dataset.
        assert files or PurePosixPath(dataset["path"]).suffix == ".jsonl", dataset["path"]


@pytest.mark.parametrize("path", AXOLOTL, ids=lambda p: p.name)
def test_axolotl_configs_name_no_prepared_data_folder(path):
    assert "dataset_prepared_path" not in _axolotl(path)


def test_smoke_test_has_no_evaluation():
    config = _axolotl(next(p for p in AXOLOTL if p.name == "smoke_test.yml"))
    # A small evaluation split makes sample_packing fail ("split is too small").
    assert config["val_set_size"] == 0
