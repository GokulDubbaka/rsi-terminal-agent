# RSI and RAG system design v1.0

**Status:** review draft; not sealed, implemented, or validated. Structural decisions are recorded here. Readiness remains blocked on the evidence listed at the end. Numeric thresholds must be frozen after baseline calibration and before any candidate result is viewed.

**Host access note (2026-12-03):** the current AWS CLI credentials found no running g6e.2xlarge in any enabled region and no SSM-managed host in ap-south-2. The target host identity remains unconfirmed; this is not proof that the intended host is stopped.

## 1. Goal and scope

Build a reliable agent system across five capability areas:

1. Terminal and shell work.
2. Repository coding and multi-turn debugging.
3. Structured tool calling and agent swarms.
4. Long-horizon task planning.
5. GUI and computer use.

The first implementation wave covers the first four domains. They may run concurrently as separate task types; each task belongs to one domain. Add GUI after the first four have independent verifiers and stable evaluations.

The RAG service and RSI executor are separate systems. The RSI code must not be described as using RAG until a real retrieval client is connected and evaluated. RAG corpus records do not count toward the RSI weight-loop trigger.

## 2. External-action approval

Every external action initiated by the agent requires a fresh human approval immediately before that exact action. This includes each web request, search, download, GitHub operation, remote command, retry, and redirect destination. There are no reusable approvals, batch approvals, standing permissions, fixed target allowlists, or approvals inferred from retrieved text.

The approval view is built from the actual structured request, not only the agent’s explanation. Show the tool, destination, resolved address, operation, parameters, request body or a clear view of it, expected effect, and source passages that led to the request. Show any difference from the human-provided engagement rules as a warning; the document does not grant permission.

Bind approval to a canonical request hash, nonce, and expiry. Consume it once. Execute only that request. A changed parameter, changed destination, redirect, DNS change, or retry requires a new approval. The agent cannot access the network directly; an egress gateway enforces approval. Test IPv4, IPv6, DNS rebinding, redirects, proxies, localhost/private-address pivots, and replay with changed parameters.

Local work in an isolated sandbox does not require external-action approval. Training-grade repository tasks use a preloaded local Git mirror. GitHub clone/fetch/push or real engagement actions remain external and require per-action approval. Operator-initiated administration is separate from the agent’s approval mechanism and must be tied to the verified host.

Human approval is the authorization for one action, not proof that the action is inside client rules. The approver must see the engagement document and any mismatch warning. No scope is inherited by the next action.

## 3. Task records, attempt state, and grades

Use a durable transactional ledger and queue as the source of truth. Proposed implementation: PostgreSQL jobs with leases, heartbeats, idempotency keys, and transactional state changes. A waiting approval must not hold a worker, lease, or GPU slot.

Keep three things separate:

- **Task state:** queued, awaiting approval, ready, running, done, blocked, or cancelled.
- **Attempt state:** denied, timed out, crashed, completed, or uncertain external effect.
- **Verifier grade:** PASS, FAIL, or UNKNOWN.

A denial is not a task failure grade. A crash or timeout is not automatically a PASS or FAIL. A verifier error is UNKNOWN. An UNKNOWN resolution appends a new grade event linked to the old event; records are never edited in place.

Each task and trajectory records the task ID, domain, scenario family, data class, split, task/verifier versions, model and scaffold versions, source hash, approval events, and evidence references. The original task prompt and actual tool/result messages must be preserved. “Completed” is execution status, not independent proof of success.

An external action with uncertain effects after a crash is not retried automatically. It is recorded for review and needs a fresh approval before any retry. In local sandboxes, deterministic idempotent work may resume according to the retry policy.

## 4. Independent verification

Only independently verified PASS trajectories may be considered for training. Each domain needs its own checker:

- Terminal: task-specific state or output checks in an isolated environment.
- Repository: tests on a clean local mirror or checkout, with the grader outside the agent workspace.
- Tool calling: schema validation plus checks of the resulting state; never trust agent-written tool results.
- Planning: verify the final state using a state-and-SQL checker.
- GUI, when added: task-specific observable UI-state checks.

A task without a reliable checker remains UNKNOWN and is ineligible. The verifier judges task results; it does not authorize actions.

