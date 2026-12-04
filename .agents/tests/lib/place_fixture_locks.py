"""Keep independent synthetic providers from contending for the same resource numbers."""
from functools import lru_cache
from pathlib import Path
import tempfile


@lru_cache(maxsize=1)
def _parent():
    return tempfile.TemporaryDirectory(prefix='host-kit-fixture-locks-')


def isolate(place):
    # All imports and operations for this synthetic provider share its real
    # flock files. An independent rehearsal represents a different provider.
    place.PLACE_LOCK_PARENT = Path(_parent().name)


def load_setup():
    import place
    import setup
    isolate(place)
    return setup
