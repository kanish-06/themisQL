"""Allow ``python -m themis_seed``."""

from .cli import main

if __name__ == "__main__":
    raise SystemExit(main())