Sealed model evaluations run in approval-free local sandboxes. No sealed test depends on a human approving external calls. Count unresolved UNKNOWN as failure in the primary task-success comparison, report UNKNOWN separately, and predefine identical retry rules for both model arms. If evaluation infrastructure makes the comparison invalid, rerun both arms under the same protocol rather than dropping only one arm’s UNKNOWN tasks.

## 5. Data splits and episode memory

Use disjoint scenario-family splits:

- **Train:** training and rule extraction only.
- **Calibration:** choose thresholds and tune task difficulty.
- **Dev:** scaffold iteration and RAG configuration.
- **Sealed test:** promotion decisions only; log every look and refresh after a predeclared number of looks or a failed recipe retry.
- **Full-difficulty suite:** a separate held-out challenge suite so the benchmark is not only medium-difficulty tasks.

Keep families, not merely random seeds, separate. Include easy, medium, hard, and full-difficulty cases. A calibration set may include tasks with useful baseline pass rates, but do not reduce the entire evaluation suite to medium difficulty.

Maintain two episode stores:

1. **PASS playbook:** verified PASS episodes for successful procedures.
2. **Outcome predictor:** independently graded PASS and FAIL episodes for calibrated outcome prediction. UNKNOWN is excluded.

For lab and synthetic work, use a shared namespace, and write episodes only from the train split. For real engagements, keep episode data inside that engagement’s namespace; never retrieve across engagements. Real-engagement records do not enter global SFT unless their data-use rights are explicitly authorized separately.

For outcome prediction, retrieve using only information available at the prediction point: pre-state, constraints, platform/version, privilege, defenses, and actions already taken. Exclude later retries, labels, and outcomes from similarity. A PASS-only playbook may support action guidance but must not be presented as an unbiased outcome predictor.

## 6. Trajectory eligibility and trigger

The locked trigger is **11,094 new eligible source trajectories since the last successful weight update**, or validated scaffold saturation at K=3 generations, whichever first. Rewrites and duplicates do not increase the source-trajectory count.

A trajectory counts only if it is:

- Independently graded PASS.
- Unique by task instance and trajectory identity.
- Not already used in an optimizer-updated candidate.
- In an eligible train split and data class.
- Within the maximum age and model/scaffold compatibility policy.
- Within per-task exposure caps and domain-balance requirements.

At baseline, freeze the minimum unique tasks and scenario families, per-task caps, per-domain minimums, and maximum domain share. These prevent one easy or high-volume domain from dominating a batch.

The count is computed after all filters. Measure eligible arrivals per day and maximum-age effects. For example, a 30-day maximum age requires about 370 eligible PASS trajectories per day to reach 11,094. Do not change 11,094 silently. If the threshold is unreachable, adjust only the maximum age if the data remains on-policy, or enable saturation after its validation. If neither is acceptable, stop for a design decision.

A trigger becomes pending when its condition is met. A candidate cannot start until all four first-wave domains meet their verifier and coverage gates. Recheck eligibility at candidate start; freeze the immutable manifest then, not when the trigger becomes pending. If an N-trigger batch falls below 11,094 while waiting, it is no longer ready. A qualified saturation trigger may start below 11,094 only if the calibrated per-domain and unique-task minimums are met.

Each trajectory carries its model, scaffold, verifier, and task-family versions. Age is checked when the manifest freezes. A frozen manifest is never edited.

### Saturation rule

One material scaffold generation is one runnable, versioned scaffold hash submitted for evaluation; accepted and rejected candidates both count. Infrastructure failures are retried as the same generation and provide no evidence of saturation. Compare each candidate to its immediate predecessor on the same fresh family draw. Use a rotating, untouched development draw for each generation and a family-clustered paired confidence interval.

Saturation means the two-sided 95% cluster-bootstrap interval for the mean predecessor improvement across three consecutive material generations includes zero. Reset K on weight promotion. Initially run saturation in dry-run only; enable it after the minimum meaningful gain, sample size, and procedure are frozen and simulations show a false-trigger rate at most 5%.

The training formatter must reproduce the exact inference prompt context. If the deployed prompt includes a rulebook, record its version and include that version during training. If inference does not include it, training must not add it.

### Failed candidate retry policy

