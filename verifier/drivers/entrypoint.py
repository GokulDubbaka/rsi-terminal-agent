"""
Grading-container entrypoint.

Reads env vars set by the driver, reconstructs TaskSpec, runs the
terminal adapter, writes GradeResult as JSON to /logs/verifier/grade_result.json.

This file is mounted read-only at /opt/rsi-verifier inside the grading
container. It runs as root (container default) so apt-get/dpkg work.
"""
from __future__ import annotations

import json
import os
import sys
import traceback
from pathlib import Path

sys.path.insert(0, "/opt/rsi-verifier")

from verifier.contract.types import (  # noqa: E402
    Domain, Evidence, GradeResult, TaskSpec, Verdict,
)
from verifier.adapters.terminal import TerminalVerifier  # noqa: E402

RESULT_PATH = Path("/logs/verifier/grade_result.json")


def _task_from_env() -> TaskSpec:
    raw = json.loads(os.environ["RSI_TASK_SPEC_JSON"])
    # Path fields serialized as strings on the host — reconstruct.
    raw["test_dir_host_path"] = Path(raw["test_dir_host_path"])
    raw["domain"] = Domain(raw["domain"])
    return TaskSpec(**raw)


def _dump(result: GradeResult) -> dict:
    return {
        "verdict": result.verdict.value,
        "domain": result.domain.value,
        "task_id": result.task_id,
        "reward": result.reward,
        "evidence": {
            "summary": result.evidence.summary,
            "detail": result.evidence.detail,
        },
        "duration_ms": result.duration_ms,
        "verifier_version": result.verifier_version,
    }


def main() -> int:
    RESULT_PATH.parent.mkdir(parents=True, exist_ok=True)
    try:
        task = _task_from_env()
        snapshot_ref = os.environ["RSI_SNAPSHOT_REF"]
        verifier = TerminalVerifier()
        result = verifier.grade(task, snapshot_ref)
    except Exception as e:
        # Verifier itself failed — never blame the agent.
        result = GradeResult(
            verdict=Verdict.ERROR,
            domain=Domain.TERMINAL,
            task_id=os.environ.get("RSI_TASK_ID", "unknown"),
            reward=0.0,
            evidence=Evidence(
                summary=f"entrypoint failure: {type(e).__name__}: {e}",
                detail={"traceback": traceback.format_exc()[-4000:]},
            ),
            verifier_version="entrypoint-0.1.0",
        )
    RESULT_PATH.write_text(json.dumps(_dump(result), indent=2))
    print(f"[entrypoint] wrote {RESULT_PATH}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
