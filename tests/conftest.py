import os

os.environ.update(APP_ENV="development", DEV_USER="test@example.com")
import pytest
from app import config, fetch


@pytest.fixture(autouse=True)
def sandbox(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)

    def no_network(*a, **k):
        raise AssertionError("test tried to use the network")
    monkeypatch.setattr(fetch, "get", no_network)
