---
# Blocks a source file that grows past the limit. Turn it on after `try small-files --on src`.
path: src
max_size: 400 lines
---
Keep a source file under 400 lines; move one responsibility to a file of its own.
