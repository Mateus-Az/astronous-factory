"""Decides from a file name alone whether the file must never be versioned. Pure."""

from astronous.safety.secrets_gate.settings import NamePolicy


class SensitiveNames:
    def __init__(self, policy: NamePolicy) -> None:
        self._policy = policy

    def is_sensitive(self, path: str) -> bool:
        """True for a credential file, a backup of one included; false for a template such as `.env.example`."""
        name = self._policy.backup_suffix.sub("", path.replace("\\", "/"))
        if any(template.search(name) for template in self._policy.templates):
            return False
        return any(pattern.search(name) for pattern in self._policy.sensitive)
