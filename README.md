# RSI Terminal Agent

This repository contains the code recovered from the RSI working directory on the AWS GPU host, plus the trigger daemon committed earlier. It describes a terminal agent, a task queue, a sandbox, trajectory logging, a verifier, and a QLoRA weight loop.

## Current status

**This is a recovery and integration baseline. It is not an end-to-end production system yet.** Several scripts work as individual components, but the live host and code do not currently connect them into a verified self-improvement loop.

As audited on 2026-11-24:

- The model server and Valkey were listening on loopback ports 8000 and 6379.
- The weight trigger was running in a detached `screen` session.
- The RSI task pipeline was not running.
- The Qdrant ports checked for the separate RAG project were not listening.
- `/mnt/nvme/rsi/trajectories/` contained 11 one-record files: 8 with `final_metrics.status="completed"` and 3 with `"budget_exceeded"`.
- None of those records contained a verifier result. `completed` is written by the agent loop and is not independent proof that the task succeeded.
- The existing verifier package was not called by `agent_runner.py` or `rsi_pipeline.py`.
- The current trigger counts `*.jsonl` files, not new verifier-passed trajectories.
- QLoRA artifacts existed, but the running `llama-server` still loaded the older Round-0 GGUF model. The weight loop does not convert and promote its merged model into the served model.

Do not treat the current threshold daemon as a safe automatic training service. Read [Known gaps](docs/known-gaps.md) before running any weight update.

## What this repository owns

