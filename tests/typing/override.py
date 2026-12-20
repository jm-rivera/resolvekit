"""Static assertions exercised by the project's ty check."""

from typing import assert_type

import resolvekit as rk
from resolvekit import Resolver, override


def check_override(resolver: Resolver) -> None:
    with override(resolver) as active:
        assert_type(active, Resolver)
        assert_type(rk.default(), Resolver)
