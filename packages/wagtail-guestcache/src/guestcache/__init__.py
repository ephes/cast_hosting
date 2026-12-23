"""Keep the finished pages of a Wagtail site in memory for visitors who are not logged in.

middleware.py  takes the visitor out of the request, asks the cache, decides what may be kept
store.py       the pages, in the memory of each server process
changes.py     database triggers that report every visible change, and the readers for them
csrf.py        forms on shared pages, which carry nobody's CSRF token
conf.py        the settings and their defaults
presets.py     settings for django-cast
"""