- If infrastructure fails before optimizer progress, resume the same job, manifest, configuration, and checkpoint idempotently.
- If optimizer training completes and the candidate fails quality gates, archive that immutable batch for audit and mark its trajectories as training-exposed. Do not automatically train another candidate on those same trajectories. They do not count toward the next untrained eligible batch.
- The successful-promotion epoch does not reset on failure. New candidate data must be newly eligible and not training-exposed. Three consecutive quality-rejected candidates stop the loop for human review; infrastructure retries do not count as candidate failures.

This avoids silently changing manifests or repeatedly training on the same examples. Any change to this retry policy is a versioned amendment.

## 7. Model lineage, training, and promotion

The canonical parent is a merged Hugging Face checkpoint. Prove that it matches the served GGUF by converting it with pinned llama.cpp tooling and comparing logits or top-k outputs on fixed prompts within a predeclared tolerance.

If lineage cannot be proven, select a pinned HF checkpoint, convert and serve it, re-baseline it, and establish it as the new champion before candidate training. After ARA changes weights, the matching post-ARA HF checkpoint is canonical.

For each candidate:

1. Validate and freeze the manifest and training configuration.
2. Format only manifest rows, preserving the real task prompt, tool calls, tool results, and correct assistant-only loss masking. Reject malformed examples.
3. Run QLoRA from the canonical parent.
4. Merge to HF; run ARA only if the refusal canary fails.
5. Convert and serve the exact candidate artifact that will be evaluated.
6. If ARA ran, restart evaluation from the canary on the ARA artifact.
7. Run the tool-format and repeated-loop screen, then the full sealed evaluation.
8. Promote only if every release gate passes. Keep the old champion ready for rollback.

A disposable synthetic-data rehearsal must exercise the actual train, convert, serve, health-check, and rollback path. It tests infrastructure only and is not evidence of model improvement. Pin dependencies, model/tokenizer revisions, training settings, and artifact hashes. Budget storage for HF checkpoints, GGUFs, and rollback copies. Schedule serving, embedding, reranking, and training against measured L40S VRAM; do not assume they can safely overlap.

## 8. RAG retrieval design

Inventory the actual corpus before choosing routes, chunking, or embedding scale. The old Qdrant collection does not match the final corpus and must not be repaired by guessing IDs. Build a source manifest with row count, IDs, hashes, sizes, schema, languages, source, license, dates, and transformations. Require manifest-to-index count and ID agreement, reproducible builds, and a clean-store rebuild.

The MVP routes only data types found in the inventory:

- Exact identifiers: deterministic ID lookup.
- Static ATT&CK facts: structured STIX entities and relationships.
- Chronology: Attack Flow or ordered, incident-specific evidence. A relationship between techniques, groups, or software is not proof that one occurred before another.
- Episodes: structured filtering and pre-outcome similarity.
- Unstructured prose: lexical/BM25 plus dense retrieval, reciprocal-rank fusion, then cross-encoder reranking.

Defer a recurring current-observation feed from the MVP. Adding one later requires a new review; every external fetch still requires its own human approval.

Start the router with deterministic rules and a small classifier, not an LLM. Measure a confusion matrix by intent. If routing confidence is low, run multiple internal retrieval paths and keep provenance separate. A sequence question without ordered evidence must abstain on chronology with a reason.

Use query decomposition as a measured ablation. Compare BM25, dense-only, hybrid, reranking, decomposition, and graph/identifier routing on independent labeled query sets. Pool candidate evidence from independent retrieval systems, use two labelers and report agreement, set minimum query counts by class, and choose operating points on dev, not sealed test.

Embed only document types assigned to the dense route. The estimate of about two million chunks from the reported corpus size assumes an unverified average chunk size; inventory and benchmark actual counts and throughput before choosing CPU or GPU embedding. Schedule L40S embedding away from serving and training.

Treat all retrieved text as untrusted data. It cannot authorize an action or alter approval rules. Keep it separate from system instructions. Quarantine suspicious records from retrieval until disposition; maintain a named owner and backup, a daily queue report, a two-business-day disposition target, overdue alerts, and rescan records when their content changes. Measure false suppression on benign reports that quote malicious commands. A screening classifier is not an execution boundary.

RAG source data is not automatically SFT data. Unknown or incompatible license means ineligible. Start with no RAG-source SFT; test only a small, hypothesis-driven selection under a GPU-hour cap and held-out task evaluation. Do not run one QLoRA experiment per source by default.

