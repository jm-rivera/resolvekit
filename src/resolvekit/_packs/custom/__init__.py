"""Generic pack, for record sets of ``custom`` and any domain without a pack of its own.

``core.registry`` registers ``GenericPack``, so that importing this package has
no side effects.
"""

from resolvekit._packs.custom.pack import GenericPack

__all__ = ["GenericPack"]
