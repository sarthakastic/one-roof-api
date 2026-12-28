from datetime import time
from typing import Annotated

from pydantic import AfterValidator

# A time on the flat's own clock, to the minute, so it carries no timezone.
ClockTime = Annotated[
    time, AfterValidator(lambda t: t.replace(second=0, microsecond=0, tzinfo=None))
]
