#!/usr/bin/env python3
import os
import time
import subprocess
import logging
from pathlib import Path

TRAJECTORY_DIR = Path("/mnt/nvme/rsi/trajectories")
ARCHIVE_DIR = Path("/mnt/nvme/rsi/trajectories_archive")
DATASET_PATH = Path("/mnt/nvme/rsi/datasets/train.jsonl")
TRIGGER_THRESHOLD = 11094

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger(__name__)

def run_weight_loop():
    logger.info("🚀 Trigger threshold reached. Starting Weight Loop.")
    
    # 1. Format Data
    logger.info("Formatting trajectories...")
    subprocess.run(["/mnt/nvme/venvs/rsi/bin/python3", "/mnt/nvme/rsi/format_training_data.py"], check=True)
    
    # 2. Train QLoRA
    logger.info("Starting QLoRA training...")
    subprocess.run(["/mnt/nvme/venvs/rsi/bin/python3", "/mnt/nvme/rsi/train_qlora.py"], check=True)
    
    # 3. Merge Weights
    logger.info("Merging adapter...")
    subprocess.run(["/mnt/nvme/venvs/rsi/bin/python3", "/mnt/nvme/rsi/merge_adapter.py"], check=True)
    
    # 4. Archive old trajectories to reset the counter
    logger.info("Archiving old trajectories...")
    timestamp = time.strftime("%Y%m%d_%H%M%S")
    archive_path = ARCHIVE_DIR / timestamp
    archive_path.mkdir(parents=True, exist_ok=True)
    
    for f in TRAJECTORY_DIR.glob("*.jsonl"):
        f.rename(archive_path / f.name)
        
    logger.info("✅ Weight Loop complete. Trajectory counter reset to 0.")

def main():
    logger.info("Starting Weight Loop Trigger Daemon...")
    ARCHIVE_DIR.mkdir(parents=True, exist_ok=True)
    
    while True:
        # Count current trajectories
        count = len(list(TRAJECTORY_DIR.glob("*.jsonl")))
        
        if count >= TRIGGER_THRESHOLD:
            logger.info(f"Current count: {count}. Threshold reached.")
            
            # Pause the scaffold loop to free VRAM (optional but recommended)
            logger.info("Pausing RSI Pipeline...")
            subprocess.run(["pkill", "-f", "rsi_pipeline.py"])
            
            try:
                run_weight_loop()
            except Exception as e:
                logger.error(f"Weight Loop failed: {e}")
                
            # Restart the scaffold loop
            logger.info("Resuming RSI Pipeline...")
            subprocess.Popen(
                ["screen", "-dmS", "rsi_pipeline", "bash", "-c", 
                 "/mnt/nvme/venvs/rsi/bin/python3 /mnt/nvme/rsi/rsi_pipeline.py > /tmp/rsi_pipeline_stdout.log 2>&1"]
            )
            
            # Sleep for a day to let the new pipeline start before checking again
            time.sleep(86400) 
        else:
            # Log status every hour
            if int(time.time()) % 3600 == 0:
                logger.info(f"Current trajectories: {count}/{TRIGGER_THRESHOLD}")
            time.sleep(60)

if __name__ == "__main__":
    main()
