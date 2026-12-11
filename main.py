"""Root entrypoint shim for the isolated BTC 1M worker.

Supports Railway's Railpack/Procfile path as well as the dedicated Dockerfile.
"""
from pathlib import Path
import runpy
import sys

worker_dir = Path(__file__).resolve().parent / "turtle_only"
sys.path.insert(0, str(worker_dir))
runpy.run_path(str(worker_dir / "main.py"), run_name="__main__")
