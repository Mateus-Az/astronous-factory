End with one JSON object only, and no text after it:
{"verdict":"READY|BLOCKED","summary":"...","criteria_met":[{"criterion","evidence"}],"test_proofs":[{"target","test","result"}],"risks":["..."],"questions":[{"question","options":["..."],"recommended":"one of the options","reason","blocker":"access|license|spending|deletion|environment|owned_file"}],"contested":[{"finding","proof"}]}
READY needs criteria_met; BLOCKED needs questions, each with its `blocker`. `contested` is optional.
