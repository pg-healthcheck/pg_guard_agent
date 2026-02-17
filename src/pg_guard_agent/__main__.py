"""Entry point for running pg-guard-agent as a module.

This allows the agent to be run with:
    python -m pg_guard_agent

This is equivalent to running the `pg-guard-agent` console script
installed by pip/poetry.
"""

from pg_guard_agent.main import main

if __name__ == "__main__":
    main()
