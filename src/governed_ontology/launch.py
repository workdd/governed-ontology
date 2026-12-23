"""How the command was started, for the commands it prints: they must work when pasted into the same shell."""

from __future__ import annotations

import re
import sys
from importlib.util import find_spec
from pathlib import Path

# the extras that a source or a store needs, by the module each brings
_EXTRAS = {"pymysql": "mariadb", "neo4j": "neo4j"}


def command() -> str:
    """`governed-ontology`, or with `uvx` in front when uvx runs it without an install.

    uvx puts a package that is not installed in an environment inside uv's cache, `archive-v0/<id>`, and the shell
    does not find the command afterwards. After `uv tool install`, uvx uses that install instead, which is on the PATH.
    """
    if not re.fullmatch(r"(archive|environments)-v\d+", Path(sys.prefix).parent.name):
        return "governed-ontology"
    extras = ",".join(extra for module, extra in _EXTRAS.items() if find_spec(module))
    return f"uvx --from 'governed-ontology[{extras}]' governed-ontology" if extras else "uvx governed-ontology"
