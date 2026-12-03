# SPDX-License-Identifier: GPL-3.0-only
"""Linux atomic no-replace rename used when publishing received files."""
import os
import sys


def place_exclusive(source, destination):
    """Create destination only if it does not exist, then remove staging link.

    The staging directory sits inside the destination directory, so a hard link
    is on the same filesystem and is atomic. FileExistsError is what
    huawei_runtime's collision loop expects.
    """
    try:
        os.link(source, destination)
    except OSError as error:
        if error.errno in (1, 18, 95) and sys.platform == 'linux':
            if os.path.exists(destination):
                raise FileExistsError(destination) from None
            os.rename(source, destination)
        else:
            raise
    else:
        os.unlink(source)
