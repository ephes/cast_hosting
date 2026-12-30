import os

from django.core.wsgi import get_wsgi_application

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")

application = get_wsgi_application()

from hosting.threads import fill_registers  # noqa: E402 - needs the loaded apps
from hosting.unfinished import keep_on_the_disk  # noqa: E402

fill_registers()  # before the server starts its threads
keep_on_the_disk()
