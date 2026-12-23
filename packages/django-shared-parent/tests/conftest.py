"""Real sites with real users under a real parent. Needs root on Linux with systemd: use a virtual machine.

See "Tests" in the README. Everything else skips these tests.
"""

import json
import os
import pwd
import shutil
import sqlite3
import subprocess
import sys
import urllib.request
import uuid
from dataclasses import dataclass
from pathlib import Path

import pytest

# Several runs with different numbers can work side by side.
SLOT = os.environ.get("SHARED_PARENT_TEST_SLOT", "0")
ROOT = Path(f"/srv/shared-parent-test-{SLOT}")
PORT = 27000 + 100 * int(SLOT)
TESTS = Path(__file__).parent


def pytest_collection_modifyitems(items):
    if sys.platform != "linux" or os.geteuid() != 0 or not Path("/run/systemd/system").is_dir():
        for item in items:
            item.add_marker(pytest.mark.skip(reason="needs root on Linux with systemd"))


def shell(*command: str, check: bool = True) -> str:
    return subprocess.run(command, check=check, capture_output=True, text=True).stdout


@dataclass
class Site:
    name: str
    port: int

    @property
    def user(self) -> str:
        return f"spt-{self.port}"

    @property
    def uid(self) -> int:
        return pwd.getpwnam(self.user).pw_uid

    @property
    def data(self) -> Path:
        return ROOT / "sites" / self.name

    @property
    def env(self) -> Path:
        return ROOT / "records" / f"{self.name}.env"

    @property
    def secret(self) -> str:
        return f"secret-of-{self.name}"

    def create(self) -> None:
        if subprocess.run(["id", self.user], capture_output=True).returncode:
            shell("useradd", "--system", "--user-group", "--no-create-home", self.user)
        self.data.mkdir(parents=True, mode=0o700)
        database = sqlite3.connect(self.data / "db.sqlite3")
        database.executescript(
            "PRAGMA journal_mode=WAL; CREATE TABLE django_site (id integer PRIMARY KEY, name text, domain text);"
        )
        database.execute("INSERT INTO django_site VALUES (1, ?, 'x')", [f"database-of-{self.name}"])
        database.commit()
        database.close()
        shell("chown", "-R", f"{self.user}:{self.user}", str(self.data))
        self.env.parent.mkdir(exist_ok=True)
        os.chmod(self.env.parent, 0o711)
        self.write_env()

    def write_env(self, **more: str) -> None:
        values = {"SITE_NAME": self.name, "SECRET_KEY": self.secret, **more}
        self.env.write_text("".join(f"{name}={value}\n" for name, value in values.items()))
        os.chmod(self.env, 0o640)
        shutil.chown(self.env, "root", self.user)

    def get(self, path: str = "/", data: bytes | None = None, timeout: float = 8) -> str:
        request = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", data=data)
        request.add_header("Host", f"{self.name}.example")
        with urllib.request.urlopen(request, timeout=timeout) as answer:
            return answer.read().decode()

    def attack(self, code: str, timeout: float = 8) -> str:
        """Run code in the process of this site, as somebody who has taken it over."""
        return self.get("/run/", code.encode(), timeout).strip()

    def pid(self) -> int:
        return int(self.get().split()[-1])


class Parent:
    """``python -m sharedparent`` in a unit with the properties that the README recommends."""

    # What the kernel has to do is not left to the unit, so the tests run without its other restrictions.
    PROPERTIES = ("Delegate=yes", "DelegateSubgroup=parent", "KillMode=mixed", "PrivateTmp=yes", "Restart=always")
    STORE = ("FileDescriptorStoreMax=100", "RestartSec=0.1", "TimeoutStopSec=45")

    def __init__(self, name: str = "a") -> None:
        self.unit = f"shared-parent-test-{SLOT}-{name}-{uuid.uuid4().hex[:6]}.service"
        self.records = ROOT / "parents" / name

    def add(self, site: Site) -> None:
        self.records.mkdir(parents=True, exist_ok=True)
        record = {"user": site.user, "data": str(site.data), "env": str(site.env)}
        (self.records / f"{site.port}.json").write_text(json.dumps(record))
        os.chmod(self.records, 0o700)

    def remove(self, site: Site) -> None:
        (self.records / f"{site.port}.json").unlink()

    def start(self, *options: str) -> None:
        self.records.mkdir(parents=True, exist_ok=True)
        (ROOT / "data").mkdir(exist_ok=True)
        properties = [f"--property={value}" for value in (*self.PROPERTIES, *self.STORE)]
        env = {
            "SITE_NAME": "template",
            "SECRET_KEY": "secret-of-the-template",
            "DATA_DIR": str(ROOT / "data"),
            "DJANGO_SETTINGS_MODULE": "testsite.settings",
            "PYTHONPATH": f"{TESTS}:{TESTS.parent / 'src'}",
            "PYTHONDONTWRITEBYTECODE": "1",
        }
        shell(
            *("systemd-run", "--quiet", f"--unit={self.unit}", "--service-type=notify-reload", *properties),
            *(f"--setenv={name}={value}" for name, value in env.items()),
            *(sys.executable, "-m", "sharedparent", "--project=testsite.project", f"--sites={self.records}"),
            *(f"--data={ROOT}/data", f"--template={ROOT}/template"),
            *(f"--hide={ROOT}/sites", f"--hide={ROOT}/records", *options),
        )

    def reload(self) -> None:
        shell("systemctl", "reload", self.unit)

    def stop(self) -> None:
        shell("systemctl", "stop", self.unit, check=False)

    def show(self, name: str) -> str:
        return shell("systemctl", "show", "--value", f"--property={name}", self.unit).strip()

    @property
    def pid(self) -> int:
        return int(self.show("MainPID"))

    def log(self) -> str:
        return shell("journalctl", "--no-pager", "--output=cat", f"--unit={self.unit}")


@pytest.fixture
def root():
    shell("systemctl", "stop", f"shared-parent-test-{SLOT}-*.service")  # of a run that was cut off
    shell("sysctl", "net.ipv4.tcp_migrate_req=1")
    shutil.rmtree(ROOT, ignore_errors=True)
    ROOT.mkdir(mode=0o755)
    template = Site("template", PORT)
    template.create()
    template.data.rename(ROOT / "template")
    yield ROOT
    shutil.rmtree(ROOT)


@pytest.fixture
def make_parent(root):
    started: list[Parent] = []

    def make(*sites: Site, name: str = "a", options: tuple[str, ...] = ()) -> Parent:
        parent = Parent(name)
        started.append(parent)
        for site in sites:
            if not site.data.exists():
                site.create()
            parent.add(site)
        parent.start(*options)
        return parent

    yield make
    for parent in started:
        print(parent.log())  # shown when the test failed
        parent.stop()


@pytest.fixture
def alice() -> Site:
    return Site("alices-podcast", PORT + 1)


@pytest.fixture
def bob() -> Site:
    return Site("bobs-podcast", PORT + 2)


@pytest.fixture
def parent(make_parent, alice, bob) -> Parent:
    """Alice's site has been taken over, Bob's is the neighbour."""
    return make_parent(alice, bob)
