import os
import sys
from pathlib import Path

# Configure before the app is imported: offline simulator + throwaway SQLite.
os.environ.setdefault("DATA_MODE", "sim")
os.environ.setdefault("DATABASE_URL", "sqlite:///./test.db")
os.environ.setdefault("DISABLE_SCHEDULER", "1")
os.environ.setdefault("BACKFILL_DAYS", "400")
os.environ.setdefault("BACKFILL_HOURS", "200")
os.environ.setdefault("UNIVERSE", "BTCUSDT,ETHUSDT,SOLUSDT")
os.environ.setdefault("TICK_SYMBOLS", "BTCUSDT,ETHUSDT")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

if Path("test.db").exists():
    Path("test.db").unlink()
