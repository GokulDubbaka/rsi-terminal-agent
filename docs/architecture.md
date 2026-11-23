# Architecture and data flow

## Scope

The RSI repository runs terminal tasks and contains code intended for later weight updates. It is not the RAG service. The RAG repository is separate, and there is no RAG client call in this repository today.

## Current task path

1. A producer places a JSON task on the Valkey list `rsi:tasks`.
2. `rsi_pipeline.py` removes one task with `BLPOP` and calls `run_agent_loop`.
3. `agent_runner.py` sends messages and bash tool definitions to `http://127.0.0.1:8000/v1/chat/completions`.
4. Each bash action runs in a Podman container using the configured image. The host workspace is mounted at `/workspace`; the container has no network, is read-only except temporary storage and the workspace, and has CPU, memory, PID, and timeout limits.
5. The agent writes a JSONL trajectory to `/mnt/nvme/rsi/trajectories/<task_id>.jsonl` and returns a task status.
6. The pipeline pushes a result to `rsi:results`. When the status string equals `completed`, it calls `rsr_engine.py` on the trajectory.
7. The RSR engine asks the same model server to write a reusable rule and appends it to `rulebook.jsonl`. The agent reads the rulebook into its system prompt on later tasks.

### Current trust boundary

`final_metrics.status="completed"` is assigned by the agent loop. It does not mean an independent verifier passed the task. The pipeline currently treats this string as sufficient for RSR. No grade is stored in the trajectory.

## Current weight path

`weight_loop_trigger.py` polls `/mnt/nvme/rsi/trajectories/*.jsonl`. At 11,094 files it:

1. Sends a best-effort `pkill -f rsi_pipeline.py`.
2. Runs `format_training_data.py`.
3. Runs `train_qlora.py`.
4. Runs `merge_adapter.py`.
5. Moves every JSONL file from the trajectory directory into a timestamped archive directory.
6. Starts `rsi_pipeline.py` through `screen`, then sleeps for one day.

These steps are current code behavior, not an approved production design. The counter is a file count, not a verified-trajectory count. The current process does not freeze an immutable batch, wait for a clean pipeline shutdown, grade a candidate model, convert the merged model to the serving format, switch the model server, or verify rollback. See [Known gaps](known-gaps.md).

## Verifier code path

The `verifier` package defines a separate grading contract:

- `TaskSpec` carries a canonical task description, test fixture path, resource limits, and network policy.
- `PodmanDriver` runs a container snapshot and then an isolated grading container.
- `TerminalVerifier` runs the configured `test_outputs.py` fixture and returns `PASS`, `FAIL`, or `ERROR`.
- `entrypoint.py` writes `grade_result.json` inside the grader workspace.

This is not connected to `agent_runner.py` or `rsi_pipeline.py`. The current agent container lifecycle also differs from the verifier driver's snapshot lifecycle. The terminal adapter expects task-specific test fixtures and a grader runtime at paths documented in its source. It is not a general verifier for arbitrary tasks.

## RAG boundary

The current RSI code does not call Qdrant or another retrieval API. The separate RAG repository has historical data scripts, but its live Qdrant service was not listening during the 2026-11-24 audit. A new developer should not infer that this RSI agent is using the RAG corpus because both repositories exist.
