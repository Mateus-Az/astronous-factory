# Security

Report a vulnerability through [private reporting](https://github.com/Mateus-Az/astronous-factory/security/advisories/new). Do not open
a public issue. Include the version, the steps to reproduce and the impact.

## What to protect

- **Credentials** belong to the provider's own tool. The factory stores profile names, never tokens.
- **The coordinator API** listens on `127.0.0.1` and requires a shared secret. Reach it from another machine through a tunnel.
- **Agent output and request text are untrusted.** They are passed as argument lists, never through a shell.
- **An agent runs with the rights of its user.** Give each machine a dedicated user and only the repositories it needs.
