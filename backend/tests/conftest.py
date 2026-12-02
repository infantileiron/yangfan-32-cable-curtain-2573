"""Import-time settings need an environment before the application modules load."""
import os
import sys

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)

os.environ.setdefault("DATABASE_URL", "sqlite://")
os.environ.setdefault("REDIS_URL", "redis://127.0.0.1:6379/0")
os.environ.setdefault("JWT_SECRET", "test-secret-that-is-long-enough-for-hs256")
os.environ.setdefault("JWT_ISSUER", "yangfan-32-cable-curtain")
os.environ.setdefault("ARTIFACTS_DIR", "/tmp/yangfan-test-artifacts")
os.environ.setdefault("SEED_DEMO", "false")
