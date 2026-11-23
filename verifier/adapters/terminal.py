"""
Terminal domain adapter — v0.2.0.

Implements VerifierContract for Terminal-Bench 2.1-style tasks inside a
grading container started from a `podman commit` snapshot of the agent's
final state.

Hardening model (matches the sealed plan's verifier-isolation contract):
  * /opt/rsi-verifier/verifier is mounted read-only.
  * /opt/rsi-grader is the trusted Python runtime, mounted read-only,
    invoked with `-I` (no PYTHONPATH, no PYTHONHOME, no user site).
  * The driver verifies checksums of /bin/sh, /usr/bin/readelf,
    /usr/bin/objdump, and glibc loader libraries against expected
    baselines BEFORE this adapter is invoked. A mismatch is reported
    as Verdict.ERROR by the driver, not by this adapter.
  * The publisher's test_outputs.py runs unmodified against the copied
    pristine test sources at /tests-readonly.

Reward derivation:
  pytest exit code -> (verdict, reward)
      0  -> (PASS,  1.0)   all tests passed
      1  -> (FAIL,  0.0)   one or more tests failed
      2+ -> (ERROR, 0.0)   pytest-level problem, verifier defect

No stubs, no test.sh, no reward.txt.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

from verifier.contract.types import (
    Domain,
    Evidence,
    GradeResult,
    TaskSpec,
    Verdict,
    VerifierContract,
)


TEST_SRC_MOUNT = Path("/tests-readonly")
TEST_WORK = Path("/tests")


class TerminalVerifier(VerifierContract):
    DOMAIN = Domain.TERMINAL
    VERSION = "0.2.0"

    def grade(self, task: TaskSpec, agent_snapshot_ref: str) -> GradeResult:
        started = time.time()
        try:
            self._prepare_dirs()
            copy_detail = self._copy_test_sources()
            rc, stdout, stderr, duration = self._run_pytest(task)
            return self._make_result(
                task=task,
                agent_snapshot_ref=agent_snapshot_ref,
                started=started,
                rc=rc,
                stdout=stdout,
                stderr=stderr,
                pytest_duration=duration,
                copy_detail=copy_detail,
            )
        except subprocess.TimeoutExpired as e:
            return self._error(task, started, f"pytest timeout after {e.timeout}s")
        except Exception as e:
            return self._error(task, started, f"{type(e).__name__}: {e}")

    def _prepare_dirs(self) -> None:
        TEST_WORK.mkdir(parents=True, exist_ok=True)

    def _copy_test_sources(self) -> dict:
        if not TEST_SRC_MOUNT.exists():
            raise RuntimeError(
                f"pristine test source mount missing: {TEST_SRC_MOUNT}"
            )
        copied = []
        for f in TEST_SRC_MOUNT.iterdir():
            if not f.is_file():
                continue
            dst = TEST_WORK / f.name
            shutil.copy2(f, dst)
            copied.append(f.name)
        if not copied:
            raise RuntimeError(
                f"no files found in {TEST_SRC_MOUNT} — driver mount broken?"
            )
        if not (TEST_WORK / "test_outputs.py").exists():
            raise RuntimeError(
                "test_outputs.py not present after copy — publisher layout mismatch?"
            )
        return {"copied": sorted(copied)}

    def _run_pytest(self, task: TaskSpec) -> tuple[int, str, str, float]:
        budget = max(60, int(task.timeout_sec) - 60)
        clean_env = {
            "PATH": os.environ.get(
                "PATH",
                "/opt/rsi-trusted-bin:/usr/local/sbin:/usr/local/bin:"
                "/usr/bin:/bin:/usr/sbin:/sbin",
            ),
            "HOME": "/tmp",
            "LC_ALL": "C.UTF-8",
            "LANG": "C.UTF-8",
            "PYTHONDONTWRITEBYTECODE": "1",
        }
        started = time.time()
        r = subprocess.run(
            [
                sys.executable, "-I", "-m", "pytest",
                str(TEST_WORK / "test_outputs.py"),
                "-v", "--tb=short",
                "-p", "no:cacheprovider",
            ],
            capture_output=True, text=True,
            timeout=budget,
            env=clean_env,
            cwd=str(TEST_WORK),
        )
        return r.returncode, r.stdout, r.stderr, time.time() - started

    def _rc_to_verdict_reward(self, rc: int) -> tuple[Verdict, float]:
        if rc == 0:
            return Verdict.PASS, 1.0
        if rc == 1:
            return Verdict.FAIL, 0.0
        return Verdict.ERROR, 0.0

    def _make_result(
        self, *, task, agent_snapshot_ref, started,
        rc, stdout, stderr, pytest_duration, copy_detail,
    ) -> GradeResult:
        verdict, reward = self._rc_to_verdict_reward(rc)
        return GradeResult(
            verdict=verdict,
            domain=self.DOMAIN,
            task_id=task.task_id,
            reward=reward,
            evidence=Evidence(
                summary=f"pytest rc={rc} verdict={verdict.value} reward={reward}",
                detail={
                    "pytest_rc": rc,
                    "pytest_duration_s": round(pytest_duration, 2),
                    "pytest_stdout_tail": stdout[-4000:],
                    "pytest_stderr_tail": stderr[-4000:],
                    "test_sources_copied": copy_detail,
                    "agent_snapshot_ref": agent_snapshot_ref,
                },
            ),
            duration_ms=int((time.time() - started) * 1000),
            verifier_version=self.VERSION,
        )

    def _error(self, task: TaskSpec, started: float, message: str) -> GradeResult:
        return GradeResult(
            verdict=Verdict.ERROR,
            domain=self.DOMAIN,
            task_id=task.task_id,
            reward=0.0,
            evidence=Evidence(summary=message),
            duration_ms=int((time.time() - started) * 1000),
            verifier_version=self.VERSION,
        )
