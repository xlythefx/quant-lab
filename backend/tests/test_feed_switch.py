"""Switching a rule to another price feed of the SAME coin keeps its open trade
(Dec 09, 2026): ATOMUSDT -> BYBIT.ATOMUSDT.P (or ATOMUSDT.P) carries the saved
state over, so the position still gets its exit. Anything else still starts flat."""
import pytest

from conftest import make_rule
from services import alerts_daemon
from services.live import live_store
from test_alerts_daemon import Scripted, _bars, _sig, dispatched  # noqa: F401 (fixture)


def _runner(monkeypatch, fake_sm, **rule):
    Scripted.script, Scripted.seen = {}, []
    monkeypatch.setattr(alerts_daemon, "get_strategy_class", lambda sid: Scripted)
    monkeypatch.setattr(alerts_daemon, "validate_rule", lambda r: [])
    r = alerts_daemon._HeadlessRunner(make_rule(name="ict-atom-bybit", **rule), fake_sm)
    r.strategy = Scripted({})
    return r


def _save_as(runner, old_symbol, state, last_bar, **rule_changes):
    old_rule = {**runner.rule, "symbol": old_symbol, **rule_changes}
    alerts_daemon.atomic_write_json(runner._path, {
        "key": alerts_daemon.state_key(old_rule), "rule_name": runner.name,
        "symbol": old_symbol, "last_bar": last_bar, "state": state})


def _activity():
    return [a["detail"] for a in live_store.get_activity(20)]


@pytest.mark.parametrize("old,new", [("ATOMUSDT", "BYBIT.ATOMUSDT.P"),
                                     ("ATOMUSDT", "ATOMUSDT.P"),
                                     ("BYBIT.ATOMUSDT.P", "ATOMUSDT")])
def test_feed_switch_keeps_the_open_trade_and_sends_its_exit(monkeypatch, fake_sm, dispatched, old, new):
    runner = _runner(monkeypatch, fake_sm, symbol=new)
    bars = _bars(30)
    _save_as(runner, old, {"pos": 1, "n": 500}, bars[24]["time"])
    exit_t = bars[-1]["time"]
    Scripted.script = {exit_t: [_sig("long", "exit", exit_t)]}
    runner._warm_up(bars)
    assert Scripted.seen == [b["time"] for b in bars[25:]]     # caught up on the new feed only
    assert runner._state["n"] == 505                            # restored, not rebuilt
    assert dispatched == [("long", "exit", exit_t)]             # the carried trade gets its exit
    assert any(f"price feed changed from {old} to {new}" in d and "open LONG" in d for d in _activity())
    saved = alerts_daemon.json.load(open(runner._path))
    assert saved["key"] == alerts_daemon.state_key(runner.rule) and saved["symbol"] == new


def test_feed_switch_while_flat_is_quiet_about_positions(monkeypatch, fake_sm, dispatched):
    runner = _runner(monkeypatch, fake_sm, symbol="BYBIT.KAVAUSDT.P")
    bars = _bars(10)
    _save_as(runner, "KAVAUSDT", {"pos": 0, "n": 7}, bars[-1]["time"])
    runner._warm_up(bars)
    assert runner._state["n"] == 7 and dispatched == []
    assert any("price feed changed" in d and "position" not in d for d in _activity())


@pytest.mark.parametrize("old,changes", [("LTCUSDT", {}),                       # another coin
                                         ("ATOMUSDT", {"params": {"x": 1}}),    # settings changed too
                                         ("ATOMUSDT", {"timeframe": "4h"})])
def test_anything_more_than_a_feed_switch_still_starts_flat(monkeypatch, fake_sm, dispatched, old, changes):
    runner = _runner(monkeypatch, fake_sm, symbol="BYBIT.ATOMUSDT.P")
    _save_as(runner, old, {"pos": 1, "n": 500}, 1, **changes)
    runner._warm_up(_bars(10))
    assert runner._state["pos"] == 0 and runner._state["n"] == 10
    assert any("settings changed while the strategy held a LONG" in d for d in _activity())


def test_saved_state_without_a_symbol_is_never_carried(monkeypatch, fake_sm, dispatched):
    runner = _runner(monkeypatch, fake_sm, symbol="BYBIT.ATOMUSDT.P")
    alerts_daemon.atomic_write_json(runner._path, {
        "key": alerts_daemon.state_key({**runner.rule, "symbol": "ATOMUSDT"}),
        "rule_name": runner.name, "last_bar": 1, "state": {"pos": 1}})
    runner._warm_up(_bars(10))
    assert runner._state["pos"] == 0
