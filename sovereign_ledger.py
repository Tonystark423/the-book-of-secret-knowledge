"""Entry-point shim: allows `python sovereign_ledger.py <args>`."""
import sys
from sovereign_ledger.cli import main

if __name__ == "__main__":
    sys.exit(main())
