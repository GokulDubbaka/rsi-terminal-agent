#!/usr/bin/env python3
import os
import json
import uuid
import logging
from pathlib import Path

TRAJECTORY_DIR = Path("/mnt/nvme/rsi/trajectories")
DATASET_DIR = Path("/mnt/nvme/rsi/datasets")
DATASET_DIR.mkdir(parents=True, exist_ok=True)
OUTPUT_FILE = DATASET_DIR / "train.jsonl"

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger(__name__)

SYSTEM_PROMPT = "You are an autonomous terminal agent. You solve tasks by running bash commands in a sandbox using the provided 'bash' tool."

def format_trajectory(traj: dict) -> dict:
    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": traj.get("prompt", "Unknown task")}
    ]
    
    for step in traj.get("steps", []):
        action = step.get("action", {})
        
        if action.get("tool") == "bash":
            call_id = f"call_{uuid.uuid4().hex[:8]}"
            
            # Note: arguments must be a DICTIONARY, not a JSON string
            messages.append({
                "role": "assistant",
                "content": step.get("reasoning", ""),
                "tool_calls": [{
                    "id": call_id,
                    "type": "function",
                    "function": {
                        "name": "bash",
                        "arguments": {"command": action.get("command", "")}
                    }
                }]
            })
            
            obs = step.get("observation", {})
            tool_output = f"stdout:\n{obs.get('stdout', '')}\n\nstderr:\n{obs.get('stderr', '')}\n\nexit_code: {obs.get('exit_code', -1)}"
            
            messages.append({
                "role": "tool",
                "tool_call_id": call_id,
                "content": tool_output
            })
            
        elif action.get("tool") == "final_answer":
            messages.append({
                "role": "assistant",
                "content": action.get("content", "")
            })
            
    return {"messages": messages}

def main():
    logger.info("Scanning for trajectories...")
    count = 0
    with open(OUTPUT_FILE, "w") as out_f:
        for filepath in TRAJECTORY_DIR.glob("*.jsonl"):
            with open(filepath, "r") as f:
                for line in f:
                    if not line.strip(): continue
                    traj = json.loads(line)
                    
                    if traj.get("final_metrics", {}).get("status") == "completed":
                        traj["prompt"] = "Solve the task as demonstrated in the trajectory." 
                        
                        formatted = format_trajectory(traj)
                        out_f.write(json.dumps(formatted) + "\n")
                        count += 1
                        
    logger.info(f"✅ Successfully formatted {count} trajectories into {OUTPUT_FILE}")

if __name__ == "__main__":
    main()
