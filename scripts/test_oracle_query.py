"""Read-only equipment reference check; importing this file makes no requests."""
import asyncio
import sys
from pathlib import Path

if str(Path(__file__).resolve().parents[1]) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.investigate_oracle import main


if __name__ == "__main__":
    asyncio.run(main(reference_only=True))
