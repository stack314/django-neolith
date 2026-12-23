"""Names for parametrized tests that are the same in every process."""

import re


def shown(value: object) -> str:
    """``repr(value)`` without the memory addresses in it.

    An address differs from one process to the next. The workers of a parallel
    run each collect the suite, and the run is refused unless every worker
    collected the same names (ADR 0043). pytest numbers two names that are the
    same.
    """
    return re.sub(r" at 0x[0-9a-fA-F]+", "", repr(value))
