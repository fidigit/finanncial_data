from types import SimpleNamespace

import pytest


@pytest.mark.parametrize("force,expected", [("false", 0), ("true", 2)])
def test_daily_sync_already_done_and_startup_retry(monkeypatch, force, expected):
    from backend import source_sync, bonus_v2
    monkeypatch.setenv("BD_AUTO_SYNC", "true")
    monkeypatch.setenv("BD_SYNC_ON_START", force)
    monkeypatch.delenv("REFERENCE_CSV_PATH", raising=False)
    calls, waits, writes = [], [], []

    class FakeSession:
        def __init__(self, engine): pass
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def get(self, model, key): return SimpleNamespace(value="9999-01-01", version=2)
        def commit(self): pass

    def sync(user, db):
        calls.append(user.username)
        if len(calls) == 1:
            raise RuntimeError("transient failure")
        return dict(date="2026-12-01", refund_date="2026-12-02", rows=2)

    stop = SimpleNamespace(is_set=lambda: len(waits) >= 3, wait=waits.append)
    monkeypatch.setattr(source_sync, "threading", SimpleNamespace(
        Event=lambda: stop, Thread=lambda target, **kwargs: SimpleNamespace(start=target)))
    monkeypatch.setattr(source_sync, "Session", FakeSession)
    monkeypatch.setattr(source_sync, "synchronize_mysql", sync)
    monkeypatch.setattr(bonus_v2, "save_setting", lambda db, key, day, version: writes.append(key))
    source_sync.start_schedule()
    assert len(calls) == expected
    assert waits == ([900, 30, 30] if expected else [30, 30, 30])
    assert writes == (["daily_order_refund_sync"] if expected else [])
