"""Root conftest.py -- single authoritative sys.path setup for all tests."""
import sys
import os

# Project root
ROOT = os.path.dirname(os.path.abspath(__file__))

# Add all package directories that tests need to import from
paths = [
    ROOT,
    os.path.join(ROOT, "war-room-gh200"),
    os.path.join(ROOT, "war-room-gh200", "zmq_broker"),
    os.path.join(ROOT, "war-room-gh200", "formations"),
    os.path.join(ROOT, "war-room-gh200", "monitoring"),
    os.path.join(ROOT, "c2-local-master"),
    os.path.join(ROOT, "c2-local-master", "sitrep_collector"),
    os.path.join(ROOT, "c2-local-master", "payload_dispatcher"),
    os.path.join(ROOT, "scripts", "war-room-mock"),
    os.path.join(ROOT, "scripts"),
    os.path.join(ROOT, "secure-bridge"),
]

for p in paths:
    if p not in sys.path:
        sys.path.insert(0, p)
