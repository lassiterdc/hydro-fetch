"""Tests that need the locked environment, run through ``environment run``.

``locked`` is listed in ``norecursedirs``: a plain ``pytest`` run in the project
environment does not enter it.
"""
