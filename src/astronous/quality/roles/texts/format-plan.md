End with one JSON object only, and no text after it:
{"verdict":"SPLIT|WHOLE","summary":"up to 3 sentences","slices":[{"key":"s1","title":"...","text":"...","areas":["path"],"risk":"low|medium|high","surfaces":["..."],"estimate_minutes":30,"expected_files":4,"criteria":["..."],"after":["key of another slice"]}]}
SPLIT needs at least two slices; WHOLE has none. A program checks the limits of a slice that the factory gives you and refuses the whole plan when one is passed.
