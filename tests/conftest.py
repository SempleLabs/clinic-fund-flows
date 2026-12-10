import shutil
from pathlib import Path

import pytest

from clinic_fund_flows import daily, db, ledger
from clinic_fund_flows.config import load_config
from clinic_fund_flows.generator import generate
from clinic_fund_flows.monthend import run_month_end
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


@pytest.fixture(scope="session")
def clean_cfg(cfg):
    """The same config with none of the planted exceptions."""
    simulation = cfg.simulation.model_copy(update={"injected_exceptions": []})
    return cfg.model_copy(update={"simulation": simulation})


def _run_march(cfg):
    connection = db.connect()
    db.create_schema(connection, cfg)
    ledger.post_opening_balances(connection, cfg, month_start("2026-03"))
    generate(connection, cfg, "2026-03", 42)
    daily.run_month(connection, cfg, "2026-03", cfg.user("dlee"), cfg.user("mreyes"), cfg.user("spatel"))
    return connection


def _copy(source):
    target = db.connect()
    source.backup(target)
    return target


@pytest.fixture(scope="session")
def _march(cfg):
    return _run_march(cfg)


@pytest.fixture(scope="session")
def _clean_march(clean_cfg):
    return _run_march(clean_cfg)


@pytest.fixture
def march(_march):
    """March 2026 with every day run and the planted exceptions open. A fresh copy per test."""
    return _copy(_march)


@pytest.fixture
def clean_march(_clean_march):
    """March 2026 with every day run and nothing wrong."""
    return _copy(_clean_march)


@pytest.fixture
def ready(clean_march, clean_cfg):
    """A clean March with month-end posted, so the close should pass."""
    run_month_end(clean_march, clean_cfg, "2026-03")
    return clean_march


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
