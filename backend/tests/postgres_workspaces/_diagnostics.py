"""Small, exception-only diagnostics for this business suite; no values or args."""
import json
import os
from pathlib import Path
import re
import sys
import threading
from time import monotonic


def describe_exception(error, traceback):
    locations = []
    while traceback is not None:
        code = traceback.tb_frame.f_code
        locations.append(dict(file=Path(code.co_filename).name, function=code.co_qualname,
                              line=traceback.tb_lineno))
        traceback = traceback.tb_next
    sqlstate = getattr(getattr(error, "orig", error), "sqlstate", None)
    return dict(exception_type=type(error).__name__, locations=locations,
                sqlstate=sqlstate if type(sqlstate) is str and re.fullmatch(r"[0-9A-Z]{5}", sqlstate) else None)


class ExceptionObserver:
    def __init__(self, path, backend):
        self.path, self.backend = path, str(backend.resolve()).replace("\\", "/").lower()+"/"
        self.lock = threading.RLock()
        self.active = False
        self.started = monotonic()
        self.old_main, self.old_threads = sys.gettrace(), threading.gettrace()

    def trace(self, frame, event, argument):
        if not self.active:
            return None
        path = frame.f_code.co_filename.replace("\\", "/").lower()
        if not path.startswith(self.backend) or not any(p in path for p in ("/tests/postgres/", "/tests/postgres_workspaces/", "/app/services/", "/app/db/")):
            return None
        frame.f_trace_lines = False
        if event == "exception" and argument[0].__name__ not in ("StopIteration", "GeneratorExit"):
            from tests.postgres import runtime
            current = runtime._current
            item = current[0] if current is not None else None
            record = dict(seconds=round(monotonic()-self.started, 6), thread=threading.current_thread().name,
                          node=item.nodeid if item is not None else None, phase=runtime._phase,
                          source=dict(file=Path(frame.f_code.co_filename).name, function=frame.f_code.co_qualname,
                                      line=frame.f_lineno), **describe_exception(argument[1], argument[2]))
            with self.lock:
                self.stream.write(json.dumps(record, ensure_ascii=True)+"\n")
        return self.trace

    def start(self):
        if self.old_main is not None or self.old_threads is not None:
            raise RuntimeError("A fresh diagnostic trace state is required")
        self.stream = self.path.open("x", encoding="utf-8", buffering=1)
        self.active = True
        sys.settrace(self.trace)
        threading.settrace(self.trace)

    def stop(self):
        self.active = False
        sys.settrace(self.old_main)
        threading.settrace(self.old_threads)
        self.stream.close()
