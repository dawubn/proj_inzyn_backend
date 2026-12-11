"""Test account credentials shared by the benchmarks that call the backend."""

from __future__ import annotations

import getpass
import os


def get_credentials() -> tuple[str | None, str | None, str | None]:
    """(access token, email, password) from the environment, or asked interactively."""

    token = os.environ.get("TEST_ACCESS_TOKEN")

    if token:
        return token, None, None

    email = os.environ.get("TEST_EMAIL")
    password = os.environ.get("TEST_PASSWORD")

    if not email:
        email = input("Test account email: ").strip()

    if password is None:
        password = getpass.getpass("Test account password: ")

    if not email or not password:
        raise ValueError("Test account credentials are required.")

    return None, email, password
