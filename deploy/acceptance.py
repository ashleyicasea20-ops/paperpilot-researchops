"""Current scoped admission/container rehearsal; see production-admission.md."""
from pathlib import Path
import runpy
if __name__=="__main__":runpy.run_path(str(Path(__file__).with_name("acceptance-c1.py")),run_name="__main__")
