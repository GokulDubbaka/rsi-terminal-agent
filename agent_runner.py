#!/usr/bin/env python3
"""
RSI Agent Runner - Phase 1a
Production harness loop executing real sandbox tasks via Valkey and llama-server.
"""
import os
import sys
import json
import time
import uuid
import logging
import subprocess
import requests
import redis
from pathlib import Path
from datetime import datetime, timezone

# Configuration
REDIS_HOST = "127.0.0.1"
REDIS_PORT = 6379
MODEL_API = "http://127.0.0.1:8000/v1/chat/completions"
IMAGE = "docker.io/alexgshaw/compile-compcert:20260403"
TRAJECTORY_DIR = Path("/mnt/nvme/rsi/trajectories")
WORKSPACE_DIR = Path("/mnt/nvme/rsi/sandbox_workspaces")

MAX_TURNS = 15
MAX_TOOL_CALLS = 30
WALL_CLOCK_TIMEOUT = 600.0
SANDBOX_TIMEOUT = 120.0

# Setup Logging
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[
        logging.StreamHandler(sys.stdout),
        logging.FileHandler("/mnt/nvme/rsi/agent_runner.log")
    ]
)
logger = logging.getLogger(__name__)

TRAJECTORY_DIR.mkdir(parents=True, exist_ok=True)
WORKSPACE_DIR.mkdir(parents=True, exist_ok=True)

TOOL_SCHEMA = [{
    "type": "function",
    "function": {
        "name": "bash",
        "description": "Execute a bash command in a sandboxed Linux environment.",
        "parameters": {
            "type": "object",
            "properties": {
                "command": {
                    "type": "string",
                    "description": "The exact bash command to execute."
                }
            },
            "required": ["command"]
        }
    }
}]

SYSTEM_PROMPT = """You are an autonomous terminal agent. You solve tasks by running bash commands in a sandbox using the provided 'bash' tool.
After each command, you will receive the stdout, stderr, and exit code. 
Work step-by-step. When the task is complete, output your final answer as normal text and stop using tools."""

def execute_in_sandbox(task_id: str, command: str) -> dict:
    """Executes a command in the restricted podman sandbox."""
    workspace = WORKSPACE_DIR / task_id
    workspace.mkdir(parents=True, exist_ok=True)
    
    # Ensure permissions allow the rootless container to write
    os.chmod(workspace, 0o777)

    podman_cmd = [
        "podman", "run", "--rm",
        "--network", "none",
        "--read-only",
        "--tmpfs", "/tmp:rw,size=512m",
        "--cap-drop", "all",
        "--security-opt", "no-new-privileges",
        "--pids-limit", "100",
        "--memory", "4g",
        "--cpus", "2",
        "-v", f"{workspace}:/workspace:Z",
        "-w", "/workspace",
        IMAGE,
        "/bin/bash", "-c", command
    ]

    start_time = time.time()
    try:
        result = subprocess.run(
            podman_cmd,
            capture_output=True,
            text=True,
            timeout=SANDBOX_TIMEOUT
        )
        return {
            "stdout": result.stdout,
            "stderr": result.stderr,
            "exit_code": result.returncode,
            "duration_ms": int((time.time() - start_time) * 1000)
        }
    except subprocess.TimeoutExpired:
        return {
            "stdout": "",
            "stderr": f"Command timed out after {SANDBOX_TIMEOUT} seconds.",
            "exit_code": -1,
            "duration_ms": int((time.time() - start_time) * 1000)
        }
    except Exception as e:
        return {
            "stdout": "",
            "stderr": f"Sandbox execution error: {str(e)}",
            "exit_code": -1,
            "duration_ms": int((time.time() - start_time) * 1000)
        }

def call_model(messages: list) -> dict:
    """Calls the local llama-server instance."""
    payload = {
        "model": "qwen3.8-27b",
        "messages": messages,
        "tools": TOOL_SCHEMA,
        "temperature": 0.0,
        "max_tokens": 8192
    }
    try:
        response = requests.post(MODEL_API, json=payload, timeout=120)
        response.raise_for_status()
        return response.json()
    except Exception as e:
        logger.error(f"Model API error: {str(e)}")
        return None

def save_trajectory(task_id: str, steps: list, metrics: dict, status: str):
    """Writes the ATIF JSONL trajectory to disk."""
    path = TRAJECTORY_DIR / f"{task_id}.jsonl"
    trajectory = {
        "schema_version": "ATIF-v1.0",
        "session_id": task_id,
        "agent": {"name": "rsi-terminal-agent", "version": "1.0.0"},
        "steps": steps,
        "final_metrics": {
            **metrics,
            "status": status
        }
    }
    with open(path, "w") as f:
        f.write(json.dumps(trajectory) + "\n")
    logger.info(f"Trajectory saved to {path}")
    return str(path)