This repository owns the RSI task runner and its weight-update code. The separate [`apt-world-model-rag`](https://github.com/GokulDubbaka/apt-world-model-rag) repository owns corpus processing and RAG. This RSI code currently calls the local model server and Valkey; it does **not** call a RAG retrieval API.

RAG corpus membership does not imply fine-tuning eligibility. The two data paths must remain separate:

```text
Reference material ──> RAG ingestion and retrieval
Agent tasks ──> trajectories ──> independent verification ──> training eligibility
```

## System flow in the checked-in code

```mermaid
flowchart LR
    Q[Valkey rsi:tasks] --> P[rsi_pipeline.py]
    P --> A[agent_runner.py]
    A --> L[llama-server on 127.0.0.1:8000]
    A --> S[Podman command sandbox]
    A --> T[trajectories/*.jsonl]
    P --> R[rsr_engine.py]
    R --> B[rulebook.jsonl]
    W[weight_loop_trigger.py] --> F[format_training_data.py]
    F --> D[datasets/train.jsonl]
    D --> TQ[train_qlora.py]
    TQ --> M[merge_adapter.py]
    M --> C[models/merged_agent]
    V[verifier package] -. not wired to agent pipeline .-> T
    C -. no conversion or promotion step .-> L
```

The dashed links are missing integrations, not implemented behavior.

## Repository map

| Path | Purpose | Current integration status |
|---|---|---|
| `agent_runner.py` | Calls the model, executes bash commands in Podman, records task steps, and writes one JSON object to a trajectory file. | Used by `rsi_pipeline.py`; currently marks a run `completed` without an independent grade. |
| `rsi_pipeline.py` | Pops tasks from Valkey, runs the agent, pushes task results, and invokes RSR for `completed` runs. | Script exists. It was not running during the 2026-11-24 audit. |
| `rsr_engine.py` | Asks the model to extract a reusable rule from a trajectory and appends it to the rulebook. | Called by `rsi_pipeline.py` for `completed` runs, not verifier-passed runs. |
| `weight_loop_trigger.py` | Polls the trajectory directory and launches formatting, QLoRA, merge, archive, and pipeline restart commands at threshold. | Counts files; does not count verified trajectories. See [Known gaps](docs/known-gaps.md). |
| `format_training_data.py` | Converts trajectory steps into ChatML-like `messages` records. | Selects `status="completed"`; substitutes a generic prompt because the trajectory writer does not save the original prompt. |
| `train_qlora.py` | Loads the local base model in 4-bit and runs TRL `SFTTrainer`. | Fixed 60 training steps; no candidate evaluation or promotion. |
| `merge_adapter.py` | Merges the LoRA adapter into the base model and writes a Hugging Face model directory. | Does not convert to GGUF or update the running server. |
| `verifier/contract/types.py` | Defines `TaskSpec`, `Evidence`, `GradeResult`, and `PASS` / `FAIL` / `ERROR`. | Contract exists, but current agent flow does not call it. |
| `verifier/drivers/podman_driver.py` | Runs an agent container snapshot and isolated grading container. | Separate verifier path; requires host test fixtures and grader runtime documented in the code. Not wired to the current agent loop. |
| `verifier/adapters/terminal.py` | Runs the terminal verifier's pytest fixture and maps its result to a verdict. | Specialized to the configured `test_outputs.py` fixture; not a general verifier for every queued task. |
| `verifier/drivers/entrypoint.py` | Loads a task spec from the grading container environment and writes `grade_result.json`. | Used by the verifier driver, not by `rsi_pipeline.py`. |
| `repo_verifier.py` | Standalone repository task probe. | Not called by the pipeline. If run, it clones a hard-coded GitHub test repository, pushes an agent branch, and then applies `/mnt/nvme/rsi/test_patch.diff`; it does not open a PR. The patch file is not included here. |
| `swarm_verifier.py` | Standalone multiple-tool-call probe. | Manual standalone script; not a training eligibility verifier. |
| `long_horizon_verifier.py` | Standalone persistent-state probe. | Manual standalone script; not called by the pipeline. |
| `test_refusal.py` | Manual local model refusal probe. | Not a quality gate for weight promotion. |
| `heretic_config.toml` | Local Heretic configuration pointing at the merged model directory. | Configuration only; the current trigger does not run Heretic. |
| `.gitignore` | Excludes models, environments, trajectories, datasets, logs, JSONL, databases, and GGUF files. | Keep large/runtime artifacts out of Git. |

## Runtime paths on the AWS host

Paths below are hard-coded in the recovered scripts. They are not yet centralized in a configuration file.

| Path | Contents |
|---|---|
| `/mnt/nvme/rsi/` | RSI code checkout and runtime root. |
| `/mnt/nvme/rsi/trajectories/` | Raw one-task trajectory JSONL files. |
| `/mnt/nvme/rsi/trajectories_archive/` | Destination used by the current trigger after a successful script sequence. |
| `/mnt/nvme/rsi/datasets/train.jsonl` | Formatted SFT dataset written by `format_training_data.py`. |
| `/mnt/nvme/rsi/rulebook.jsonl` | Rules written by `rsr_engine.py` and read into the agent system prompt. |
| `/mnt/nvme/rsi/lora_adapter/` | QLoRA adapter and trainer checkpoints. |
| `/mnt/nvme/models/base_bf16/` | Hugging Face base checkpoint used by the training and merge scripts. |
| `/mnt/nvme/models/merged_agent/` | BF16 merged model output from `merge_adapter.py`. |
| `/mnt/nvme/models/round0/` | Round-0 GGUF and mmproj used by the currently running llama.cpp server. |
| `/mnt/nvme/rsi/rsi_pipeline.log` | RSI pipeline log. |
| `/mnt/nvme/rsi/agent_runner.log` | Agent runner log. |
| `/mnt/nvme/rsi/sandbox_workspaces/` | Per-task workspaces mounted into the command sandbox. |
| `/mnt/nvme/tasks/` | Default per-run workspace root used by the separate Podman verifier driver. |
| `/mnt/nvme/rsi/verifier/` | Host-mounted verifier source expected by the Podman verifier driver. |
| `/mnt/nvme/rsi/grader-runtime/` | Read-only grader runtime expected by the Podman verifier driver. |
| `/mnt/nvme/rsi/trusted-bin/` | Trusted grader executables expected by the verifier driver. |
| `/mnt/nvme/rsi/test_patch.diff` | Test patch path used by the standalone repository verifier. |
| `/tmp/weight_loop_trigger.log` | Trigger output when started with the runbook's screen command. |

The live host used the RSI Python environment at `/mnt/nvme/venvs/rsi`. Its observed versions included Python 3.11, torch 2.15.0, transformers 5.23.0, TRL 1.18.0, PEFT 0.21.3, bitsandbytes 0.50.2, datasets 5.2.0, and accelerate 1.16.0. **There is no checked-in dependency lockfile yet.** These observed versions are not a reproducible installation recipe.

## Read these documents next

0. [System design v1.0 (review draft)](docs/system-design-v1.0.md) — architecture, decisions, and evidence still needed before sealing.

1. [Architecture and data flow](docs/architecture.md)
2. [Trajectory and verifier contracts](docs/data-contracts.md)
3. [Live host runbook](docs/host-runbook.md)
4. [Known gaps and required work](docs/known-gaps.md)

The runbook describes observed paths and safe inspection commands. It explicitly marks commands that can start the current unsafe training trigger.
