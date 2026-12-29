# SPDX-License-Identifier: GPL-3.0-only
"""Validation and normalization for relative paths carried by Huawei Share.

The DFile manifest stores a file name as UTF-8 bytes. Folder transfers put a
'/'-separated relative path there, with the selected top-level directory as
the first segment. Receivers must never let a manifest name escape their save
folder, so both sides validate every segment before touching the filesystem.
"""
import unicodedata

MAX_SEGMENT_BYTES = 255
MAX_PATH_BYTES = 4096
# One manifest entry is 12 bytes plus its name inside a 1400-byte frame whose
# first two bytes are the entry count. A name that cannot fit is unrepresentable.
MAX_WIRE_NAME_BYTES = 1400 - 2 - 12


def validate_segment(segment):
    """Return one safe path segment or raise ValueError."""
    if not isinstance(segment, str) or not segment:
        raise ValueError('empty path segment')
    if segment in ('.', '..'):
        raise ValueError('dot path segment')
    if segment.endswith((' ', '.')):
        raise ValueError('path segment ends with space or dot')
    if any(ord(char) < 32 or char in '/\\:' for char in segment):
        raise ValueError('unsafe path segment')
    if len(segment.encode('utf-8')) > MAX_SEGMENT_BYTES:
        raise ValueError('path segment is too long')
    return segment


def split_wire_path(name, *, max_bytes=MAX_PATH_BYTES):
    """Decode and validate a wire relative path into its segments."""
    if isinstance(name, bytes):
        try:
            text = name.decode('utf-8', errors='strict')
        except UnicodeDecodeError:
            raise ValueError('path is not UTF-8') from None
    elif isinstance(name, str):
        text = name
    else:
        raise TypeError('path must be str or bytes')
    if not text:
        raise ValueError('empty path')
    encoded = text.encode('utf-8')
    if len(encoded) > max_bytes:
        raise ValueError('path is too long')
    if text.startswith('/') or text.endswith('\\'):
        raise ValueError('path is not a safe relative path')
    parts = text.split('/')
    for part in parts:
        validate_segment(part)
    return tuple(parts)


def wire_key(segments):
    """Filesystem-equivalent key used to reject duplicate manifest paths."""
    return '/'.join(unicodedata.normalize('NFC', part).casefold() for part in segments)


def parent_keys(segments):
    """Keys of every directory prefix of a relative path."""
    for index in range(1, len(segments)):
        yield wire_key(segments[:index])
