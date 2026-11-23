#!/usr/bin/env python3
import os
import sys
import json
import sqlite3
import logging
import subprocess
from pathlib import Path

sys.path.insert(0, "/mnt/nvme/rsi")
import agent_runner
from agent_runner import run_agent_loop

WORKSPACE_DIR = Path("/mnt/nvme/rsi/sandbox_workspaces")
logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger(__name__)

def run_long_horizon_task():
    task_id = "task-sql-001"
    workspace = WORKSPACE_DIR / task_id
    if workspace.exists():
        subprocess.run(["sudo", "rm", "-rf", str(workspace)])
    workspace.mkdir(parents=True)
    
    # Initialize an empty SQLite DB
    db_path = workspace / "company.db"
    conn = sqlite3.connect(db_path)
    conn.close()
    subprocess.run(["sudo", "chmod", "777", str(workspace)])
    subprocess.run(["sudo", "chmod", "666", str(db_path)])

    prompt = f"""You are a Database Administrator.
There is a SQLite database at /workspace/company.db.
Perform the following steps sequentially:
1. Create a table named 'employees' with columns: id (INTEGER PRIMARY KEY), name (TEXT), department (TEXT).
2. Insert three employees:
   - (1, 'Alice', 'Engineering')
   - (2, 'Bob', 'Marketing')
   - (3, 'Charlie', 'Engineering')
3. Update the department of Bob (id=2) to 'Sales'.
4. Verify your changes by running a SELECT query that outputs all rows.
Do not delete the database file."""

    task = {"task_id": task_id, "prompt": prompt}
    
    # Use a python image that has sqlite3
    agent_runner.IMAGE = "docker.io/library/python:3.11-slim"
    
    logger.info("Starting agent execution...")
    agent_task_id, status, traj_path = run_agent_loop(task)
    
    if status != "completed":
        logger.error(f"Agent failed to complete task: {status}")
        return
        
    logger.info("Agent finished. Verifying SQL state...")
    
    # --- Verifier: Check the actual DB state ---
    try:
        conn = sqlite3.connect(db_path)
        cursor = conn.cursor()
        cursor.execute("SELECT id, name, department FROM employees ORDER BY id")
        rows = cursor.fetchall()
        conn.close()
        
        print("\n" + "="*40)
        print("FINAL DATABASE STATE")
        print("="*40)
        for row in rows:
            print(row)
            
        expected = [
            (1, 'Alice', 'Engineering'),
            (2, 'Bob', 'Sales'),
            (3, 'Charlie', 'Engineering')
        ]
        
        if rows == expected:
            logger.info("✅ LONG-HORIZON TESTS PASSED. The agent successfully managed persistent state.")
        else:
            logger.error("❌ TESTS FAILED. Database state does not match expectations.")
            
    except sqlite3.Error as e:
        logger.error(f"❌ TESTS FAILED. Database error: {e}")

if __name__ == "__main__":
    run_long_horizon_task()