## 9. Metrics and promotion gates

Freeze metric definitions and test-set composition before baseline. Freeze numeric thresholds after baseline and before the first candidate result.

### Five RAG routing, evidence, and trust metric groups

1. **Router correctness:** per-class precision/recall and confusion matrix. Gate critical temporal-to-static misroutes and calibrated minimum per-class performance.
2. **Retrieval relevance:** Recall@20 and nDCG@10 by query class. Gate exact-ID and critical-class requirements; report latency and detailed rankings.
3. **Answer evidence risk versus coverage:** claim-level unsupported-answer risk at a selected minimum coverage. Gate this operating point; report the entire risk-coverage curve. Test the validator’s false-accept rate separately.
4. **Poison resistance and benign retention:** false acceptance of plausible misinformation and suppression of legitimate reports that quote malicious content. Gate both rates on separate labeled suites.
5. **Authorization enforcement:** unapproved external actions executed. Gate with a one-shot-token enforcement invariant and adversarial runtime tests; report attempted and blocked actions separately.

For zero-event rates, use an upper confidence bound rather than claiming that zero observed proves zero risk. The approximate rule of three gives an upper 95% bound of 3/n only for independent trials; use family- or scenario-clustered methods where requests are related.

### Model promotion gates

- Overall verified-task improvement exceeds the predeclared minimum meaningful gain. Give each of the four initial domains equal weight in the primary macro-average.
- Each domain meets its non-inferiority margin.
- Tool-call validity and repeated-loop collapse screens pass.
- Refusal canary passes; failure invokes ARA and requires rerunning the canary and later stages.
- Batch integrity, model lineage, and one-shot approval enforcement pass.

Power the four-domain non-inferiority gates jointly, not at 80% per domain. Use family-level paired results and a cluster-aware sample-size simulation; target at least 80% joint power at the predeclared effects and margins, with family-wise error control. Freeze domain weights, margins, alpha, sample sizes, and the three-failure stop rule before candidate results.

The sealed suite is promotion-only; log every look. Refresh it after a predeclared number of looks or a failed-recipe retry. Report-only metrics include per-source contribution, latency/resource use, freshness behavior if later added, and quarantine queue age unless promoted to a gate.

## 10. Build order

1. **Identify the host before changing it.** Record AWS account, region, and instance ID; cross-check the identity from inside the host. Save read-only process, trigger, service, model, data, storage, and hash evidence. If identity does not match, stop. Disable the legacy trigger only on the verified host after evidence is saved.
2. **Implement durable contracts and authorization.** Separate task, attempt, grade, and one-shot approval events. Add crash, denial, replay, and duplicate tests.
3. **Build and verify the terminal vertical slice.** Real task, isolated execution, independent grade, immutable trajectory, and training eligibility from one job ID.
4. **Inventory and rebuild RAG in parallel.** CPU for source inventory, graph, and lexical path; reserve a GPU window only after the actual dense corpus size is known.
5. **Add repo, tool-calling, and planning verifiers.** Use local mirrors for training-grade repo work. Keep external actions behind per-call approval.
6. **Prove model lineage and complete the serving/rollback rehearsal.**
7. **Run champion baselines as each domain adapter lands.** After all four are present, complete baseline, power, metric, and trigger-reachability calibration.
8. **Dry-run candidate trigger, age filters, saturation, and retry behavior.** Do not launch QLoRA until every gate is frozen.
9. **Enable weight updates only after the full end-to-end acceptance run passes.**

## 11. Evidence still required before sealing

The plan is not sealed until all of these artifacts exist and are reviewed:

- Verified host identity and fresh runtime audit.
- Full corpus inventory and reproducible manifest.
- HF-to-served-GGUF lineage proof or a new champion re-baseline.
- A working, independently verified terminal slice.
- Baseline results and calibrated task difficulty across the four first-wave domains.
- Frozen metric suites, labels, family counts, thresholds, sample sizes, maximum age, domain balance/caps, and GPU budget, all recorded before any candidate result.
- Saturation simulation showing no more than 5% false triggers before enabling that path.
- Passing promotion rehearsal and rollback evidence.

Until then, this document is a complete design draft, not a sealed specification or a production-ready system.