def get_rulebook_text():
    rulebook_path = Path("/mnt/nvme/rsi/rulebook.jsonl")
    if not rulebook_path.exists(): return ""
    text = "\n\n== LEARNED RUNBOOKS ==\nApply these rules to avoid past mistakes:\n"
    with open(rulebook_path, "r") as f:
        for line in f:
            if line.strip():
                rule = json.loads(line)
                text += f"- {rule['rule_name']}: {rule['lesson']}\n"
    return text


def run_agent_loop(task: dict):
    task_id = task.get("task_id", str(uuid.uuid4()))
    prompt = task.get("prompt", "")
    
    logger.info(f"Starting task {task_id}")
    
    messages = [
        {"role": "system", "content": SYSTEM_PROMPT + get_rulebook_text()},
        {"role": "user", "content": prompt}
    ]
    
    steps = []
    turns = 0
    tool_calls_count = 0
    start_time = time.time()
    
    while turns < MAX_TURNS and tool_calls_count < MAX_TOOL_CALLS:
        # Check wall clock budget
        if time.time() - start_time > WALL_CLOCK_TIMEOUT:
            logger.warning(f"Task {task_id} exceeded wall clock timeout.")
            break
            
        turns += 1
        
        # 1. PLANNING
        response = call_model(messages)
        if not response:
            logger.error(f"Task {task_id} failed due to model error.")
            break
            
        message = response["choices"][0]["message"]
        messages.append(message)
        
        # Check if model wants to use a tool
        tool_calls = message.get("tool_calls", [])
        
        if not tool_calls:
            # DONE - Model provided a final answer
            logger.info(f"Task {task_id} completed in {turns} turns.")
            step = {
                "step": turns,
                "reasoning": message.get("reasoning_content", ""),
                "action": {"tool": "final_answer", "content": message.get("content", "")},
                "observation": None,
                "duration_ms": 0
            }
            steps.append(step)
            break
            
        # 2. EXECUTING (Handle multiple tool calls if the model emits them)
        for tool_call in tool_calls:
            tool_calls_count += 1
            if tool_calls_count > MAX_TOOL_CALLS:
                break
                
            func_name = tool_call["function"]["name"]
            try:
                args = json.loads(tool_call["function"]["arguments"])
                command = args.get("command", "")
            except json.JSONDecodeError:
                command = ""
                logger.error(f"Failed to parse tool arguments: {tool_call['function']['arguments']}")
            
            if func_name == "bash" and command:
                logger.info(f"Executing command: {command[:50]}...")
                obs = execute_in_sandbox(task_id, command)
            else:
                obs = {"stdout": "", "stderr": "Invalid tool or command", "exit_code": -1, "duration_ms": 0}
                
            # Log the step
            step = {
                "step": turns,
                "reasoning": message.get("reasoning_content", ""),
                "action": {"tool": "bash", "command": command},
                "observation": obs,
                "duration_ms": obs["duration_ms"]
            }
            steps.append(step)
            
            # 3. AWAITING_TOOL / REFLECTING
            messages.append({
                "role": "tool",
                "tool_call_id": tool_call["id"],
                "name": func_name,
                "content": f"stdout:\n{obs['stdout']}\n\nstderr:\n{obs['stderr']}\n\nexit_code: {obs['exit_code']}"
            })
            
    # End of loop
    metrics = {
        "turns": turns,
        "tool_calls": tool_calls_count,
        "wall_clock_seconds": round(time.time() - start_time, 2)
    }
    
    status = "completed"
    if turns >= MAX_TURNS or tool_calls_count >= MAX_TOOL_CALLS or (time.time() - start_time) > WALL_CLOCK_TIMEOUT:
        status = "budget_exceeded"
        
    traj_path = save_trajectory(task_id, steps, metrics, status)
    return task_id, status, traj_path

def main():
    logger.info("Starting Agent Runner...")
    r = redis.Redis(host=REDIS_HOST, port=REDIS_PORT, decode_responses=True)
    
    try:
        r.ping()
        logger.info("Connected to Valkey.")
    except Exception as e:
        logger.error(f"Cannot connect to Valkey: {e}")
        sys.exit(1)
        
    while True:
        try:
            # BLPOP blocks until a task is available (timeout 5s to allow KeyboardInterrupt)
            item = r.blpop("rsi:tasks", timeout=5)
            if not item:
                continue
                
            task = json.loads(item[1])
            logger.info(f"Pulled task: {task.get('task_id')}")
            
            task_id, status, traj_path = run_agent_loop(task)
            
            # Push result back to queue
            result_payload = {
                "task_id": task_id,
                "status": status,
                "trajectory_path": traj_path
            }
            r.lpush("rsi:results", json.dumps(result_payload))
            logger.info(f"Pushed result for {task_id}")
            
        except KeyboardInterrupt:
            logger.info("Shutting down Agent Runner.")
            break
        except Exception as e:
            logger.error(f"Unexpected error in main loop: {e}")
            time.sleep(2)

if __name__ == "__main__":
    main()
