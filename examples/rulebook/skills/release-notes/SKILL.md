---
name: release-notes
description: Write the release notes of a version from its commits.
stage: build
---
1. List the commits since the last version: `git log --format=%s LAST_TAG..HEAD > subjects.txt`.
2. Group them with the script `group.py`, given `subjects.txt`. It prints one section for each kind of commit.
3. Rewrite each line for somebody who uses the product: what changed for them, not which file changed.
4. Leave out a change that nobody outside the project can notice.

`example.md` shows the tone.
