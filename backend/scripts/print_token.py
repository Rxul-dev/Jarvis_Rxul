"""Print (and create on first run) the Jarvis bearer token.

Usage::

    python -m backend.scripts.print_token
"""

from __future__ import annotations

from ..core.security import get_or_create_auth_token


def main() -> int:
    print(get_or_create_auth_token())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
