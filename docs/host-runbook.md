# AWS host runbook (observed state)

This records the live host layout and inspection commands. It is not a clean-room installation guide. A reproducible bootstrap and dependency lockfile have not been added yet.

## Host paths

| Path | Purpose |
|---|---|
| `/mnt/nvme/rsi` | RSI checkout and scripts. |
| `/mnt/nvme/venvs/rsi` | Python 3.11 environment used by current RSI scripts. |
| `/mnt/nvme/rsi/trajectories` | Raw task trajectories. |
| `/mnt/nvme/rsi/trajectories_archive` | Current trigger's archive destination. |
| `/mnt/nvme/rsi/datasets` | Formatted training data. |
| `/mnt/nvme/rsi/sandbox_workspaces` | Per-task workspaces mounted into the command sandbox. |
| `/mnt/nvme/rsi/rulebook.jsonl` | RSR output consumed by the agent. |
| `/mnt/nvme/rsi/verifier` | Verifier source mounted read-only into the grader container. |
| `/mnt/nvme/rsi/grader-runtime` | Trusted Python and pytest runtime expected by the verifier driver. |
| `/mnt/nvme/rsi/trusted-bin` | Trusted grading executables mounted read-only into the grader container. |
| `/mnt/nvme/rsi/test_patch.diff` | Local patch required by the standalone repository probe; it is not in this Git repository. |
| `/mnt/nvme/tasks` | Default workspace root used by the separate Podman verifier driver. |
| `/mnt/nvme/models/base_bf16` | Base Hugging Face model used by QLoRA and merge scripts. |
| `/mnt/nvme/models/round0` | Round-0 GGUF and mmproj used by llama.cpp. |
| `/mnt/nvme/models/merged_agent` | Merged Hugging Face output. |

## Services and ports observed on 2026-11-24

| Component | Observed state |
|---|---|
| Valkey | Listening on `127.0.0.1:6379`. |
| llama.cpp `llama-server` | Listening on `127.0.0.1:8000`, serving the Round-0 GGUF in `/mnt/nvme/models/round0`. |
| RSI pipeline | No process observed. |
| Weight trigger | Running in detached screen session `weight_loop`. |
| Qdrant | No listener on ports 6333 or 16333. RAG belongs to the separate repository. |
| Valkey queues | `rsi:tasks` length 0, `rsi:results` length 5 at audit time. |

These are a dated observation; re-check before operating the host.

## Read-only inspection commands

```bash
ss -ltnp | grep -E ':(6379|8000|6333|16333)\b' || true
ps -eo pid,ppid,stat,comm,args | grep -E '(llama-server|rsi_pipeline|weight_loop_trigger|valkey)' | grep -v grep || true
screen -ls
tail -n 100 /mnt/nvme/rsi/rsi_pipeline.log
tail -n 100 /mnt/nvme/rsi/agent_runner.log
tail -n 100 /tmp/weight_loop_trigger.log
/mnt/nvme/venvs/rsi/bin/python3 -c 'import redis; r=redis.Redis(host="127.0.0.1",port=6379,decode_responses=True); print("tasks",r.llen("rsi:tasks"),"results",r.llen("rsi:results"))'
```

Do not print trajectory contents or environment files into logs or tickets. The trajectory files may contain prompts, model reasoning, tool commands, and observations.

## Important: current trigger is not safe to start for production

The current `weight_loop_trigger.py` can start formatting and training when the raw file count reaches 11,094. It does not require independent verification. It is not managed by a checked-in systemd service, does not wait for a graceful pipeline stop, and does not evaluate or promote a candidate into the served GGUF. Do not install it as an unattended service until the gaps in [known-gaps.md](known-gaps.md) are addressed.

The previous README's screen command was:

```bash
screen -dmS weight_loop bash -c '/mnt/nvme/venvs/rsi/bin/python3 /mnt/nvme/rsi/weight_loop_trigger.py > /tmp/weight_loop_trigger.log 2>&1'
```

It is documented for traceability only; it starts the current unsafe trigger.
