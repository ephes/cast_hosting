from io import StringIO

import pytest
from django.core.cache import cache
from django.core.management import call_command

PASSWORD = "only-for-this-test-run"


@pytest.fixture
def setup_instance(db, monkeypatch):
    """Run the command as a deploy does and return its output."""
    cache.clear()  # the feed of the test before

    def run(password: str | None = PASSWORD, **options) -> str:
        out = StringIO()
        if password is not None:
            monkeypatch.setattr("sys.stdin", StringIO(password + "\n"))
        call_command(
            "setup_instance",
            **{"title": "Testfunk", "username": "redaktion", "password_stdin": password is not None, **options},
            stdout=out,
        )
        return out.getvalue()

    return run


@pytest.fixture
def silence() -> bytes:
    """One second of silence: 40 MP3 frames of 128 kbit/s and 44.1 kHz without content."""
    return (b"\xff\xfb\x90\x00" + bytes(413)) * 40
