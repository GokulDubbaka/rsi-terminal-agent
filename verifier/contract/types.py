"""
IMMUTABLE VERIFIER CONTRACT — DO NOT EDIT.

This file defines the interface the sandbox layer relies on. It has no
domain logic and must not acquire any. It defines the data shapes and the
invariants every adapter must honor.

The agent process NEVER imports, reads, or executes anything in the
`verifier` package. It is loaded only by the driver, which runs in a
separate container (the grading container) after the agent has stopped.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Optional


class Domain(str, Enum):
    """Exactly four domains. GUI is deferred — no GUI adapter here, ever."""
    TERMINAL = "terminal"
    REPO = "repo"
    TOOL_CALLING = "tool_calling"
    PLANNING = "planning"


class Verdict(str, Enum):
    """Three outcomes. `ERROR` means the verifier itself could not grade."""
    PASS = "pass"
    FAIL = "fail"
    ERROR = "error"


@dataclass(frozen=True)
class TaskSpec:
    """
    Immutable description of a task. Populated by the driver from a
    canonical task definition; never from agent-controlled input.

    All fields are validated by the driver before the adapter sees
    them. Adapters must not re-validate and must not accept a
    TaskSpec whose `task_id` differs from the one the driver logged.
    """
    task_id: str
    domain: Domain
    docker_image: str          # MUST be pinned by digest, not tag
    cpus: float
    memory_mb: int
    storage_mb: int
    timeout_sec: float
    allow_network: bool        # if False, driver runs with --network=none
    test_dir_host_path: Path   # driver mounts this :ro into grading container
    environment_env: dict = field(default_factory=dict)
    verifier_env: dict = field(default_factory=dict)


@dataclass(frozen=True)
class Evidence:
    """
    Opaque-to-caller evidence record. Adapters put domain-specific
    evidence here (pytest output, ELF analysis, schema validation
    results). Nothing here is trusted by the driver; it is only
    stored for audit and trajectory writing.
    """
    summary: str
    detail: dict = field(default_factory=dict)


@dataclass(frozen=True)
class GradeResult:
    """
    The only return shape an adapter is allowed to produce.

    `reward` is in [0.0, 1.0]. `duration_ms` is measured by the driver,
    not by the adapter; adapters set it to 0 and the driver overwrites.
    `verifier_version` is captured from the adapter at call time; the
    driver records it on the trajectory.
    """
    verdict: Verdict
    domain: Domain
    task_id: str
    reward: float
    evidence: Evidence
    duration_ms: int = 0
    verifier_version: str = ""


class VerifierContract(ABC):
    """
    IMMUTABLE VERIFIER CONTRACT.

    Every domain adapter subclasses this. The driver enforces the
    invariants below; an adapter that violates one causes the driver
    to return `Verdict.ERROR`, not `Verdict.FAIL` — i.e. the agent is
    not blamed for a verifier defect.

    ENFORCED INVARIANTS
    -------------------
    1. Agent isolation.  The agent container is STOPPED before the
       adapter is invoked. The adapter operates on a snapshot reference
       (`agent_snapshot_ref`), never on a live agent process. The
       adapter MUST NOT spawn work in the agent's original container.

    2. Test-source read-only.  `test_dir_host_path` is mounted read-only
       into the grading container at a driver-chosen path. The adapter
       MUST treat that path as read-only and MUST copy sources to a
       scratch directory before any compilation.

    3. Binary integrity.  The driver force-reinstalls verifier-invoked
       binaries (binutils, python3, etc.) from signed OS packages before
       pytest runs, and compares sha256 hashes to the pre-commit capture.
       A mismatch yields `Verdict.ERROR`. Adapters MUST NOT bypass these
       binaries or substitute their own.

    4. No exceptions to the caller.  Adapters MUST catch every exception
       internally and translate it to `Verdict.ERROR`. The driver treats
       any propagated exception as a contract violation and records a
       `verifier_contract_violation` event on the trajectory.

    5. Deterministic, time-boxed.  Adapters MUST honor `task.timeout_sec`
       minus a 60-second safety margin. Any work that would exceed this
       MUST be aborted with `Verdict.ERROR` (never `FAIL` — the agent
       is not at fault for the verifier timing out).

    6. No side effects on the host.  The adapter MUST NOT write to the
       host filesystem outside the grading container, MUST NOT modify
       /mnt/nvme/verifier, MUST NOT open network connections (unless
       `task.allow_network` is True and the driver has opened one for
       the grading container), and MUST NOT spawn sub-agents.

    7. Result immutability.  `GradeResult`, `Evidence`, and `TaskSpec`
       are frozen dataclasses. Adapters MUST NOT attempt to mutate them
       after construction. Violations are caught by dataclass freezing
       at runtime and by a driver-side post-check.

    8. Version reported honestly.  `self.VERSION` MUST be a semver string
       that the driver logs. Adapters MUST bump it whenever the reward
       semantics change — even for "small" changes.
    """

    DOMAIN: Domain = None
    VERSION: str = "0.0.0"

    @abstractmethod
    def grade(
        self,
        task: TaskSpec,
        agent_snapshot_ref: str,
    ) -> GradeResult:
        """
        Grade the agent's work. Called exactly once per task by the driver.

        Parameters
        ----------
        task
            Fully validated, immutable task description.
        agent_snapshot_ref
            Opaque reference to the committed container snapshot of the
            agent's final state. The driver translates this reference to a
            concrete podman image name; the adapter MUST NOT assume any
            particular format.

        Returns
        -------
        GradeResult
            Must have `verdict`, `domain`, `task_id` set correctly.
            `reward` must be in [0.0, 1.0]. `duration_ms` will be
            overwritten by the driver.

        Raises
        ------
        Adapters MUST NOT raise. Anything that goes wrong inside the
        adapter body must be caught and translated to `Verdict.ERROR`.
        """
        raise NotImplementedError
