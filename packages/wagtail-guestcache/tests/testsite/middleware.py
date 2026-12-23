from django.http import HttpRequest


def other_host(get_response):
    """One host has URLs of its own, and one marks its visitors."""

    def middleware(request: HttpRequest):
        host = request.META.get("HTTP_HOST")
        if host == "other.example":
            request.urlconf = "testsite.other_urls"
        if host == "marked.example":
            request.visitor = "somebody"
        return get_response(request)

    return middleware
