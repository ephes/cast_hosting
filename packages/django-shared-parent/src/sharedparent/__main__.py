import os
import shutil
from pathlib import Path

from . import django_site, linux, systemd
from .options import Options
from .parent import Parent
from .server import serve


def main() -> None:
    options = Options.parse()
    kept = systemd.stored()
    # The template looks the same as a site: its data are in the same place. A copy, because pages write files.
    os.unshare(os.CLONE_NEWNS)
    linux.mount(None, "/", None, linux.MS_REC | linux.MS_PRIVATE)
    copy = Path("/tmp/shared-parent-template")
    shutil.rmtree(copy, ignore_errors=True)
    shutil.copytree(options.template, copy)
    linux.mount(str(copy), str(options.data), None, linux.MS_BIND)

    application = django_site.load(options.project)
    settings = django_site.read_settings()

    def serve_site(env: dict[str, str], listener: int, state: int, idle: float) -> None:
        django_site.become(env, options.project, settings)
        serve(application, listener, state, idle, options.threads)

    check_clean(set(kept.values()))
    parent = Parent(options, serve_site)
    django_site.freeze()
    parent.run(kept)


def check_clean(known: set[int]) -> None:
    """A copy of a process with threads or open files is broken or knows too much. Better not start at all."""
    if len(os.listdir("/proc/self/task")) > 1:
        raise SystemExit("The project starts threads while it loads. They would be missing in every site.")
    left = []
    for name in os.listdir("/proc/self/fd"):
        try:
            if int(name) > 2 and int(name) not in known:
                left.append(os.readlink(f"/proc/self/fd/{name}"))
        except FileNotFoundError:  # the directory that is being read
            continue
    if left:
        raise SystemExit(f"The project leaves files open while it loads: {', '.join(sorted(left))}")


if __name__ == "__main__":
    main()
