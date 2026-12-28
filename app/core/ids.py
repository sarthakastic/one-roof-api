from typing import Annotated

from pydantic import Field

# The numbered ids of history entries and notifications: what Postgres's bigint holds.
RowId = Annotated[int, Field(ge=0, le=2**63 - 1)]
