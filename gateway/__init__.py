import sys

if sys.version_info < (3, 9):   # keep this file free of newer syntax so the message is reachable
    raise RuntimeError(
        "omnichannel-gateway needs Python 3.9 or newer (tested on 3.12); this is Python {}.{}. "
        "Run it with the Docker image, or install a newer Python (see README).".format(*sys.version_info[:2]))

__version__ = "0.5.0"
API_VERSION = "v1"
