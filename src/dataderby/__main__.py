"""Allow ``python -m dataderby`` to run the local CLI."""

from dataderby.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
