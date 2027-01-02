"""Backfill entities, surprises, impact scores and predictions of analyzed articles.

Runs scripts/backfill_all_agents.py without quality, content and fact checks.
"""

import argparse
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PROJECT_ROOT))

from scripts import backfill_all_agents


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--batch-size', type=int, default=100, help='Batch size (default: 100)')
    args = parser.parse_args(argv)
    backfill_all_agents.main([
        '--skip-quality', '--skip-content', '--skip-facts', '--batch-size', str(args.batch_size),
    ])


if __name__ == "__main__":
    main()
