import base64
import json
import time

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from django.contrib.auth import get_user_model

KEY = Ed25519PrivateKey.generate()


def encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


def token(key: Ed25519PrivateKey = KEY, **changes) -> str:
    now = int(time.time())
    claims = {
        "aud": "https://podcast.example.com",
        "email": "kunde@example.com",
        "iat": now,
        "exp": now + 60,
        "jti": "eins",
        **changes,
    }
    payload = encode(json.dumps(claims).encode())
    return f"{payload}.{encode(key.sign(payload.encode()))}"


@pytest.fixture
def follow(setup_instance, client, settings, tmp_path):
    """Open the link with a token in a new browser and say who is signed in."""
    settings.PDCST_LOGIN_PUBLIC_KEY = KEY.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    settings.DATA_DIR = tmp_path
    setup_instance(password=None)

    def follow(text: str) -> tuple[int, str]:
        client.logout()
        host = {"HTTP_HOST": "podcast.example.com", "HTTP_X_FORWARDED_PROTO": "https"}
        response = client.get("/pdcst-login/", {"token": text}, **host)
        assert "no-store" in response["Cache-Control"]
        user = client.session.get("_auth_user_id")
        return response.status_code, get_user_model().objects.get(pk=user).username if user else ""

    return follow


def test_a_link_signs_the_editor_in_once(follow, client):
    get_user_model().objects.create_superuser("spaeter")
    text = token()
    assert follow(text) == (302, "redaktion")
    assert client.get("/cms/", HTTP_HOST="podcast.example.com", HTTP_X_FORWARDED_PROTO="https").status_code == 200
    assert follow(text) == (403, "")
    assert follow(token(jti="zwei")) == (302, "redaktion")


def test_an_old_link_is_explained_in_the_language_of_the_site(follow, client):
    follow("")
    answer = client.get("/pdcst-login/", HTTP_HOST="podcast.example.com", HTTP_X_FORWARDED_PROTO="https")
    assert answer.status_code == 403 and "Dieser Link ist abgelaufen" in answer.text


@pytest.mark.parametrize("mail", [True, False])
def test_a_new_password_by_mail_is_offered_only_if_mail_is_sent(setup_instance, client, settings, mail):
    setup_instance()
    client.defaults.update(HTTP_HOST="podcast.example.com", HTTP_X_FORWARDED_PROTO="https")
    assert settings.WAGTAIL_PASSWORD_RESET_ENABLED is False  # the tests have no EMAIL_URL
    settings.WAGTAIL_PASSWORD_RESET_ENABLED = mail
    assert ("/cms/password_reset/" in client.get("/cms/login/").text) is mail


@pytest.mark.parametrize(
    "text",
    [
        "",
        ".",
        "a.b",
        "ä.ö",
        token(key=Ed25519PrivateKey.generate()),
        token() + "A",
        "e30" + token(),
        token(aud="https://other.example.com"),
        token(aud="https://podcast.example.com/"),
        token(exp=int(time.time()) - 1),
        token(exp=int(time.time()) + 3600),
        token(exp=None),
    ],
)
def test_other_tokens_are_refused(follow, text):
    assert follow(text) == (403, "")


def test_a_link_for_another_site_at_the_same_address_is_refused(follow, settings):
    """The name went to somebody else, and a backup brought the site before back; or the other way round."""
    assert follow(token(site_id="new-owner")) == (302, "redaktion")  # nobody has told this site which one it is
    settings.PDCST_SITE_ID = "first-owner"
    for number, changes in enumerate([{"site_id": "new-owner"}, {"site_id": ""}, {"site_id": None}, {}]):
        assert follow(token(jti=f"no-{number}", **changes)) == (403, "")
    assert follow(token(jti="yes", site_id="first-owner")) == (302, "redaktion")


def test_no_login_without_an_active_editor(follow):
    get_user_model().objects.update(is_active=False)
    assert follow(token()) == (403, "")


def test_old_notes_about_used_links_are_removed(follow, tmp_path, monkeypatch):
    assert follow(token())[0] == 302
    later = time.time() + 600
    monkeypatch.setattr("hosting.login.time.time", lambda: later)
    assert follow(token(jti="zwei", exp=int(later) + 60))[0] == 302
    assert len(list((tmp_path / "used-logins").iterdir())) == 1


def test_without_a_key_there_is_no_such_page(follow, client, settings):
    settings.PDCST_LOGIN_PUBLIC_KEY = b""
    response = client.get("/pdcst-login/?token=x", HTTP_HOST="podcast.example.com", HTTP_X_FORWARDED_PROTO="https")
    assert response.status_code == 404
