"""Tables of new code, one module for each system: ``{system}.py``.

An entry names one legacy item and is a function from the built inputs of one case to the named
outputs::

    from hydro_fetch.equivalence.red_on_arrival import entry

    @entry("<item key>")
    def compute(inputs):
        return {"y": inputs["x"] + 1}

``retrofit=True`` marks code that existed before its test. A missing entry leaves that item's
test waiting; a table that does not import, a double entry, or an entry for an unknown item or
another system is an error.
"""
