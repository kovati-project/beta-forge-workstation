"""python -m overseer serve | doctor"""

import asyncio
import json
import logging
import os
import sys
import time

from .config import Config


def mint_token_factory(region: str):
    """Short-lived Bedrock bearer token for OpenHands' escalated conversation.
    The overseer's AWS keys never leave this container; the token expires on
    its own (12 hours at most)."""

    def mint() -> str:
        from aws_bedrock_token_generator import provide_token
        return provide_token(region=region)

    return mint


def build(cfg: Config):
    from .openhands import OpenHands
    from .runner import Overseer
    from .store import Store

    supervisor = None  # external: decisions arrive through the API
    if cfg.supervisor == "bedrock":
        from .supervisor import Supervisor
        supervisor = Supervisor(cfg.aws_region, cfg.supervisor_model, cfg.supervisor_fallback_model,
                                cfg.supervisor_effort)
    return Overseer(cfg, Store(cfg.db_path), OpenHands(cfg.openhands_url), supervisor,
                    mint_token_factory(cfg.aws_region))


def serve() -> None:
    import uvicorn

    from .api import create_app

    cfg = Config.from_env()
    app = create_app(lambda: (build(cfg), cfg.api_token))
    # uvicorn waits for open requests before the runner's cleanup starts, and `digest?wait=`
    # can hold one for minutes. Docker kills the container 10 s after a stop.
    uvicorn.run(app, host="0.0.0.0", port=8080, log_level="info", timeout_graceful_shutdown=1)


def doctor(escalation_model: str | None = None) -> int:
    """Check every dependency the overseer has, without starting a task.
    `escalation_model` tests a candidate before it goes into ESCALATION_LLM_MODEL."""
    from dataclasses import replace

    import httpx
    from anthropic import BetaFallbackState

    from .openhands import OpenHands
    from .supervisor import REVIEW_TIMEOUT, ReviewInput, Supervisor

    cfg = Config.from_env()
    if escalation_model:
        cfg = replace(cfg, escalation_llm_model=escalation_model)
    ok = True

    def report(name: str, passed: bool, detail: str) -> None:
        nonlocal ok
        ok &= passed
        print(f"  {'PASS' if passed else 'FAIL'}  {name}: {detail}")

    async def check_openhands():
        oh = OpenHands(cfg.openhands_url)
        try:
            s = await oh.settings()
            report("OpenHands", True, f"{cfg.openhands_url}, model {s.get('llm_model')}")
        except httpx.HTTPStatusError as e:
            if e.response.status_code != 404:
                report("OpenHands", False, f"{cfg.openhands_url}: {e}")
            else:
                # A new host, not a fault (deploy-phase11.sh takes it the same way): OpenHands
                # answers, but starts no conversation until its settings have been saved once.
                print("  WARN  OpenHands: no saved settings yet. Open https://openhands.ai.local "
                      "and save them before submitting a task")
        except Exception as e:  # noqa: BLE001
            report("OpenHands", False, f"{cfg.openhands_url}: {e}")
        finally:
            await oh.aclose()

    print("Overseer doctor")
    asyncio.run(check_openhands())

    if cfg.supervisor != "bedrock":
        print("  SKIP  Supervisor: SUPERVISOR=external, decisions come through the API")
        print("All checks passed." if ok else "Some checks failed.")
        return 0 if ok else 1

    try:
        sup = Supervisor(cfg.aws_region, cfg.supervisor_model, cfg.supervisor_fallback_model,
                         cfg.supervisor_effort)
        sample = ReviewInput(
            task="Create hello.py that prints hello.", elapsed_minutes=2, agent_state="finished",
            notes="", log='[#5] EDIT create /workspace/hello.py\n[#6]   -> ok (+1/-0 lines)\n'
                          '[#7] RUN: python hello.py\n[#8]   -> exit 0: hello\n[#9] FINISH: done',
            changed_files=["A hello.py"], steers_used=0, steers_left=8, escalated=False,
            escalation_available=False, risky=[], error_streak=0)

        async def ask():
            answer = await sup.review(sample, BetaFallbackState())
            await sup.probe()  # what is asked before a queued task starts after a failure
            return answer

        t0 = time.time()
        d, usage = asyncio.run(asyncio.wait_for(ask(), REVIEW_TIMEOUT))
        report("Supervisor (Bedrock)", d.action == "done",
               f"{usage['model']} answered '{d.action}' in {time.time() - t0:.1f}s "
               f"({usage['input_tokens']} in / {usage['output_tokens']} out)")
    except Exception as e:  # noqa: BLE001
        report("Supervisor (Bedrock)", False, f"{type(e).__name__}: {e}")

    if not cfg.escalation_llm_model:
        print("  SKIP  Escalation: ESCALATION_LLM_MODEL is empty, so escalation is off")
    else:
        try:
            import boto3
            from botocore.config import Config as BotoConfig

            token = mint_token_factory(cfg.aws_region)()
            model_id = cfg.escalation_llm_model.split("/", 1)[-1]
            if model_id.startswith("converse/"):
                model_id = model_id.split("/", 1)[1]
            # Same path OpenHands' LiteLLM uses: bedrock-runtime authenticated
            # with the minted bearer token (botocore reads this variable; this
            # is a one-shot doctor process, so setting it here is harmless).
            os.environ["AWS_BEARER_TOKEN_BEDROCK"] = token
            client = boto3.client("bedrock-runtime", region_name=cfg.aws_region,
                                  config=BotoConfig(retries={"max_attempts": 1}))
            body = {"anthropic_version": "bedrock-2023-05-31", "max_tokens": 32,
                    "messages": [{"role": "user", "content": "Reply with the word ok."}]}
            t0 = time.time()
            r = client.invoke_model(modelId=model_id, body=json.dumps(body))
            out = json.loads(r["body"].read())
            text = next((b.get("text", "") for b in out.get("content", []) if b.get("type") == "text"), "")
            report("Escalation model (bedrock-runtime)", True,
                   f"{model_id} replied {text.strip()[:40]!r} in {time.time() - t0:.1f}s")
        except Exception as e:  # noqa: BLE001
            report("Escalation model (bedrock-runtime)", False, f"{type(e).__name__}: {e}")

    print("All checks passed." if ok else "Some checks failed.")
    return 0 if ok else 1


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    cmd = sys.argv[1] if len(sys.argv) > 1 else "serve"
    if cmd == "serve":
        serve()
        return 0
    if cmd == "doctor":
        return doctor(sys.argv[2] if len(sys.argv) > 2 else None)
    print("usage: python -m overseer serve | doctor [escalation-litellm-model]", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
