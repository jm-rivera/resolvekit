"""Custom domain pack, for user-supplied record sets (``domain="custom"``).

``core.registry`` registers ``GenericPack``, so that importing this package has
no side effects.
"""

from resolvekit.packs.custom.pack import GenericPack

__all__ = ["GenericPack"]
