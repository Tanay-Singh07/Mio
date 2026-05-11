"""Secure API key management using OS-level encrypted storage (Windows Credential Manager)."""

from __future__ import annotations

import argparse
import sys
from dataclasses import dataclass
from typing import Final

import keyring

SERVICE_NAME: Final[str] = "mio-assistant"

# Key definitions: (keyring_key, display_name, required)
KEY_DEFINITIONS: Final[list[tuple[str, str, bool]]] = [
    ("groq_api_key", "Groq API Key", True),
    ("news_api_key", "News API Key", False),
    ("nvidia_api_key", "NVIDIA API Key", False),
]


@dataclass(frozen=True)
class SecureConfig:
    """CRUD operations for OS keychain secrets with setup wizard."""

    service: str = SERVICE_NAME

    def get_secret(self, key: str) -> str | None:
        """Retrieve a secret from the OS keychain. Returns None if not found."""
        return keyring.get_password(self.service, key)

    def set_secret(self, key: str, value: str) -> None:
        """Store a secret in the OS keychain."""
        keyring.set_password(self.service, key, value)

    def delete_secret(self, key: str) -> None:
        """Remove a secret from the OS keychain."""
        try:
            keyring.delete_password(self.service, key)
        except keyring.errors.PasswordDeleteError:
            pass  # Already absent

    def list_keys(self) -> list[tuple[str, str, bool]]:
        """Return (key_name, display_name, is_stored) for every configured key."""
        return [
            (key, display, self.get_secret(key) is not None)
            for key, display, _required in KEY_DEFINITIONS
        ]

    def setup_wizard(self) -> None:
        """Interactive first-run prompt for required and optional keys."""
        print("\n" + "=" * 50)
        print("       MIO ASSISTANT - KEY SETUP WIZARD")
        print("=" * 50)

        for key, display, required in KEY_DEFINITIONS:
            existing = self.get_secret(key)
            tag = "[REQUIRED]" if required else "[OPTIONAL]"

            if existing:
                print(f"\n{tag} {display}: already stored.")
                answer = input("  Overwrite? (y/N): ").strip().lower()
                if answer != "y":
                    continue

            value = input(f"\n{tag} Enter your {display} (or press Enter to skip): ").strip()
            if value:
                self.set_secret(key, value)
                print(f"  Stored {display} securely.")
            elif required:
                print(f"  WARNING: {display} is required. Mio may not work without it.")

        print("\nSetup complete!")

    def get_missing_required_keys(self) -> list[str]:
        """Return a list of display names for missing required keys."""
        return [
            display
            for key, display, required in KEY_DEFINITIONS
            if required and self.get_secret(key) is None
        ]

    def ensure_keys(self) -> None:
        """Auto-trigger the setup wizard if any required key is missing."""
        missing = self.get_missing_required_keys()
        if missing:
            print(f"\nMissing required keys: {', '.join(missing)}")
            self.setup_wizard()


def _print_status(config: SecureConfig) -> None:
    """Print the storage status of all keys."""
    print("\n" + "=" * 50)
    print("       MIO ASSISTANT - KEY STATUS")
    print("=" * 50)
    for key, display, stored in config.list_keys():
        icon = "stored" if stored else "MISSING"
        print(f"  {'[OK]' if stored else '[!!]'} {display}: {icon}")
    print("=" * 50)


def get_secret(key: str) -> str | None:
    """Module-level helper for callers that only need to read one secret."""
    return SecureConfig().get_secret(key)


def main() -> None:
    parser = argparse.ArgumentParser(description="Mio Assistant - Secure Key Manager")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--setup", action="store_true", help="Run the setup wizard")
    group.add_argument("--status", action="store_true", help="Show key status")
    group.add_argument("--delete", metavar="KEY", help="Delete a stored key")
    args = parser.parse_args()

    config = SecureConfig()

    if args.setup:
        config.setup_wizard()
    elif args.status:
        _print_status(config)
    elif args.delete:
        config.delete_secret(args.delete)
        print(f"Deleted '{args.delete}' from keychain (if it existed).")


if __name__ == "__main__":
    main()
