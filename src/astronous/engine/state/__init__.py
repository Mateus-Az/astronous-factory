"""One state per request: valid moves only, recovery after a crash, and "merged" confirmed by Git.

`tracker` is the entry point; `transitions`, `executions` and `queue` are pure and can serve another store.
Deciding which move comes next belongs to the flow, not here.
"""
