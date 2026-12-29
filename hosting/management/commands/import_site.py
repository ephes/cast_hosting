from hosting.package_command import PackageCommand
from hosting.site_import import import_site


class Command(PackageCommand):
    help = "Put a package of export_site into a new site. Described in docs/site-package.md."
    done = "imported"
    work = staticmethod(import_site)
