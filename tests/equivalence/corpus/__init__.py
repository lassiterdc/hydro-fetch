"""The equivalence corpus, run through ``environment run``.

Modules here carry no ``test_`` prefix: pyproject's ``python_files`` collects
them, and ``corpus`` is listed in ``norecursedirs`` so a plain ``pytest`` run in
the project environment does not enter the folder.
"""
