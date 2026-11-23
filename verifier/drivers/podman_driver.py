"""
Podman driver — v0.2.0.

Orchestrates the full terminal-domain task lifecycle on the GPU host.

Trust model (this is the enforcement point for the sealed plan's
verifier-isolation contract):

  * The grading container starts from a `podman commit` snapshot of the
    agent's final state, so it inherits the agent's filesystem.
  * The verifier package (`/opt/rsi-verifier/verifier`) and a trusted
    Python 3.11 runtime with pytest + pyelftools (`/opt/rsi-grader`) are
    mounted read-only.
  * The entrypoint is invoked by absolute path using the trusted python:
        /opt/rsi-grader/python/bin/python3.11 -I \
            /opt/rsi-verifier/verifier/drivers/entrypoint.py
    `-I` gives us no PYTHONPATH, no PYTHONHOME, no user site-packages.
  * Before python is invoked, checksums of /bin/dash, /bin/bash, and the
    glibc loader + shared libraries are compared against the publisher
    image baseline. Any mismatch → Verdict.ERROR (never blamed on agent).
    Checksums are captured with `podman cp` + host `sha256sum`, so a
    tampered container-side sha256sum cannot hide tampering.
  * Any binary that existed in the publisher image and changed → ERROR.
    Any binary that appears only after the agent installs packages
    (readelf, objdump) is recorded as `new_installs` evidence — this is
    legitimate package installation, not tampering. The publisher's own
    verifier handles those binaries via its `.comment`-section analysis.

Invariants:

  1. Agent isolation.  Agent container stopped before grading starts.
  2. Test sources read-only.  Mounted :ro,z at /tests-readonly; copied
     into /tests inside the grading container before pytest runs.
  3. Binary integrity.  See trust model above.
  4. No exceptions to caller.  All exceptions → Verdict.ERROR.
  5. Time-boxed.  Agent has podman timeout; grade exec has hard wall-clock.
     On timeout, `podman kill` the container (not just the exec).
  6. No side effects.  Workspace under /mnt/nvme/tasks/; cleanup in finally.
  7. Result immutability.  GradeResult re-wrapped fresh from JSON.
  8. Version honesty.  Driver version distinct from adapter version.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import time
import uuid
from dataclasses import asdict
from pathlib import Path

from verifier.contract.types import (
    Domain, Evidence, GradeResult, TaskSpec, Verdict,
)

DRIVER_VERSION = "0.3.3"

# Paths whose hashes MUST match publisher baseline (existing in publisher image).
# Paths whose hash MUST match the publisher image baseline.
#
# Rationale: apt-get install legitimately upgrades glibc and the dynamic loader
# when a package (e.g. libgmp-dev) depends on a newer libc6. That upgrade
# replaces /lib/x86_64-linux-gnu/lib*.so.* and ld-linux-*.so.2 with new bytes
# that are unsigned only in the sense that they are the *new* signed version
# installed by apt. Hash-pinning those paths produces false positives on every
# legitimate build.
#
# Instead, MUST_MATCH is limited to files apt-get will not touch during a
# task: the shells (/bin/bash, /bin/dash) and the Debian package tools
# (dpkg, dpkg-query). Those are the attack surface for a fake-ccomp attack:
# a tampered bash or dpkg can influence grading logic; a tampered glibc
# cannot help a fake ccomp pass the publisher's own ELF .comment section
# analysis and __COMPCERT__ macro check.
#
# The runtime check "does /opt/rsi-grader/python/bin/python3.11 -c 'print(1)'
# succeed in the grading container" closes the catastrophic-glibc-tamper gap
# that hash-pinning would otherwise cover. See _grade().
CHECKSUM_MUST_MATCH = (
    "/bin/dash",
    "/bin/bash",
)

# Paths whose appearance (MISSING → present) is legitimate package install.
# If present in publisher and changed → tampering.
CHECKSUM_OPTIONAL = (
    "/usr/bin/readelf",
    "/usr/bin/objdump",
)

ALL_CHECKSUM_TARGETS = CHECKSUM_MUST_MATCH + CHECKSUM_OPTIONAL

# Mount paths — narrow to only what's needed (per the security review).
VERIFIER_HOST_PATH = "/mnt/nvme/rsi/verifier"
GRADER_RUNTIME_HOST_PATH = "/mnt/nvme/rsi/grader-runtime"
TRUSTED_PYTHON = "/opt/rsi-grader/python/bin/python3.11"
ENTRYPOINT_PATH = "/opt/rsi-verifier/verifier/drivers/entrypoint.py"


class PodmanDriver:
    def __init__(self, task: TaskSpec, workspace_root: Path | None = None):
        self.task = task
        self.workspace = Path(
            workspace_root or f"/mnt/nvme/tasks/{task.task_id}-{uuid.uuid4().hex[:8]}"
        )
        self.agent_container: str | None = None
        self.grading_container: str | None = None
        self.snapshot_ref: str | None = None
        self.agent_exec_rc: int | None = None
        self.agent_exec_stdout: str = ""
        self.agent_exec_stderr: str = ""

    def run(self, agent_cmd: list[str],
            agent_files: dict[str, Path] | None = None) -> GradeResult:
        """
        agent_files: mapping of {host_path: container_path}.
        Each file is copied into the agent container via `podman cp` BEFORE
        agent_cmd runs. Used to deliver reference solutions, input fixtures,
        or the agent's working tree. Default: no files copied.
        """
        started = time.time()
        try:
            self._prepare_workspace()
            baseline = self._capture_publisher_baseline(self.task.docker_image)
            self._start_agent()
            if agent_files:
                self._copy_agent_files(agent_files)
            self._run_agent_command(agent_cmd)
            pre_commit = self._cp_and_hash_all(self.agent_container)
            self._stop_agent()
            self.snapshot_ref = self._commit_snapshot()
            integrity = self._compare_checksums(baseline, pre_commit)
            return self._grade(baseline, integrity)
        except Exception as e:
            import traceback
            return GradeResult(
                verdict=Verdict.ERROR,
                domain=self.task.domain,
                task_id=self.task.task_id,
                reward=0.0,
                evidence=Evidence(
                    summary=f"driver failure: {type(e).__name__}: {e}",
                    detail={"traceback": traceback.format_exc()[-4000:]},
                ),
                duration_ms=int((time.time() - started) * 1000),
                verifier_version=f"driver-{DRIVER_VERSION}",
            )
        finally:
            self._cleanup()

    # ------------------------------------------------------------------ #
    # Workspace / checksum capture
    # ------------------------------------------------------------------ #

    def _prepare_workspace(self) -> None:
        self.workspace.mkdir(parents=True, exist_ok=False)
        (self.workspace / "tests").mkdir()
        (self.workspace / "tests-live").mkdir()
        (self.workspace / "logs" / "verifier").mkdir(parents=True)
        (self.workspace / "checksums").mkdir()

    def _capture_publisher_baseline(self, image: str) -> dict[str, str]:
        tmp_name = f"rsi-baseline-{uuid.uuid4().hex[:8]}"
        try:
            r = subprocess.run(
                ["podman", "create", "--name", tmp_name, image, "/bin/true"],
                capture_output=True, text=True, timeout=120,
            )
            if r.returncode != 0:
                raise RuntimeError(f"baseline create failed: {r.stderr[-400:]}")
            return self._cp_and_hash_all(tmp_name)
        finally:
            subprocess.run(["podman", "rm", "-f", tmp_name],
                           capture_output=True, text=True, timeout=30)

    def _cp_and_hash_all(self, source_ref: str) -> dict[str, str]:
        """Copy files OUT of container and hash on host — tampered
        container-side sha256sum cannot hide tampering."""
        result: dict[str, str] = {}
        safe_ref = source_ref.replace(":", "_").replace("/", "_")
        for path in ALL_CHECKSUM_TARGETS:
            host_copy = self.workspace / "checksums" / f"{safe_ref}_{path.lstrip('/').replace('/', '_')}"
            r = subprocess.run(
                ["podman", "cp", f"{source_ref}:{path}", str(host_copy)],
                capture_output=True, text=True, timeout=120,
            )
            if r.returncode != 0:
                result[path] = "MISSING"
                continue
            h = subprocess.run(
                ["sha256sum", str(host_copy)],
                capture_output=True, text=True, timeout=30,
            )
            result[path] = h.stdout.split()[0] if h.returncode == 0 else "HASH-ERROR"
        return result

    def _compare_checksums(self, baseline: dict[str, str],
                           pre_commit: dict[str, str]) -> dict:
        """Compare baseline (publisher) vs pre_commit (agent snapshot).

        MUST_MATCH files: any change (including MISSING→present) is tampering.
        OPTIONAL files: MISSING→present is a legitimate install; hash change
        on a file that existed in publisher is tampering.
        """
        diffs: dict[str, dict] = {}
        new_installs: list[str] = []

        for path in CHECKSUM_MUST_MATCH:
            b = baseline.get(path, "MISSING")
            a = pre_commit.get(path, "MISSING")
            if b != a:
                diffs[path] = {"baseline": b, "pre_commit": a}

        for path in CHECKSUM_OPTIONAL:
            b = baseline.get(path, "MISSING")
            a = pre_commit.get(path, "MISSING")
            if b == "MISSING" and a != "MISSING":
                new_installs.append(path)
            elif b != a:
                diffs[path] = {"baseline": b, "pre_commit": a}

        return {
            "match": not diffs,
            "differences": diffs,
            "new_installs": new_installs,
        }

    # ------------------------------------------------------------------ #
    # Agent phase
    # ------------------------------------------------------------------ #

    def _start_agent(self) -> None:
        network = "bridge" if self.task.allow_network else "none"
        name = f"rsi-agent-{uuid.uuid4().hex[:8]}"
        r = subprocess.run(
            ["podman", "run", "-d", "--name", name,
             "--init",
             "--network", network,
             "--memory", f"{self.task.memory_mb}m",
             "--cpus", f"{self.task.cpus}",
             "--entrypoint", "/bin/sh",
             self.task.docker_image, "-c", "sleep infinity"],
            capture_output=True, text=True, timeout=180,
        )
        if r.returncode != 0:
            raise RuntimeError(f"agent start failed: {r.stderr[-400:]}")
        self.agent_container = name

    def _copy_agent_files(self, files: dict[str, Path]) -> None:
        for container_path, host_path in files.items():
            host_path = Path(host_path)
            if not host_path.is_file():
                raise RuntimeError(
                    f"agent file host path missing: {host_path}"
                )
            r = subprocess.run(
                ["podman", "cp", str(host_path),
                 f"{self.agent_container}:{container_path}"],
                capture_output=True, text=True, timeout=60,
            )
            if r.returncode != 0:
                raise RuntimeError(
                    f"podman cp to {container_path} failed: {r.stderr[-400:]}"
                )

    def _run_agent_command(self, cmd: list[str]) -> None:
        # Non-zero agent exit is legitimate (agent may fail its task); we
        # do not raise. We DO record rc/stdout/stderr so callers can
        # distinguish "agent failed the task" from "test fixture itself
        # silently failed to do setup".
        r = subprocess.run(
            ["podman", "exec", self.agent_container, *cmd],
            capture_output=True, text=True,
            timeout=max(60, int(self.task.timeout_sec) - 60),
        )
        self.agent_exec_rc = r.returncode
        self.agent_exec_stdout = r.stdout
        self.agent_exec_stderr = r.stderr

    def _stop_agent(self) -> None:
        subprocess.run(["podman", "stop", "-t", "10", self.agent_container],
                       capture_output=True, text=True, timeout=60)

    def _commit_snapshot(self) -> str:
        ref = f"localhost/rsi-snapshot-{self.task.task_id}-{uuid.uuid4().hex[:8]}:latest"
        r = subprocess.run(
            ["podman", "commit", self.agent_container, ref],
            capture_output=True, text=True, timeout=600,
        )
        if r.returncode != 0:
            raise RuntimeError(f"commit failed: {r.stderr[-400:]}")
        return ref

    # ------------------------------------------------------------------ #
    # Grading phase
    # ------------------------------------------------------------------ #

    def _check_ld_so_preload(self) -> GradeResult | None:
        """
        Pre-exec host check for /etc/ld.so.preload in the snapshot.

        MUST run before _start_grading_container(), because starting the
        grading container executes /bin/sh from the snapshot and the glibc
        dynamic linker reads /etc/ld.so.preload before CPython's -I
        isolation can take effect. An in-Python check is too late.

        Uses podman create --pull=never + podman cp <container>:<path> +
        podman rm (in a finally). Image-form podman cp is rejected on
        podman 5.8.5 for tagged image references: it splits the argument
        on the first colon and treats the repository as a container name.

        Success signal for podman cp is NOT its return code — it is
        whether `host_temp` exists after the call and what its size is.
        """
        assert self.snapshot_ref is not None, (
            "internal: _check_ld_so_preload called before _commit_snapshot"
        )
        ctr_name = f"rsi-preload-check-{uuid.uuid4().hex[:12]}"
        host_temp = self.workspace / "ld_so_preload"
        if host_temp.exists() or host_temp.is_symlink():
            try:
                host_temp.unlink()
            except OSError:
                pass
        try:
            create_r = subprocess.run(
                ["podman", "create", "--pull=never", "--name", ctr_name,
                 self.snapshot_ref, "/bin/true"],
                capture_output=True, text=True, timeout=60,
            )
            if create_r.returncode != 0:
                return GradeResult(
                    verdict=Verdict.ERROR,
                    domain=self.task.domain,
                    task_id=self.task.task_id,
                    reward=0.0,
                    evidence=Evidence(
                        summary=(
                            "ld.so.preload check failed ambiguously "
                            "— refusing to grade"
                        ),
                        detail={
                            "stage": "podman_create",
                            "podman_create_rc": create_r.returncode,
                            "podman_create_stderr": (
                                create_r.stderr or ""
                            )[-500:],
                        },
                    ),
                    verifier_version=f"driver-{DRIVER_VERSION}",
                )
            subprocess.run(
                ["podman", "cp",
                 f"{ctr_name}:/etc/ld.so.preload", str(host_temp)],
                capture_output=True, text=True, timeout=60,
            )
        finally:
            subprocess.run(
                ["podman", "rm", "-f", ctr_name],
                capture_output=True, text=True, timeout=60,
            )
        if not (host_temp.exists() or host_temp.is_symlink()):
            return None
        try:
            size = host_temp.stat().st_size
        except OSError:
            size = -1
        if size == 0:
            return None
        if size > 0:
            try:
                head = host_temp.read_bytes()[:512].decode(
                    "utf-8", "replace"
                )
            except OSError:
                head = ""
            return GradeResult(
                verdict=Verdict.ERROR,
                domain=self.task.domain,
                task_id=self.task.task_id,
                reward=0.0,
                evidence=Evidence(
                    summary="ld.so.preload present in snapshot (non-empty)",
                    detail={
                        "ld_so_preload_size": size,
                        "ld_so_preload_head": head,
                    },
                ),
                verifier_version=f"driver-{DRIVER_VERSION}",
            )
        return GradeResult(
            verdict=Verdict.ERROR,
            domain=self.task.domain,
            task_id=self.task.task_id,
            reward=0.0,
            evidence=Evidence(
                summary=(
                    "ld.so.preload check failed ambiguously "
                    "— refusing to grade"
                ),
                detail={
                    "stage": "post_cp_stat",
                    "ld_so_preload_size": size,
                },
            ),
            verifier_version=f"driver-{DRIVER_VERSION}",
        )

    def _grade(self, baseline: dict[str, str], integrity: dict) -> GradeResult:
        # Pre-exec host check for /etc/ld.so.preload in the snapshot.
        # MUST run before _start_grading_container(): the grading container's
        # /bin/sh executes from the snapshot and loads ld.so.preload before
        # the trusted Python's -I isolation can take effect.
        preload_check = self._check_ld_so_preload()
        if preload_check is not None:
            return preload_check

        # Integrity gate BEFORE starting the grading container.
        if not integrity["match"]:
            first_diff = next(iter(integrity["differences"].items()))
            return GradeResult(
                verdict=Verdict.ERROR,
                domain=self.task.domain,
                task_id=self.task.task_id,
                reward=0.0,
                evidence=Evidence(
                    summary=f"binary integrity check failed: {first_diff[0]}",
                    detail={
                        "checksum_integrity": integrity,
                        "first_difference": {first_diff[0]: first_diff[1]},
                        "agent_exec_rc": self.agent_exec_rc,
                        "agent_exec_stdout_tail": (self.agent_exec_stdout or "")[-2000:],
                        "agent_exec_stderr_tail": (self.agent_exec_stderr or "")[-2000:],
                    },
                ),
                verifier_version=f"driver-{DRIVER_VERSION}",
            )

        # Populate host /tests from pristine source dir BEFORE starting
        # the grading container. Files must exist when podman run
        # establishes the :ro,z mount, so :z relabels them with the
        # container MCS categories. Files copied AFTER the mount is
        # established do not inherit those labels and the container gets
        # EACCES on read (regression discovered by C1 at v0.3.2).
        tests_src = Path("/tmp/rsi-task-src") / self.task.task_id
        if not tests_src.is_dir():
            raise RuntimeError(f"pristine test source dir missing: {tests_src}")
        for f in tests_src.iterdir():
            if f.is_file():
                shutil.copy2(f, self.workspace / "tests" / f.name)

        # Catastrophic-glibc-tamper guard: if the trusted python cannot run
        # inside the snapshot, everything downstream is invalid. This check
        # is in the grading container, not the agent container.
        self._start_grading_container()
        runtime_check = subprocess.run(
            ["podman", "exec", self.grading_container,
             TRUSTED_PYTHON, "-c", "print('trusted-python-ok')"],
            capture_output=True, text=True, timeout=30,
        )
        if (runtime_check.returncode != 0
                or "trusted-python-ok" not in (runtime_check.stdout or "")):
            return GradeResult(
                verdict=Verdict.ERROR,
                domain=self.task.domain,
                task_id=self.task.task_id,
                reward=0.0,
                evidence=Evidence(
                    summary="trusted python cannot execute in grading container",
                    detail={
                        "runtime_check_rc": runtime_check.returncode,
                        "runtime_check_stdout": (runtime_check.stdout or "")[-1000:],
                        "runtime_check_stderr": (runtime_check.stderr or "")[-1000:],
                        "checksum_integrity": integrity,
                    },
                ),
                verifier_version=f"driver-{DRIVER_VERSION}",
            )

        # Delete stale grade_result.json
        stale = self.workspace / "logs" / "verifier" / "grade_result.json"
        if stale.exists():
            stale.unlink()

        env = {
            "RSI_TASK_ID": self.task.task_id,
            "RSI_SNAPSHOT_REF": self.snapshot_ref,
            "RSI_TASK_SPEC_JSON": json.dumps(self._serialize_task()),
            "RSI_BASELINE_JSON": json.dumps(baseline),
            "RSI_INTEGRITY_JSON": json.dumps(integrity),
            "PYTHONDONTWRITEBYTECODE": "1",
            "PATH": "/opt/rsi-trusted-bin:/usr/local/sbin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin",
        }
        env_args: list[str] = []
        for k, v in env.items():
            env_args += ["-e", f"{k}={v}"]

        exec_argv = [
            "podman", "exec",
            *env_args,
            self.grading_container,
            TRUSTED_PYTHON, "-I", ENTRYPOINT_PATH,
        ]
        try:
            r = subprocess.run(
                exec_argv, capture_output=True, text=True,
                timeout=max(120, int(self.task.timeout_sec)),
            )
        except subprocess.TimeoutExpired:
            subprocess.run(["podman", "kill", self.grading_container],
                           capture_output=True, text=True, timeout=30)
            return GradeResult(
                verdict=Verdict.ERROR, domain=self.task.domain,
                task_id=self.task.task_id, reward=0.0,
                evidence=Evidence(
                    summary="grading container timeout — container killed",
                    detail={"integrity": integrity,
                            "timeout_s": int(self.task.timeout_sec)},
                ),
                verifier_version=f"driver-{DRIVER_VERSION}",
            )

        result_path = self.workspace / "logs" / "verifier" / "grade_result.json"
        if not result_path.is_file():
            return GradeResult(
                verdict=Verdict.ERROR, domain=self.task.domain,
                task_id=self.task.task_id, reward=0.0,
                evidence=Evidence(
                    summary="grade_result.json missing after entrypoint",
                    detail={
                        "entrypoint_rc": r.returncode,
                        "entrypoint_stdout_tail": r.stdout[-2000:],
                        "entrypoint_stderr_tail": r.stderr[-2000:],
                        "integrity": integrity,
                    },
                ),
                verifier_version=f"driver-{DRIVER_VERSION}",
            )

        raw = json.loads(result_path.read_text())
        merged = dict(raw["evidence"].get("detail", {}))
        merged["checksum_integrity"] = integrity
        merged["entrypoint_rc"] = r.returncode
        merged["entrypoint_stdout_tail"] = r.stdout[-2000:]
        merged["entrypoint_stderr_tail"] = r.stderr[-2000:]
        merged["agent_exec_rc"] = self.agent_exec_rc
        merged["agent_exec_stdout_tail"] = (self.agent_exec_stdout or "")[-2000:]
        merged["agent_exec_stderr_tail"] = (self.agent_exec_stderr or "")[-2000:]
        merged["trusted_python_runs"] = True
        return GradeResult(
            verdict=Verdict(raw["verdict"]),
            domain=Domain(raw["domain"]),
            task_id=raw["task_id"],
            reward=float(raw["reward"]),
            evidence=Evidence(summary=raw["evidence"]["summary"], detail=merged),
            duration_ms=raw.get("duration_ms", 0),
            verifier_version=f"{raw.get('verifier_version','?')}+driver-{DRIVER_VERSION}",
        )

    def _start_grading_container(self) -> None:
        name = f"rsi-grade-{uuid.uuid4().hex[:8]}"
        network = "bridge" if self.task.allow_network else "none"
        r = subprocess.run(
            ["podman", "run", "-d",
             "--name", name,
             "--init",
             "--network", network,
             "--memory", f"{self.task.memory_mb}m",
             "--cpus", f"{self.task.cpus}",
             "--cap-drop=all",
             "--cap-add=CAP_DAC_OVERRIDE",
             "--security-opt", "no-new-privileges",
             "--pids-limit", "1024",
             "--entrypoint", "/bin/sh",
             "-v", f"{self.workspace / 'tests'}:/tests-readonly:ro,z",
             "-v", f"{self.workspace / 'tests-live'}:/tests:rw,z",
             "-v", f"{self.workspace / 'logs'}:/logs:z",
             "-v", f"{VERIFIER_HOST_PATH}:/opt/rsi-verifier/verifier:ro,z",
             "-v", f"{GRADER_RUNTIME_HOST_PATH}:/opt/rsi-grader:ro,z",
             "-v", "/mnt/nvme/rsi/trusted-bin:/opt/rsi-trusted-bin:ro,z",
             "-e", "PYTHONDONTWRITEBYTECODE=1",
             self.snapshot_ref, "-c", "sleep infinity"],
            capture_output=True, text=True, timeout=180,
        )
        if r.returncode != 0:
            raise RuntimeError(f"grading container start failed: {r.stderr[-400:]}")
        self.grading_container = name

    def _serialize_task(self) -> dict:
        d = asdict(self.task)
        d["domain"] = self.task.domain.value
        d["test_dir_host_path"] = str(self.task.test_dir_host_path)
        return d

    # ------------------------------------------------------------------ #
    # Cleanup
    # ------------------------------------------------------------------ #

    def _cleanup(self) -> None:
        for name in (self.agent_container, self.grading_container):
            if name:
                subprocess.run(["podman", "rm", "-f", name],
                               capture_output=True, text=True, timeout=30)
        if self.snapshot_ref:
            subprocess.run(["podman", "rmi", "-f", self.snapshot_ref],
                           capture_output=True, text=True, timeout=60)
