import os

from django.core.wsgi import get_wsgi_application

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")

application = get_wsgi_application()

from hosting.threads import fill_registers  # noqa: E402 - needs the loaded apps

fill_registers()  # before the server starts its threads
