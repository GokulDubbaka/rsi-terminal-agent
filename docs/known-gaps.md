# Known gaps and implementation order

This list reflects the code recovered from the AWS host and inspected on 2026-11-24. A feature described in older README text is not considered implemented unless the source and runtime show it.

## Blocking gaps

1. **No verified-trajectory record.** Trajectories have only the agent's `completed` or `budget_exceeded` status. The separate verifier returns `PASS` / `FAIL` / `ERROR`, but the agent pipeline does not call it or persist its result.
2. **The 11,094 counter is a file count.** It counts every `*.jsonl` file, including ungraded files. It has no deduplication, batch manifest, content hashes, or durable training-run state.
3. **Task acknowledgement is not crash-safe.** `BLPOP` removes a task before processing. A process crash after pop can lose the task.
4. **Pipeline pause is best-effort.** The trigger runs `pkill -f rsi_pipeline.py` and does not confirm the pipeline drained or stopped before formatting/training.
5. **Training selection is not trustworthy.** The formatter selects `completed`, writes a generic placeholder prompt because the trajectory omitted the original prompt, and overwrites the dataset directly.
6. **No candidate quality gate.** QLoRA uses fixed `max_steps=60`; there is no held-out evaluation against the currently served model, no pass threshold, and no rollback decision.
7. **Merged weights are not served.** The merger writes a Hugging Face directory. The live llama.cpp server uses a Round-0 GGUF. The trigger has no conversion, model-pointer switch, server health check, or rollback.
8. **Failure recovery can repeat a failed job.** The trigger catches a failure, restarts the pipeline anyway, retains the threshold condition, and sleeps for a day before trying again. It has no durable state, attempt limit, or operator alert.
9. **No reproducible deployment setup.** The RSI repository has no dependency lockfile, bootstrap script, or service unit for the trigger and pipeline.
10. **RAG is disconnected.** The RSI runner never calls the RAG repository. The live RAG Qdrant ports were closed during the audit.
11. **The standalone repository probe has external side effects.** `repo_verifier.py` clones a hard-coded GitHub test repository, pushes an `agent-fix-*` branch using the host's Git credentials, and applies a local test patch. It does not open a PR. `/mnt/nvme/rsi/test_patch.diff` is not included in this repository. Do not run it without reviewing the target, credentials, patch, and cleanup behavior.

## Recommended order

### 1. Preserve and version the source

The current GitHub history initially had only the trigger and README. The AWS runner, pipeline, formatter, trainer, merger, verifier, and probes were untracked on the host. This recovery branch includes those code files; runtime data, models, logs, and credentials remain excluded.

### 2. Define and integrate verification

Use an independent task-specific checker. Write its result and verifier version into durable task state. Only `PASS` is eligible for training; `FAIL`, `ERROR`, and missing grades remain ineligible. For tasks with no objective checker, do not count the trajectory.

The existing terminal adapter only checks its configured `test_outputs.py` fixture. Other task classes need their own checker or must remain outside training eligibility.

### 3. Build an immutable 11,094-trajectory batch

Count unique, newly passed trajectory IDs since the last successful update. Freeze a manifest of IDs, hashes, schemas, and verifier versions. Keep the batch after any training or evaluation failure. Archive and reset the count only after the candidate is accepted and promoted.

### 4. Train and evaluate a candidate

Use a versioned configuration and a deterministic formatter that retains the real task prompt. Keep a held-out evaluation set separate from training. Compare the candidate to the currently served model. A failed evaluation must leave the current model serving and the batch available for correction.

### 5. Promote to the real serving format

Convert the accepted candidate to the model format used by the current server, validate it, switch the server through a managed service, health-check it, and retain a rollback pointer to the previous model. A merged BF16 directory alone is not a model update for the current llama.cpp process.

### 6. Make the runtime durable

Replace ad hoc `screen`/`pkill` coordination with one explicit supervisor and durable job state. Use graceful stop/drain, an exclusive run lock, stage-specific timeouts, bounded retry policy, startup checks, and logs/alerts. Add a tested restart and recovery procedure.

## Completion conditions for the weight loop

The loop is not complete until an operator can observe all of the following from one job ID:

- Exactly 11,094 distinct new verifier-passed trajectories were frozen.
- Their input hashes and verifier versions are recorded.
- Formatting and training consumed only that frozen batch.
- Candidate evaluation passed against the current model on held-out checks.
- A validated candidate in the actual serving format became active.
- The server passed a health check and a known-good query.
- The previous model remains available for rollback.
- The batch was archived and its IDs cannot be counted again.
- A failed run resumes or retries without deleting data or silently resetting the count.

No such end-to-end job was observed on the host during the 2026-11-24 audit.
