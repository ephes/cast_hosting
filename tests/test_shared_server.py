"""The server of a site under the shared parent, without the parent, which needs root on Linux."""

import http.client
import socket
import subprocess
import sys

SITE = """
import sys, tempfile
from sharedparent.server import serve

def application(environ, start_response):
    start_response("200 OK", [])
    return [f"{environ['SCRIPT_NAME']}|{environ['PATH_INFO']}".encode()]

with tempfile.TemporaryFile() as state:
    serve(application, int(sys.argv[1]), state.fileno(), idle=0, threads=1)
"""


def test_a_visitor_cannot_choose_the_path_of_the_site():
    """gunicorn takes both headers from a proxy on the same machine unless told otherwise."""
    with socket.create_server(("127.0.0.1", 0)) as listener:
        port, descriptor = listener.getsockname()[1], listener.fileno()
        process = subprocess.Popen([sys.executable, "-c", SITE, str(descriptor)], pass_fds=[descriptor])
    try:
        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=20)
        connection.request("GET", "/cms/pages/", headers={"SCRIPT_NAME": "/cms", "PATH_INFO": "/other/"})
        assert connection.getresponse().read() == b"|/cms/pages/"
        connection.close()
    finally:
        process.kill()
        process.wait()
