#!/usr/bin/env python3
"""Stable image-level helper. It is deliberately excluded from app OTA packages."""
import sys
from pathlib import Path
from ota import Updates

helper=Path(__file__).resolve().parent
updater=Updates(helper)
try:
    if sys.argv[1]=='preflight':
        try:
            updater.preflight()
        except Exception:
            # A rejected download must not make the currently installed app unbootable.
            journal=__import__('json').loads((updater.data/'activation.json').read_text()) if (updater.data/'activation.json').exists() else None
            if journal and journal.get('phase')=='activating':updater.restore(journal)
            (updater.data/'install-request.json').unlink(missing_ok=True)
    elif sys.argv[1]=='health':
        if not updater.health_check():sys.exit(1)
except Exception:
    sys.exit(1)
