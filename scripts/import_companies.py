from __future__ import annotations

import argparse
from pathlib import Path
import sys

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.company_registry import merge_companies_into_registry, parse_uploaded_company_file


def main() -> int:
    parser = argparse.ArgumentParser(description="Import/merge external company career pages (up to 5k+) into config/companies_india.csv")
    parser.add_argument("input_file", help="Path to CSV or JSON containing 'name' and 'career_url' columns.")
    args = parser.parse_args()

    rows = parse_uploaded_company_file(args.input_file)
    added, total = merge_companies_into_registry(rows)
    print(f"Imported {added} new companies. Total companies in India registry: {total}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
