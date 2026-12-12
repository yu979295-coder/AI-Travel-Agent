"""Short-lived in-memory progress for one local FastAPI worker.

Only explicit, user-facing summaries are recorded. Never retain graph states,
tool arguments, service responses, or exception bodies in the progress feed.
"""
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
import re
from threading import Lock
from time import monotonic


RUN_ID = r"^[a-f0-9]{32}$"
_RETENTION = 60
_MAX_RUNS = 256
_MAX_STEPS = 64
_lock = Lock()
_runs = {}
_current = ContextVar("execution", default=None)
_PRIVATE = re.compile(r"https?://|(?:token|secret|api[_-]?key|authorization)\s*[:=]|"
                      r"bearer\s+|sk-[\w-]{12,}|[a-f0-9]{32,}", re.I)


class RunConflict(Exception):
    """An existing request already uses this polling identifier."""


def summary(value, limit=280):
    if not isinstance(value, str) or _PRIVATE.search(value):
        return "详细信息已隐藏。"
    return value[:limit]


@dataclass
class _Step:
    title: str
    detail: str
    started: float = field(default_factory=monotonic)
    ended: float | None = None
    status: str = "running"

    def finish(self, detail, status="done"):
        if status not in ("done", "notice", "error"):
            raise ValueError("未知的执行状态。")
        with _lock:
            self.detail = summary(detail)
            self.status = status
            self.ended = monotonic()

    def snapshot(self, number, now):
        elapsed = (self.ended if self.ended is not None else now) - self.started
        return {"id": str(number), "title": self.title, "detail": self.detail,
                "status": self.status, "elapsedMs": max(0, round(elapsed * 1000))}


@dataclass
class _Run:
    steps: list[_Step] = field(default_factory=list)
    ended: float | None = None

    def snapshot(self):
        with _lock:
            now = monotonic()
            return [item.snapshot(i, now) for i, item in enumerate(self.steps, 1)]


def _prune():
    cutoff = monotonic() - _RETENTION
    for key, run in list(_runs.items()):
        if run.ended is not None and run.ended <= cutoff:
            del _runs[key]


@contextmanager
def recording(run_id=None):
    """Without an ID the final response still carries its own steps."""
    run = _Run()
    if run_id is not None:
        with _lock:
            _prune()
            if run_id in _runs:
                raise RunConflict
            if len(_runs) >= _MAX_RUNS:
                # Keep active runs. At capacity, skip only live polling for
                # the new request if there is no completed run to evict.
                oldest = next((k for k, r in _runs.items() if r.ended is not None), None)
                if oldest is not None:
                    del _runs[oldest]
            if len(_runs) < _MAX_RUNS:
                _runs[run_id] = run
    token = _current.set(run)
    try:
        yield run
    finally:
        _current.reset(token)
        with _lock:
            run.ended = monotonic()


def read_steps(run_id):
    with _lock:
        _prune()
        run = _runs.get(run_id)
    return run.snapshot() if run else []


@contextmanager
def step(title, detail=""):
    """Measure a workflow operation and expose only explicitly provided output."""
    item = _Step(summary(title, 60), summary(detail))
    run = _current.get()
    if run is not None:
        with _lock:
            if run.ended is None and len(run.steps) < _MAX_STEPS:
                run.steps.append(item)
    try:
        yield item
    except BaseException:
        item.finish("此步骤未完成，请检查输入或稍后重试。", "error")
        raise
    else:
        if item.ended is None:
            item.finish(item.detail)
