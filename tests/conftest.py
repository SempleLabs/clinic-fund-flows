import shutil
from pathlib import Path

import pytest

from clinic_fund_flows import db, ledger
from clinic_fund_flows.config import load_config
from clinic_fund_flows.periods import month_start

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(scope="session")
def cfg():
    return load_config(ROOT / "config")


@pytest.fixture
def config_dir(tmp_path):
    """A writable copy of the config, for tests that change it."""
    target = tmp_path / "config"
    shutil.copytree(ROOT / "config", target)
    return target


@pytest.fixture
def preparer(cfg):
    return cfg.user("dlee")


@pytest.fixture
def approver(cfg):
    return cfg.user("mreyes")


@pytest.fixture
def reconciler(cfg):
    return cfg.user("spatel")


@pytest.fixture
def conn(cfg):
    """An empty set of books: schema and reference data, no balances."""
    connection = db.connect()
    db.create_schema(connection, cfg)
    yield connection
    connection.close()


@pytest.fixture
def opened(conn, cfg):
    """Books with March 2026 opening balances posted."""
    ledger.post_opening_balances(conn, cfg, month_start("2026-03"))
    return conn
