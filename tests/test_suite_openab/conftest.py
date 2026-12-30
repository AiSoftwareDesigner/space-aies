import os
import sys
from pathlib import Path

ROOT = Path("/home/ubuntu/openab-scheme1")
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / "bin") not in sys.path:
    sys.path.insert(0, str(ROOT / "bin"))
