"""Parameter types accepted by PostgreSQL-backed routes."""

from typing import Annotated

from pydantic import StringConstraints

# PostgreSQL text and varchar cannot contain a NUL character.
DatabaseText = Annotated[str, StringConstraints(pattern=r"^[^\x00]*$")]
