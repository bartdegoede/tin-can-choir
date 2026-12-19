"""Allow `python3 -m choir` to run the same command line as `choir`."""

import sys

from choir.cli import main

if __name__ == "__main__":
    sys.exit(main())
