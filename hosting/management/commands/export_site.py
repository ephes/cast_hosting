from hosting.package_command import PackageCommand
from hosting.site_export import export_site


class Command(PackageCommand):
    help = "Write the whole site into one file, while it is running. Described in docs/site-package.md."
    done = "exported"
    work = staticmethod(export_site)
