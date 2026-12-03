#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-only
"""Entry point anDrop's Huawei sender expects at Sources/engine.py."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path[0:0] = [str(ROOT), str(ROOT / 'platform_linux'), str(ROOT / 'vendor' / 'androp' / 'Sources'),
                 str(ROOT / 'vendor' / 'androp' / 'scripts')]

from platform_linux.engine import main

if __name__ == '__main__':
    main()
