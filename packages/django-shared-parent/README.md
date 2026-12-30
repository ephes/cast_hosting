# django-shared-parent

Many small Django sites on one machine, each with its own Linux user, database, files and limits, without loading
Django once for each of them.

**One parent process** loads the project and renders its pages once with an empty template site. For a visitor of
a site it makes a copy of itself (`fork`), and the copy becomes the process of this one site. Linux shares all
memory that nobody changes. A site that nobody visits has no process at all: the parent holds its port, and the next
visitor wakes it.

Pure Python, Linux 6.7 or newer with systemd 254 or newer; gunicorn's threaded worker answers the requests.

## What a taken-over site cannot do

Assume that somebody runs their own code in the process of one site. They have what the site has: its database,
its files, its secret key. They must not be able to do any of the following. The tests in
`tests/test_isolation.py` carry the same numbers and try each of these from inside such a process.

| | They cannot | because |
|---|---|---|
| 1 | get requests, cookies or passwords of visitors of another site | the copy closes every file and socket of the parent except its own; it can never listen on a port again, not even on one that is free while another site restarts (Landlock) |
| 2 | read or change files, databases or temporary files of another site | another user; besides, the directories of the others are not there (mount namespace), and each site has its own `/tmp`, `/var/tmp` and `/dev/shm` |
| 3 | find secrets or names of others in memory | the parent only knows port numbers; the record of a site and its environment are read after the copy is made |
| 4 | see, stop or trace processes of others, or leave a process behind | another user, `/proc` shows only their own, and with the site everything in its cgroup is killed |
| 5 | get the rights of the parent, or mislead or stop it | no capabilities, no way to new rights (`no_new_privs`); the parent reads only 16 bytes from a site, which say how busy this site is; the site dies with the parent |
| 6 | take the memory or processor time of others, escape the limits or write in the log as somebody else | a cgroup for each site, and a journal stream that carries the user of the site |

What remains:

- All sites are copies of one process, so they share the random layout of its memory and the seed of Python's
  hashes. Who has taken over one site knows more about the others than with separate processes, and can use a second
  hole there more easily.
- The parent runs as root and has loaded the project. The code of the project and its packages is trusted, as it
  is when root installs it. The parent serves no page. It tells visitors who waited too long to come back, and lets
  the kernel throw away what they sent.
- Sites reach the network, also other services on `127.0.0.1`, like every local user.
- A hole in the Linux kernel is a way out, as with every separation by users.

## Project

A module of the project says how to warm up and what may differ between sites:

```python
MAY_DIFFER = {"SECRET_KEY", "ALLOWED_HOSTS", "LANGUAGE_CODE"}


def warm_up(client):
    client.get("/")
```

A site reads its environment and loads the settings module again. Whatever is different then is put into the
finished settings, with Django's signal `setting_changed`, so that caches of settings are let go. **Any other
difference stops the site**: apps, middleware and addresses were built when the parent started. Such a site needs a
process of its own.

A third function, `begin()`, is optional. Each site calls it when its settings are complete and before it answers anybody, for
example to make a directory of its own.

The warm-up decides how much memory is shared. It should open every kind of page, the admin included. A project that
starts threads or keeps files open while it loads is refused.

## Run it

```ini
[Unit]
StartLimitIntervalSec=0

[Service]
Type=notify-reload
ExecStart=/srv/app/.venv/bin/python -m sharedparent --project myproject.shared \
    --sites /etc/sites/parent --data /srv/site --template /srv/template \
    --hide /srv/sites --hide /etc/sites
WorkingDirectory=/srv/app
EnvironmentFile=/etc/sites/template.env
Restart=always
KillMode=mixed
TimeoutStopSec=45
Delegate=cpu memory pids
DelegateSubgroup=parent
FileDescriptorStoreMax=1000
PrivateTmp=yes
```

The environment is that of the template site, with `DJANGO_SETTINGS_MODULE` and the directory of `--data` as
`DATA_DIR`.

| Option | |
|---|---|
| `--sites` | Directory with one `<port>.json` for each site: `{"user": …, "data": …, "env": …}`. Only root may read it. |
| `--data` | An empty directory. Every site finds its own data there (`DATA_DIR`), so paths in the settings are the same for all. |
| `--template` | Data directory of an empty site, for the warm-up. It must not hold anything of a customer. |
| `--hide` | A directory that sites see empty. Give those with the data and the records of all sites. |
| `--max-awake` | Sites that run at the same time (20). If more are needed, the one that was quiet for the longest time goes to sleep, and new visitors wait until there is room. **Memory: this number times what a site needs.** |
| `--patience` | Seconds a visitor waits for a site that cannot start, because all places are taken or it breaks down (10). Then the parent answers 503 with `Retry-After`, and the site keeps its place among those that wait. |
| `--idle` | Seconds without a request until a site sleeps (300), 0 for never. |
| `--threads`, `--memory-max`, `--pids-max` | For each site (4, 768M, 128). |

- **Add or remove a site:** write or delete its record, then `systemctl reload`. It returns when the ports of new sites
  are open and those of removed ones have answered their last visitor. If a port is taken, it fails after a while.
- **New release:** start a second parent with the new code, then move site by site: write the record for the new
  parent, reload it, delete the record of the old one, reload it. Both may hold a port for this moment, so nobody is
  turned away. Linux moves connections that arrive in this very moment only with `sysctl net.ipv4.tcp_migrate_req=1`.
- **The parent dies or restarts:** systemd keeps the ports open. Visitors wait until it is warm again.
- **A site breaks down:** the next visitor starts it again, after two seconds at the earliest. Other sites do not notice.

## Files

A thread only answers the request for a file; the file itself goes out in the background with `sendfile`
(`sharedparent/files.py`). So a few threads are enough for hundreds of slow listeners, and it is still the project
that decides who gets which file, as the user of the site. A site with a service of its own gets the same with
`gunicorn --worker-class sharedparent.files.FileWorker`.

## Limits

- Settings that connect at import, or packages that start threads at import, do not work with a copied process.
- An audio file or another long answer keeps a site awake, and with it one of the places of `--max-awake`: choose
  that number above the number of sites that have listeners at the same moment. Files (`FileResponse`) do not keep
  a thread, see below; other long answers do, as with gunicorn.
- Whoever still loads something 30 seconds after a site was asked to move, or the parent to restart, is cut off, as
  with gunicorn. Podcast apps go on where they stopped.
- Sites close every connection after the answer. A proxy likes to keep connections for later, and each would
  hold the place of a site that nobody visits.
- What a process keeps in memory, for example `wagtail-guestcache`, is gone when the site sleeps.

## Tests

They create users, units and files, so they run as root in a virtual machine and are skipped elsewhere:

```shell
cd packages/django-shared-parent && ../../.venv/bin/python -m pytest
```
