from argparse import ArgumentParser
from dataclasses import dataclass, fields
from pathlib import Path


@dataclass(frozen=True)
class Options:
    sites: Path
    data: Path
    template: Path
    project: str
    hide: tuple[Path, ...] = ()
    max_awake: int = 20
    idle: float = 300
    patience: float = 10
    threads: int = 4
    memory_max: str = "768M"
    pids_max: int = 128

    @classmethod
    def parse(cls, arguments: list[str] | None = None) -> Options:
        parser = ArgumentParser(prog="python -m sharedparent", description="One warm parent process for many sites.")
        add = parser.add_argument
        add("--sites", type=Path, required=True, help="directory with one <port>.json for each site")
        add("--data", type=Path, required=True, help="where every site finds its own data directory")
        add("--template", type=Path, required=True, help="data directory of an empty site, to warm up with")
        add("--project", required=True, help="module with WARM_UP and MAY_DIFFER, see the README")
        add("--hide", type=Path, action="append", default=[], help="directory that sites see empty (repeatable)")
        add("--max-awake", type=int, default=cls.max_awake, help="sites that run at the same time (%(default)s)")
        add("--idle", type=float, default=cls.idle, help="seconds without a request until a site sleeps (%(default)s)")
        add("--patience", type=float, default=cls.patience, help="seconds until a visitor gets a 503 (%(default)s)")
        add("--threads", type=int, default=cls.threads, help="requests a site answers at the same time (%(default)s)")
        add("--memory-max", default=cls.memory_max, help="for each site (%(default)s)")
        add("--pids-max", type=int, default=cls.pids_max, help="processes and threads for each site (%(default)s)")
        values = vars(parser.parse_args(arguments))
        values["hide"] = tuple(values["hide"])
        return cls(**{field.name: values[field.name] for field in fields(cls)})
