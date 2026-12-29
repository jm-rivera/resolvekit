"""Bring the country group lists up to date from their publishers.

To add a publisher, write a function that takes the files read, the packs and
today's date, and returns ``ListSnapshot`` objects. Then add one ``Source`` to the
table in ``sources.py`` and, if it is new, the publisher to ``publishers.yaml``.
"""
