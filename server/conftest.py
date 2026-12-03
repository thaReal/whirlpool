import os
import tempfile

# Tests use a throwaway data folder, never your real one (must be set before the modules are imported).
os.environ.setdefault("WHIRLPOOL_DATA", tempfile.mkdtemp())
