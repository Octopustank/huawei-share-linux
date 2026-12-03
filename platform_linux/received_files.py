# SPDX-License-Identifier: GPL-3.0-only
"""Linux has no macOS quarantine attribute; received files need no extra tag."""


def mark_download(path):
    return None
