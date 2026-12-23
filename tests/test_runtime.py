import importlib.util
import sys
import types
from pathlib import Path

from app import main

ROOT = Path(__file__).resolve().parents[1]


def test_default_entrypoint_exists_without_workers_package():
    assert main.Default is not None
    if main.asgi is None:
        assert main.Default is main.app
    else:
        assert hasattr(main.Default, "fetch")


def test_worker_entrypoint_import_path_with_workers_asgi_module():
    """Simulate Cloudflare Python Workers providing `workers.asgi`."""
    fake_workers = types.ModuleType("workers")

    class FakeASGI:
        @staticmethod
        def entrypoint(app):
            class Default:
                async def fetch(self, request):
                    return app, request

            return Default

    fake_workers.asgi = FakeASGI

    app_dir = str(ROOT / "app")
    sys.modules["workers"] = fake_workers
    sys.path.insert(0, app_dir)
    try:
        spec = importlib.util.spec_from_file_location(
            "kpoprs_worker_entry", ROOT / "app" / "main.py"
        )
        module = importlib.util.module_from_spec(spec)
        assert spec.loader is not None
        spec.loader.exec_module(module)
        assert module.asgi is FakeASGI
        assert module.Default is not module.app
        assert hasattr(module.Default, "fetch")
    finally:
        sys.path.remove(app_dir)
        sys.modules.pop("workers", None)


def test_no_loop_bound_asyncio_primitives_created_at_import():
    # A module-level asyncio.Lock would be bound to the first request's event
    # loop in Workers and fail on the next request in the same isolate.
    assert main.client._upstream_locks == {}
    assert main.client._clients == {}
    assert not hasattr(main.client.cache, "_lock")
    assert main.client._last_request == 0.0
