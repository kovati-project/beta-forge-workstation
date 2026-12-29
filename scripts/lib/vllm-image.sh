#!/usr/bin/env bash
# Shared helper: the vLLM image of the compose stack, for the host scripts that run a
# one-off container from it (compose.inference.yml: vllm/vllm-openai:${VLLM_TAG:-...}).
# The default tag here must stay the one there; the tests compare them.
#
# Usage: source "$REPO/scripts/lib/vllm-image.sh"
#        image=$(vllm_image "$REPO")

# shellcheck source=env-file.sh
source "$(dirname "${BASH_SOURCE[0]}")/env-file.sh"   # env_file_compose

# vllm_image REPO: the tag is resolved as compose resolves it. An exported VLLM_TAG, an
# empty one too, wins over REPO/docker/.env, and an empty value means the default. A
# missing docker/.env is not an error.
vllm_image() {
    local env_file=$1/docker/.env tag=""
    if [[ -n "${VLLM_TAG+set}" ]]; then
        tag=$VLLM_TAG
    elif [[ -e "$env_file" && ! -r "$env_file" ]]; then
        printf 'WARNING: cannot read %s: a VLLM_TAG set there is not used\n' "$env_file" >&2
    elif env_file_compose "$env_file" VLLM_TAG; then
        tag=$ENV_FILE_VALUE
    fi
    printf 'vllm/vllm-openai:%s' "${tag:-v0.23.0}"
}
