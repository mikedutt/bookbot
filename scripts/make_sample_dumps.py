"""Write tiny sample dumps (invented numbers) for trying the pipeline.
  python scripts/make_sample_dumps.py sample_data
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bookbot.sample import main  # noqa: E402

if __name__ == "__main__":
    paths = main(sys.argv[1] if len(sys.argv) > 1 else "sample_data")
    print("wrote", ", ".join(paths.values()))
