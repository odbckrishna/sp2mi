"""pytest entry: uv run pytest"""
import runpy
from pathlib import Path


def test_end_to_end():
    runpy.run_path(str(Path(__file__).with_name("test_e2e.py")), run_name="__main__")
