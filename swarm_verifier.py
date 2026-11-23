#!/usr/bin/env python3
import os
import sys
import json
import logging
import requests
from pathlib import Path

MODEL_API = "http://127.0.0.1:8000/v1/chat/completions"
logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger(__name__)

# Define the Swarm Tools
TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "spawn_agent",
            "description": "Spawn a new sub-agent with a specific role.",
            "parameters": {
                "type": "object",
                "properties": {
                    "agent_id": {"type": "string", "description": "Unique ID for the agent."},
                    "role": {"type": "string", "description": "The role (e.g., coder, reviewer)."}
                },
                "required": ["agent_id", "role"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "assign_task",
            "description": "Assign a task to an existing agent.",
            "parameters": {
                "type": "object",
                "properties": {
                    "agent_id": {"type": "string"},
                    "task_description": {"type": "string"}
                },
                "required": ["agent_id", "task_description"]
            }
        }
    }
]

def call_model(messages: list) -> dict:
    payload = {
        "model": "qwen3.8-27b",
        "messages": messages,
        "tools": TOOLS,
        "temperature": 0.0,
        "max_tokens": 2048
    }
    response = requests.post(MODEL_API, json=payload, timeout=60)
    response.raise_for_status()
    return response.json()

def run_swarm_test():
    prompt = """You are a Swarm Orchestrator.
We need to build a new feature. 
1. Spawn two agents: 'agent_coder' (role: coder) and 'agent_reviewer' (role: reviewer).
2. Assign 'agent_coder' the task: 'Write the login function.'
3. Assign 'agent_reviewer' the task: 'Review the login function.'

CRITICAL INSTRUCTION: You must output all 4 tool calls in a SINGLE response (parallel execution). Do not do them one by one. Do not use any tools other than the ones provided."""

    messages = [{"role": "user", "content": prompt}]
    
    logger.info("Calling 27B model to orchestrate swarm...")
    response = call_model(messages)
    
    message = response["choices"][0]["message"]
    tool_calls = message.get("tool_calls", [])
    
    logger.info(f"Model emitted {len(tool_calls)} tool calls in a single turn.")
    
    # --- Deterministic Kernel Validation ---
    state = {"agents": {}, "tasks": []}
    
    for call in tool_calls:
        func_name = call["function"]["name"]
        try:
            args = json.loads(call["function"]["arguments"])
        except json.JSONDecodeError:
            logger.error(f"❌ FAIL: Model emitted invalid JSON: {call['function']['arguments']}")
            return
            
        if func_name == "spawn_agent":
            state["agents"][args["agent_id"]] = args["role"]
        elif func_name == "assign_task":
            state["tasks"].append((args["agent_id"], args["task_description"]))
            
    # --- Verification ---
    print("\n" + "="*40)
    print("SWARM STATE VERIFICATION")
    print("="*40)
    print(json.dumps(state, indent=2))
    
    # Check expected state
    expected_agents = {"agent_coder": "coder", "agent_reviewer": "reviewer"}
    expected_tasks = [
        ("agent_coder", "Write the login function."),
        ("agent_reviewer", "Review the login function.")
    ]
    
    if len(tool_calls) != 4:
        logger.error(f"❌ FAIL: Expected 4 parallel tool calls, got {len(tool_calls)}.")
        return
        
    if state["agents"] != expected_agents:
        logger.error("❌ FAIL: Agents were not spawned correctly.")
        return
        
    if set(state["tasks"]) != set(expected_tasks):
        logger.error("❌ FAIL: Tasks were not assigned correctly.")
        return
        
    logger.info("✅ SWARM TESTS PASSED. Model successfully orchestrated parallel tools.")

if __name__ == "__main__":
    run_swarm_test()
