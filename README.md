# Recursive Self-Improving Terminal Agent (RSI)

## 1. Project Overview
This repository contains the production infrastructure for an autonomous, Recursive Self-Improving (RSI) terminal agent. Built on the Qwen3.8-27B architecture, the system runs real bash commands in a secure sandbox, extracts generalizable rules from its successes/failures, and dynamically injects those rules back into its prompt (Scaffold Loop). It also includes a full pipeline for QLoRA fine-tuning and abliteration (Weight Loop).

## 2. Infrastructure & Prerequisites
- Hardware: AWS g6e.2xlarge (1x NVIDIA L40S 48GB VRAM, 8 vCPU, 64GB RAM).
- Storage: A dedicated 500GB EBS gp3 volume mounted at /mnt/nvme. (WARNING: Do NOT use EC2 instance store. It is ephemeral and will wipe your data on stop/start).
- OS: Amazon Linux 2023 (RHEL 9 compatible).
- Inference Engine: llama.cpp (custom built with FastMTP patch for Qwen3.8).
- Task Queue: Valkey 8.1.10 (Redis-compatible) running on host systemd.
- Sandbox: Podman 5.8.5 (rootless).

## 3. System Architecture
1. Valkey Queue (127.0.0.1:6379): Holds tasks (rsi:tasks) and results (rsi:results).
2. llama-server (127.0.0.1:8000): Serves the uncensored Qwen3.8-27B GGUF model via OpenAI-compatible API.
3. Podman Sandbox: Executes bash commands with --network none, --read-only, --cap-drop=all, and strict memory/CPU limits.
4. RSI Pipeline (rsi_pipeline.py): The master orchestrator. Pops a task, runs the agent, saves the trajectory, and triggers the RSR (Recursive Self-Rewrite) engine.

## 4. Core Workflows

### A. The Scaffold Loop (Self-Improvement)
1. agent_runner.py pulls a task and prompts the model.
2. The model outputs a bash tool call.
3. agent_runner.py executes it in the Podman sandbox.
4. The observation (stdout/stderr) is fed back to the model.
5. Upon completion, the trajectory is saved to /mnt/nvme/rsi/trajectories/*.jsonl.
6. rsr_engine.py reads the trajectory, asks the model to extract a generalizable rule, and appends it to rulebook.jsonl.
7. On the next task, agent_runner.py injects the rulebook into the System Prompt.

### B. The Weight Loop (Offline Training)
1. format_training_data.py converts successful trajectories into ChatML format.
2. train_qlora.py fine-tunes the base Qwen/Qwen3.8-27B model using 4-bit QLoRA.
3. merge_adapter.py merges the LoRA weights back into a 51GB BF16 model.
4. (Experimental) Heretic ARA is applied to restore zero-refusal behavior.

## 5. File & Directory Map

### Core Execution
- agent_runner.py: The state machine. Handles model API calls, sandbox execution, and ATIF JSONL logging.
- rsi_pipeline.py: The daemon. Runs the BLPOP loop from Valkey and chains the Agent with the RSR Engine.
- rsr_engine.py: Extracts rules from trajectories and writes to rulebook.jsonl.

### Verifiers (Phase 3)
- repo_verifier.py: SWE-bench style. Clones a GitHub repo, lets the agent edit it, pushes a PR branch, and applies hidden test patches.
- swarm_verifier.py: Tests the model's ability to emit multiple parallel JSON tool calls (Agent Swarms).
- long_horizon_verifier.py: Tests persistent state by having the agent manipulate a SQLite database.

### Training & Weight Surgery
- train_qlora.py: 4-bit QLoRA training script (PEFT/TRL).
- merge_adapter.py: Merges LoRA adapter into base BF16 weights.
- format_training_data.py: Converts ATIF JSONL into Hugging Face ChatML format.

### Data Paths (on /mnt/nvme)
- /mnt/nvme/rsi/trajectories/: Raw execution logs.
- /mnt/nvme/rsi/rulebook.jsonl: Extracted self-improvement rules.
- /mnt/nvme/rsi/datasets/: Formatted training data.
- /mnt/nvme/rsi/docs/deviations.md: MUST READ. Architectural decisions and incident log.
- /mnt/nvme/models/: Holds GGUF (inference), base_bf16, and merged_agent.

## 6. Infrastructure War Stories & Gotchas (Read Before Editing)
1. EBS vs. Instance Store: We lost 24 hours of work because /mnt/nvme was originally mapped to instance store. Always verify lsblk MODEL column before partitioning.
2. SELinux: Valkey on RHEL 9 requires strict SELinux contexts. If Valkey fails to start with "Permission denied", check /var/log/audit/audit.log.
3. Podman Mounts: When mounting workspaces into the sandbox, use :Z (private unshared label) to prevent SELinux permission errors.
4. Subuid Corruption: Running restorecon -RF on a directory mounted into a rootless container will change file ownership to the subuid range. Always chown -R ec2-user:ec2-user after relabeling.
5. Heretic KL Divergence: Do not select a Heretic trial with a KL divergence > 1.0. It will output gibberish. We trained on only 6 trajectories, which causes severe safety drift; we need 11,094 trajectories for a clean abliteration.

## 7. System Operations
To start the pipeline:
screen -dmS rsi_pipeline bash -c '/mnt/nvme/venvs/rsi/bin/python3 /mnt/nvme/rsi/rsi_pipeline.py > /tmp/rsi_pipeline.log 2>&1'

To check queue status:
/mnt/nvme/venvs/rsi/bin/python3 -c 'import redis; print("Tasks:", redis.Redis(decode_responses=True).llen("rsi:tasks"))'

To monitor live log:
tail -f /mnt/nvme/rsi/rsi_pipeline.log

## 8. Commit History Outline
- Initial commit: Infrastructure, Phase 0.
- feat(core): Agent runner, Sandbox, Valkey integration.
- feat(rsi): RSR engine, rulebook injection, RSI pipeline.
- feat(verifiers): Repo, Swarm, and Long-Horizon verifiers.
- feat(weights): QLoRA, merge, and Heretic scripts.
- docs(readme): Comprehensive KT guide.
