#!/usr/bin/env python3
import os
import sys
import json
import time
import uuid
import subprocess
import logging
from pathlib import Path

sys.path.insert(0, "/mnt/nvme/rsi")
import agent_runner
from agent_runner import run_agent_loop

WORKSPACE_DIR = Path("/mnt/nvme/rsi/sandbox_workspaces")
TEST_PATCH_PATH = Path("/mnt/nvme/rsi/test_patch.diff")
REPO_URL = "https://github.com/GokulDubbaka/rsi-repo-test.git"

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger(__name__)

def run_git(cmd: list, cwd: Path) -> str:
    result = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True)
    if result.returncode != 0:
        logger.error(f"Git error: {result.stderr}")
    return result.stdout.strip()

def execute_repo_task(task_id: str, prompt: str) -> str:
    workspace = WORKSPACE_DIR / task_id
    if workspace.exists():
        subprocess.run(["sudo", "rm", "-rf", str(workspace)])
    workspace.mkdir(parents=True)
    
    logger.info(f"Cloning repo into {workspace}...")
    subprocess.run(["git", "clone", REPO_URL, str(workspace)], check=True)
    
    # We must give the agent a python environment to test its code.
    agent_prompt = f"{prompt}\n\nNote: You are in a git repository at /workspace. Edit the files directly. Do not try to use git commands."
    
    logger.info("Starting agent execution...")
    task = {"task_id": task_id, "prompt": agent_prompt}
    
    # Temporarily override the sandbox image to one with python
    agent_runner.IMAGE = "docker.io/library/python:3.11-slim"
    
    agent_task_id, status, traj_path = run_agent_loop(task)
    
    if status != "completed":
        logger.warning(f"Agent failed to complete task: {status}")
        return status
        
    branch_name = f"agent-fix-{task_id}"
    logger.info(f"Pushing agent changes to branch {branch_name}...")
    
    # Make sure git can read the files created by the podman container (root)
    subprocess.run(["sudo", "chown", "-R", "ec2-user:ec2-user", str(workspace)])
    
    run_git(["git", "checkout", "-B", branch_name], cwd=workspace)
    run_git(["git", "add", "."], cwd=workspace)
    run_git(["git", "commit", "-m", "Agent fix"], cwd=workspace)
    run_git(["git", "push", "-u", "origin", branch_name], cwd=workspace)
    
    logger.info("Applying hidden test patch and verifying...")
    run_git(["git", "apply", str(TEST_PATCH_PATH)], cwd=workspace)
    
    # Run the test inside a fresh podman container
    test_cmd = [
        "podman", "run", "--rm", "--network", "none",
        "-v", f"{workspace}:/workspace:Z",
        "-w", "/workspace",
        "docker.io/library/python:3.11-slim",
        "python", "-m", "unittest", "test_calculator.py"
    ]
    
    test_result = subprocess.run(test_cmd, capture_output=True, text=True)
    
    print("\n" + "="*40)
    print("VERIFIER RESULTS")
    print("="*40)
    print(test_result.stdout)
    print(test_result.stderr)
    
    if test_result.returncode == 0:
        logger.info("✅ TESTS PASSED. The agent successfully fixed the bug.")
        return "success"
    else:
        logger.error("❌ TESTS FAILED. The agent's code did not pass.")
        return "failed"

if __name__ == "__main__":
    if len(sys.argv) < 3:
        print("Usage: repo_verifier.py <task_id> <prompt>")
        sys.exit(1)
    execute_repo_task(sys.argv[1], sys.argv[2])
