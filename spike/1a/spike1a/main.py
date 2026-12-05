"""uvicorn entry point: uv run uvicorn spike1a.main:app --port 8101"""

from .app import create_app
from .bot import make_run_call
from .capture import Capture
from .config import ROOT, load
from .state import ModeStore

settings = load()
capture = Capture(settings.capture_dir)
app = create_app(settings, capture, ModeStore(ROOT / "state" / "mode.json"), make_run_call(settings, capture))
