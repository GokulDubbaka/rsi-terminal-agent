# Task, trajectory, verification, and training data

This document distinguishes fields present in the current code from the verification and batch contract still to be implemented.

## Incoming task

`rsi_pipeline.py` expects a JSON object from Valkey list `rsi:tasks`. `agent_runner.py` reads:

| Field | Use |
|---|---|
| `task_id` | Identifies the task and forms workspace and trajectory filenames. If absent, the runner generates a UUID. |
| `prompt` | User task text sent to the model. |

The current code does not validate the complete task schema or persist a trusted task definition for later grading.

## Current trajectory record

`agent_runner.py` writes one JSON object followed by a newline to `trajectories/<task_id>.jsonl`:

| Field | Current contents |
|---|---|
| `schema_version` | Literal `ATIF-v1.0`. |
| `session_id` | The task ID. |
| `agent` | Agent name and version. |
| `steps` | Model reasoning, tool action, observation, and duration for each step. |
| `final_metrics.turns` | Number of model turns. |
| `final_metrics.tool_calls` | Number of bash tool calls. |
| `final_metrics.wall_clock_seconds` | Elapsed wall-clock time. |
| `final_metrics.status` | `completed` or `budget_exceeded` in the current runner. |

The original task prompt is not included in this record. That prevents a training formatter from reconstructing the actual task from the trajectory alone.

## What “verified” means today

**It is not recorded today.** The 2026-11-24 audit found zero trajectory records with a verification or grade field. The current `completed` status means the runner reached its default exit status; it is not a verifier result.

The verifier package separately defines `GradeResult.verdict` as:

- `PASS`: the configured checker passed.
- `FAIL`: the configured checker ran and the task did not pass.
- `ERROR`: the checker could not reliably grade the task.

No current pipeline code writes these results into trajectories or uses them for training eligibility. The existing terminal checker also requires a matching task fixture; a task with no independent checker cannot receive a trustworthy `PASS` from this package.

## Recommended batch rule (not yet implemented)

The proposed rule for the 11,094 threshold is:

1. A trusted task definition selects an independent verifier and its version.
2. The verifier returns a result for the same task ID after the agent stops.
3. Only a unique trajectory with a recorded verifier `PASS` is eligible.
4. `FAIL`, `ERROR`, missing grade, duplicate IDs, and unvalidated tasks do not count.
5. Count only eligible trajectory IDs not assigned to an earlier successful weight update.
6. At 11,094 new eligible IDs, freeze their IDs and content hashes into an immutable training batch.
7. Reset the new-trajectory count only after candidate training, evaluation, promotion, and batch archival all succeed. On failure, preserve the batch for retry.

This rule must be implemented in durable state and connected to the task runner before the threshold is described as “11,094 verified trajectories.”

## Current training record

`format_training_data.py` writes JSONL records with a `messages` array containing system, user, assistant, and tool messages. It currently:

- selects trajectories whose `final_metrics.status` is `completed`;
- substitutes the same generic user prompt for every trajectory;
- uses generated tool-call IDs;
- overwrites `/mnt/nvme/rsi/datasets/train.jsonl` directly;
- does not include a trusted verifier result, source hash, or trajectory ID in the output row.

The trainer currently uses `max_steps=60`; this is not the 11,094 trajectory threshold and is not sized from the dataset.
