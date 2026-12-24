"""The installed version, in its own module because importlib.metadata loads slowly."""

from importlib.metadata import PackageNotFoundError, version

try:
    __version__ = version("resolvekit")
except PackageNotFoundError:
    __version__ = "0.0.0+unknown"
