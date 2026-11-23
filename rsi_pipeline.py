#!/usr/bin/env python3
import os
import sys
import json
import time
import logging
import redis
from pathlib import Path

sys.path.insert(0, "/mnt/nvme/rsi")
from agent_runner import run_agent_loop
from rsr_engine import process_trajectory

REDIS_HOST = "127.0.0.1"
REDIS_PORT = 6379
TRAJECTORY_DIR = Path("/mnt/nvme/rsi/trajectories")

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[
        logging.StreamHandler(sys.stdout),
        logging.FileHandler("/mnt/nvme/rsi/rsi_pipeline.log")
    ]
)
logger = logging.getLogger(__name__)

def main():
    logger.info("Starting RSI Pipeline...")
    r = redis.Redis(host=REDIS_HOST, port=REDIS_PORT, decode_responses=True)
    
    while True:
        try:
            item = r.blpop("rsi:tasks", timeout=5)
            if not item:
                continue
                
            task = json.loads(item[1])
            logger.info(f"Pulled task: {task.get('task_id')}")
            
            task_id, status, traj_path = run_agent_loop(task)
            
            result_payload = {
                "task_id": task_id,
                "status": status,
                "trajectory_path": traj_path
            }
            r.lpush("rsi:results", json.dumps(result_payload))
            
            if status == "completed":
                logger.info(f"Task {task_id} successful. Triggering RSR...")
                traj_file = TRAJECTORY_DIR / f"{task_id}.jsonl"
                if traj_file.exists():
                    process_trajectory(traj_file)
            else:
                logger.warning(f"Task {task_id} failed (status: {status}). Skipping RSR.")
                
        except KeyboardInterrupt:
            logger.info("Shutting down.")
            break
        except Exception as e:
            # Catch Redis timeouts and any other unexpected errors so the loop never dies
            if "Timeout" not in str(e) and "Socket" not in str(e):
                logger.error(f"Pipeline Error: {e}")
            time.sleep(1)

if __name__ == "__main__":
    main()
