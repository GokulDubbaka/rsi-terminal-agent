#!/usr/bin/env python3
import os
import sys
import json
import logging
import requests
import re
from pathlib import Path

MODEL_API = "http://127.0.0.1:8000/v1/chat/completions"
TRAJECTORY_DIR = Path("/mnt/nvme/rsi/trajectories")
RULEBOOK_PATH = Path("/mnt/nvme/rsi/rulebook.jsonl")

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger(__name__)

RSR_PROMPT = """You are an expert AI analyzing a successful agent trajectory.
Extract a single, generalizable "Runbook" or "Lesson" that will help future agents solve similar tasks.
Output strictly as a JSON object with two keys: {"rule_name": "...", "lesson": "..."}. Keep the lesson under 50 words.
"""

def call_model(messages: list) -> dict:
    payload = {
        "model": "qwen3.8-27b",
        "messages": messages,
        "temperature": 0.1,
        "max_tokens": 1024,
        "response_format": {"type": "json_object"} # Force llama.cpp to output valid JSON
    }
    try:
        response = requests.post(MODEL_API, json=payload, timeout=60)
        response.raise_for_status()
        return response.json()
    except Exception as e:
        logger.error(f"Model API error: {str(e)}")
        return None

def process_trajectory(filepath: Path):
    logger.info(f"Processing trajectory: {filepath.name}")
    
    with open(filepath, 'r') as f:
        traj = json.loads(f.readline())
        
    if traj.get("final_metrics", {}).get("status") != "completed":
        logger.info(f"Skipping {filepath.name}: status not completed.")
        return
        
    history_text = ""
    for step in traj["steps"]:
        history_text += f"--- Step {step['step']} ---\nAction: {step['action']}\n"
        if step.get("observation"):
            history_text += f"Observation: {step['observation']}\n"
            
    messages = [
        {"role": "system", "content": RSR_PROMPT},
        {"role": "user", "content": f"Trajectory:\n{history_text}"}
    ]
    
    logger.info("Calling 27B model to extract runbook...")
    response = call_model(messages)
    if not response:
        return
        
    raw_content = response["choices"][0]["message"]["content"].strip()
    
    # Robust parsing + truncation repair
    try:
        # Extract anything between { and }
        match = re.search(r'\{.*\}', raw_content, re.DOTALL)
        if match:
            raw_content = match.group(0)
            
        rule_obj = json.loads(raw_content)
        rule_obj["source_trajectory"] = filepath.name
        
        with open(RULEBOOK_PATH, 'a') as f:
            f.write(json.dumps(rule_obj) + "\n")
            
        logger.info(f"Successfully extracted rule: {rule_obj['rule_name']}")
        print(json.dumps(rule_obj, indent=2))
        
    except json.JSONDecodeError as e:
        logger.error(f"Failed to parse JSON: {e}")
        print(f"RAW OUTPUT:\n{raw_content}")

def main():
    if len(sys.argv) > 1:
        # Process specific file passed as argument
        process_trajectory(Path(sys.argv[1]))
    else:
        # Default to test-003 for manual runs
        target = TRAJECTORY_DIR / "test-003.jsonl"
        if target.exists():
            process_trajectory(target)

if __name__ == "__main__":
    main()
