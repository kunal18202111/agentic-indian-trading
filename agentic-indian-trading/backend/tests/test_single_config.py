"""Step 0 guard: there is ONE config source (TradingConfig); the options module reads it live, and no stray flat-script config remains."""
import pathlib

from app.config import Settings, TradingConfig
from app.options import paper as op


def test_options_settings_come_from_trading_config():
    view = TradingConfig().options_view()
    assert set(view) == set(op.DEFAULTS)                       # same keys: nothing silently falls back to a private default
    o = op.OptionsPaper(lambda: 15.0, lambda n: None, lambda n: 25000.0, lambda: view)
    assert o.cfg["max_loss_rs"] == 3500.0
    view["max_loss_rs"] = 1000.0                               # a change to the single config is seen on the next read
    assert o.cfg["max_loss_rs"] == 1000.0


def test_groww_is_the_primary_broker_and_live_broker_is_adapter_neutral():
    assert Settings().primary_broker == "groww"
    from app.trading.system import TradingSystem
    assert not hasattr(TradingSystem, "zerodha") and hasattr(TradingSystem, "get_broker")


def test_no_code_path_outside_the_package_is_imported():
    root = pathlib.Path(__file__).resolve().parents[1] / "app"
    for f in root.rglob("*.py"):
        text = f.read_text()
        assert "legacy_v1" not in text and "import groww_broker" not in text, f
