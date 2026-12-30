"""switch_off_restored_accounts: after a restore only the owner gets into the CMS, and lets the others in again."""

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.forms import PasswordResetForm
from django.contrib.auth.models import Group
from django.core.management import call_command
from django.test import Client

from .conftest import PASSWORD

HOST = {"HTTP_HOST": "podcast.example.com", "HTTP_X_FORWARDED_PROTO": "https"}


def sign_in(name: str, password: str = PASSWORD) -> Client | None:
    client = Client(**HOST)
    answer = client.post("/cms/login/", {"username": name, "password": password, "next": "/cms/"})
    return client if answer.status_code == 302 else None


@pytest.fixture
def team(setup_instance):
    """The owner, an editor who was removed after the copy was made, and a second superuser."""
    setup_instance()
    User = get_user_model()
    editor = User.objects.create_user(
        "kollegin", "kollegin@example.com", PASSWORD, first_name="Kim", last_name="Muster"
    )
    editor.groups.add(Group.objects.get(name="Editors"))
    User.objects.create_superuser("zweite", "zweite@example.com", PASSWORD)
    assert all(sign_in(name) for name in ("redaktion", "kollegin", "zweite"))
    return editor


def test_only_the_owner_gets_in_and_switches_the_others_on_again(team, capsys):
    signed_in = sign_in("kollegin")
    call_command("switch_off_restored_accounts")
    assert "Accounts switched off: 2" in capsys.readouterr().out
    assert sign_in("kollegin") is None and sign_in("zweite") is None
    assert signed_in.get("/cms/").status_code == 302  # to the login
    owner = sign_in("redaktion")
    # As often as you like.
    call_command("switch_off_restored_accounts")
    assert "Accounts switched off: 0" in capsys.readouterr().out

    address = f"/cms/users/edit/{team.pk}/"
    page = owner.get(address)
    fields = page.context["form"].initial
    data = {name: fields[name] for name in ("username", "email", "first_name", "last_name")}
    owner.post(address, {**data, "groups": [group.pk for group in team.groups.all()], "is_active": "on"})
    assert sign_in("kollegin") and sign_in("zweite") is None


def test_a_password_can_still_be_reset_by_mail_afterwards(team):
    """Django sends that mail only to active accounts with a usable password."""
    call_command("switch_off_restored_accounts")
    assert not list(PasswordResetForm().get_users("kollegin@example.com"))
    get_user_model().objects.filter(pk=team.pk).update(is_active=True)
    assert list(PasswordResetForm().get_users("kollegin@example.com")) == [team]


def test_the_owner_is_whom_the_management_site_signs_in(team):
    """The first account was switched off by its owner, so the second superuser is it."""
    get_user_model().objects.filter(username="redaktion").update(is_active=False)
    call_command("switch_off_restored_accounts")
    assert [user.username for user in get_user_model().objects.filter(is_active=True)] == ["zweite"]


def test_without_an_owner_nobody_stays(team, capsys):
    get_user_model().objects.filter(is_superuser=True).update(is_active=False)
    call_command("switch_off_restored_accounts")
    assert not get_user_model().objects.filter(is_active=True).exists()
    assert "no active superuser" in capsys.readouterr().err
