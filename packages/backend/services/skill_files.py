"""Directory filters shared by ordinary skill deployment and agent staging."""

DEV_CACHE_DIRS = frozenset({"__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache"})
SKILL_EXCLUDED_DIRS = DEV_CACHE_DIRS | {"tests", "evals"}
