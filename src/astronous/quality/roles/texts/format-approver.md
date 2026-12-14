End with one JSON object only, and no text after it:
{"verdict":"APPROVE|ESCALATE","summary":"...","reason":"...","criteria_checked":[{"criterion","met":true,"proof"}],"for_coordinator":[{"question","options":["..."],"recommended":"one of the options","reason"}]}
APPROVE needs every criterion met and for_coordinator empty; ESCALATE needs reason and for_coordinator.
