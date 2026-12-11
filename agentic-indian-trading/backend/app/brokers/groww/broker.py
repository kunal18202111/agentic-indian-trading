"""Groww Trade API implementation of the Broker interface (intraday MIS cash equity, plus NSE F&O when an instrument master is attached).

Credentials come from the environment (GROWW_API_KEY + GROWW_TOTP_SECRET or GROWW_API_SECRET) - never from code.
Order placement is NEVER retried: any transport failure raises UncertainOrder and the caller reconciles through the
order book using the idempotency tag (Groww `order_reference_id`).

Response field names that the SDK docs do not pin down are read defensively (several candidate keys). They are
marked UNVERIFIED until the first real order has been observed; run scripts/groww_check.py and test with ONE share.
"""
from __future__ import annotations

import re
import threading
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional
from zoneinfo import ZoneInfo

from ...trading.types import Quote
from .fno import validate_order, parse_chain, margin_required, Chain
from ..base import (Broker, BrokerError, BrokerOrder, BrokerPosition, OrderRejected, OrderRequest, RateLimited,
                    SessionExpired, UncertainOrder)

IST = ZoneInfo("Asia/Kolkata")

_STATUS = {"COMPLETED": "COMPLETE", "EXECUTED": "COMPLETE", "FILLED": "COMPLETE", "COMPLETE": "COMPLETE",
           "CANCELLED": "CANCELLED", "CANCELED": "CANCELLED", "REJECTED": "REJECTED", "FAILED": "REJECTED",
           "TRIGGER_PENDING": "TRIGGER PENDING", "TRIGGER PENDING": "TRIGGER PENDING",
           "NEW": "OPEN", "OPEN": "OPEN", "ACKED": "OPEN", "APPROVED": "OPEN", "MODIFIED": "OPEN",
           "PARTIALLY_EXECUTED": "OPEN", "CANCELLATION_REQUESTED": "OPEN", "MODIFICATION_REQUESTED": "OPEN",
           "DELIVERY_AWAITED": "OPEN"}
_TYPE = {"MARKET": "ORDER_TYPE_MARKET", "LIMIT": "ORDER_TYPE_LIMIT", "SL": "ORDER_TYPE_STOP_LOSS",
         "SL-M": "ORDER_TYPE_STOP_LOSS_MARKET"}


def clean_tag(tag: str) -> str:
    """Groww order_reference_id: 8-20 alphanumeric characters."""
    t = re.sub(r"[^A-Za-z0-9]", "", tag)[:20]
    return t.ljust(8, "0")


def _first(d: Dict[str, Any], *keys: str, default: Any = None) -> Any:
    for k in keys:
        if k in d and d[k] not in (None, ""):
            return d[k]
    return default


def _ts(v: Any) -> Optional[datetime]:
    if not v:
        return None
    try:
        t = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
        return t if t.tzinfo else t.replace(tzinfo=IST)
    except ValueError:
        return None


def to_order(r: Dict[str, Any]) -> BrokerOrder:
    raw = str(_first(r, "order_status", "status", default="OPEN")).upper()
    return BrokerOrder(
        order_id=str(_first(r, "groww_order_id", "order_id")), symbol=str(_first(r, "trading_symbol", "symbol", default="")),
        side=str(_first(r, "transaction_type", default="")).upper(), qty=int(_first(r, "quantity", default=0)),
        status=_STATUS.get(raw, "OPEN"), filled_qty=int(_first(r, "filled_quantity", default=0) or 0),
        avg_price=float(_first(r, "average_fill_price", "average_price", "avg_price", default=0) or 0),
        tag=str(_first(r, "order_reference_id", "reference_id", default="")),
        order_type=str(_first(r, "order_type", default="")), price=_first(r, "price"),
        trigger_price=_first(r, "trigger_price"), message=str(_first(r, "remark", "message", default="")),
        ts=_ts(_first(r, "created_at", "order_timestamp", "exchange_time")))


class GrowwClient:
    """Rate-limited, error-mapped wrapper. Reads retried; writes never."""

    def __init__(self, groww_api: Any, per_sec: float = 5.0):
        self.g, self.per_sec, self._next, self._lock = groww_api, per_sec, 0.0, threading.Lock()
        from growwapi.groww import exceptions as gx
        self.gx = gx

    def _wait(self) -> None:
        with self._lock:
            now = time.monotonic()
            self._next = max(self._next, now) + 1.0 / self.per_sec
            delay = self._next - 1.0 / self.per_sec - now
        if delay > 0:
            time.sleep(delay)

    def read(self, fn: str, *a: Any, retries: int = 2, **kw: Any) -> Any:
        last: Optional[Exception] = None
        for i in range(retries + 1):
            self._wait()
            try:
                return getattr(self.g, fn)(*a, **kw)
            except self.gx.GrowwAPIAuthenticationException as e:
                raise SessionExpired(str(e)) from e
            except (self.gx.GrowwAPIBadRequestException, self.gx.GrowwAPINotFoundException,
                    self.gx.GrowwAPIAuthorisationException) as e:
                raise BrokerError(str(e)) from e
            except self.gx.GrowwAPIRateLimitException as e:
                last = RateLimited(str(e)); time.sleep(1.0 * (i + 1))
            except Exception as e:
                last = e; time.sleep(0.4 * (i + 1))
        raise BrokerError(f"{fn} failed after retries: {last}")

    def write(self, fn: str, **kw: Any) -> Any:
        self._wait()
        try:
            return getattr(self.g, fn)(**kw)
        except self.gx.GrowwAPIAuthenticationException as e:
            raise SessionExpired(str(e)) from e
        except (self.gx.GrowwAPIBadRequestException, self.gx.GrowwAPIAuthorisationException,
                self.gx.GrowwAPINotFoundException) as e:
            raise OrderRejected(str(e)) from e
        except self.gx.GrowwAPIRateLimitException as e:
            raise RateLimited(str(e)) from e
        except Exception as e:                       # timeouts, resets, unknown: outcome unknown
            raise UncertainOrder(f"{fn}: outcome unknown ({e})") from e


def login(api_key: str, totp_secret: str = "", api_secret: str = "") -> Any:
    """Official token flow only. TOTP secret = no daily approval; API secret = needs daily approval on Groww."""
    from growwapi import GrowwAPI
    if totp_secret:
        import pyotp
        token = GrowwAPI.get_access_token(api_key=api_key, totp=pyotp.TOTP(totp_secret).now())
    elif api_secret:
        token = GrowwAPI.get_access_token(api_key=api_key, secret=api_secret)
    else:
        raise BrokerError("set GROWW_TOTP_SECRET or GROWW_API_SECRET")
    return GrowwAPI(token)


class GrowwBroker(Broker):
    name = "groww"
    is_live = True

    def __init__(self, client: GrowwClient, master: Any = None, fno_product: str = "MIS"):
        self.c = client
        self.g = client.g
        self.master = master                      # InstrumentMaster -> enables F&O routing; None = cash equity only
        self.fno_product = fno_product            # "MIS" or "NRML"; proven with the read-only margin API before any order
        self._seg_of: Dict[str, str] = {}         # broker order id -> segment it was placed in

    # ---- segment routing ----
    def _is_fno(self, symbol: str) -> bool:
        return self.master is not None and self.master.is_fno(symbol)

    def _seg(self, symbol: str) -> str:
        return self.g.SEGMENT_FNO if self._is_fno(symbol) else self.g.SEGMENT_CASH

    def _product(self, symbol: str) -> str:
        return getattr(self.g, "PRODUCT_" + self.fno_product) if self._is_fno(symbol) else self.g.PRODUCT_MIS

    def _segs(self) -> List[str]:
        return [self.g.SEGMENT_CASH] + ([self.g.SEGMENT_FNO] if self.master is not None else [])

    def _order_seg(self, order_id: str) -> str:
        return self._seg_of.get(order_id, self.g.SEGMENT_CASH)

    # ---- account ----
    def profile(self) -> Dict[str, Any]:
        p = self.c.read("get_user_profile")
        return {"user_id": p.get("vendor_user_id"), "ucc": p.get("ucc"), "nse_enabled": p.get("nse_enabled"),
                "active_segments": p.get("active_segments", []), "broker": "groww"}

    def funds(self) -> float:
        return float(self.c.read("get_available_margin_details").get("clear_cash", 0.0))

    def equity_ready(self) -> List[str]:
        """Reasons this account cannot trade NSE cash equity (empty list = ready)."""
        p, why = self.c.read("get_user_profile"), []
        if not p.get("nse_enabled"):
            why.append("NSE segment not enabled on the Groww account")
        if "CASH" not in [s.upper() for s in p.get("active_segments", [])]:
            why.append(f"cash-equity segment not active (active: {p.get('active_segments')})")
        return why

    # ---- market data ----
    def quote(self, symbols: List[str]) -> Dict[str, Quote]:
        out: Dict[str, Quote] = {}
        now = datetime.now(IST)
        for i in range(0, len(symbols), 50):
            chunk = symbols[i:i + 50]
            keys = tuple(f"NSE_{s}" for s in chunk)
            r = self.c.read("get_ltp", exchange_trading_symbols=keys, segment=self.g.SEGMENT_CASH)
            for s in chunk:
                v = r.get(f"NSE_{s}")
                if v is None:
                    continue
                out[s] = Quote(s, float(v["ltp"] if isinstance(v, dict) else v), now, source="groww")
        return out

    # ---- orders ----
    def place_order(self, req: OrderRequest) -> str:
        if req.product != "MIS":
            raise OrderRejected("only MIS (intraday) is allowed")
        g = self.g
        seg = self._seg(req.symbol)
        if self._is_fno(req.symbol):
            ins = self.master.get(req.symbol)
            why = validate_order(ins, req.side, req.qty, req.price)
            if why:
                raise OrderRejected(why)
            if req.order_type == "MARKET":
                raise OrderRejected("market orders are not allowed on options (illiquid books); use a marketable LIMIT")
        if req.order_type not in _TYPE:
            raise OrderRejected(f"unsupported order type {req.order_type}")
        kw: Dict[str, Any] = dict(
            trading_symbol=req.symbol, quantity=req.qty, validity=g.VALIDITY_DAY, exchange=g.EXCHANGE_NSE,
            segment=seg, product=self._product(req.symbol), order_type=getattr(g, _TYPE[req.order_type]),
            transaction_type=g.TRANSACTION_TYPE_BUY if req.side == "BUY" else g.TRANSACTION_TYPE_SELL,
            order_reference_id=clean_tag(req.tag) if req.tag else None)
        if req.price is not None:
            kw["price"] = req.price
        if req.trigger_price is not None:
            kw["trigger_price"] = req.trigger_price
        r = self.c.write("place_order", **kw)
        oid = _first(r, "groww_order_id")
        if not oid:
            raise UncertainOrder(f"place_order returned no order id: {r}")
        self._seg_of[str(oid)] = seg
        return str(oid)

    def modify_order(self, order_id, price=None, trigger_price=None, qty=None) -> str:
        cur = self.get_order(order_id)
        kw: Dict[str, Any] = dict(groww_order_id=order_id, segment=self._order_seg(order_id),
                                  order_type=getattr(self.g, _TYPE.get(cur.order_type.replace("_", "-"), "ORDER_TYPE_LIMIT")),
                                  quantity=qty or cur.qty)
        if price is not None: kw["price"] = price
        if trigger_price is not None: kw["trigger_price"] = trigger_price
        self.c.write("modify_order", **kw)
        return order_id

    def cancel_order(self, order_id: str) -> None:
        self.c.write("cancel_order", groww_order_id=order_id, segment=self._order_seg(order_id))

    def get_order(self, order_id: str) -> BrokerOrder:
        d = self.c.read("get_order_detail", segment=self._order_seg(order_id), groww_order_id=order_id)
        if not d:
            raise OrderRejected(f"order {order_id} not found")
        return to_order(d)

    def orders(self) -> List[BrokerOrder]:
        out = []
        for seg in self._segs():
            page = 0
            while page < 10:
                r = self.c.read("get_order_list", page=page, page_size=50, segment=seg)
                rows = _first(r, "order_list", "orders", default=[]) or []
                for x in rows:
                    o = to_order(x)
                    self._seg_of[o.order_id] = seg
                    out.append(o)
                if len(rows) < 50:
                    break
                page += 1
        return out

    def find_by_tag(self, tag: str) -> Optional[BrokerOrder]:
        want = clean_tag(tag)
        for o in self.orders():
            if o.tag == want:
                return o
        return None

    def trades(self) -> List[Dict[str, Any]]:
        res = []
        for o in self.orders():
            if o.filled_qty:
                try:
                    r = self.c.read("get_trade_list_for_order", groww_order_id=o.order_id, segment=self._order_seg(o.order_id))
                    res += _first(r, "trade_list", "trades", default=[]) or []
                except BrokerError:
                    continue
        return res

    def positions(self) -> List[BrokerPosition]:
        out = []
        rows: List[Any] = []
        for seg in self._segs():
            rows += _first(self.c.read("get_positions_for_user", segment=seg), "positions", default=[]) or []
        for p in rows:
            q = int(_first(p, "quantity", "net_quantity", default=0) or 0)
            if q:
                out.append(BrokerPosition(str(_first(p, "trading_symbol", "symbol")), q,
                                          float(_first(p, "net_price", "average_price", "avg_price", default=0) or 0),
                                          product=str(_first(p, "product", default="MIS"))))
        return out

    def holdings(self) -> List[Dict[str, Any]]:
        r = self.c.read("get_holdings_for_user")
        return _first(r, "holdings", default=[]) or []

    # ---- protection via Groww OCO smart orders (intraday MIS): one stop-loss leg + one target leg, one cancels the other ----
    # Built from the installed SDK signature (growwapi create_smart_order / modify_smart_order / cancel_smart_order / get_smart_order).
    # The SDK documents the REQUEST shape but not the RESPONSE fields, so those are read defensively and are UNVERIFIED until one real
    # 1-share OCO has been observed (scripts/groww_check.py). When an OCO fires, the fill price/qty are taken from the order book.
    OCO_PREFIX = "oco_"

    def _oco_legs(self, side: str, stop: float, target: Optional[float]) -> Dict[str, Any]:
        g = self.g
        buf = 1.005 if side == "BUY" else 0.995
        legs: Dict[str, Any] = {"stop_loss": {"trigger_price": f"{stop:.2f}", "order_type": g.ORDER_TYPE_STOP_LOSS,
                                              "price": f"{stop * buf:.2f}"}}
        if target:
            legs["target"] = {"trigger_price": f"{target:.2f}", "order_type": g.ORDER_TYPE_LIMIT, "price": f"{target:.2f}"}
        return legs

    def place_protection(self, symbol: str, side: str, qty: int, stop: float, target: Optional[float] = None, tag: str = "") -> str:
        g = self.g
        if target is None:                                        # an OCO needs both legs; a lone stop is a plain SL order
            return super().place_protection(symbol, side, qty, stop, None, tag)
        signed = -qty if side == "BUY" else qty                   # net position: a long is +qty, a short is -qty
        if self._is_fno(symbol):
            why = validate_order(self.master.get(symbol), side, qty, None)
            if why:
                raise OrderRejected(why)
        r = self.c.write("create_smart_order", smart_order_type=g.SMART_ORDER_TYPE_OCO, segment=self._seg(symbol), trading_symbol=symbol,
                         quantity=qty, product_type=self._product(symbol), exchange=g.EXCHANGE_NSE, duration=g.VALIDITY_DAY,
                         reference_id=clean_tag(tag) if tag else None, net_position_quantity=signed,
                         transaction_type=g.TRANSACTION_TYPE_BUY if side == "BUY" else g.TRANSACTION_TYPE_SELL,
                         **self._oco_legs(side, stop, target))
        sid = _first(r, "smart_order_id", "id")
        if not sid:
            raise UncertainOrder(f"create_smart_order returned no smart_order_id: {r}")
        sid = str(sid)
        pid = sid if sid.startswith(self.OCO_PREFIX) else self.OCO_PREFIX + sid
        self._seg_of[pid] = self._seg(symbol)
        return pid

    def _raw_id(self, pid: str) -> str:
        return pid[len(self.OCO_PREFIX):] if pid.startswith(self.OCO_PREFIX) and not pid.startswith(self.OCO_PREFIX + self.OCO_PREFIX) else pid

    def modify_protection(self, pid: str, stop: Optional[float] = None, target: Optional[float] = None, side: str = "SELL") -> str:
        """Trail the stop in place with modify_smart_order (protection is never off the book). If that fails, cancel and recreate."""
        if not pid.startswith(self.OCO_PREFIX):
            return super().modify_protection(pid, stop, target, side)
        g = self.g
        cur = self.c.read("get_smart_order", segment=self._order_seg(pid), smart_order_type=g.SMART_ORDER_TYPE_OCO, smart_order_id=self._raw_id(pid))
        try:
            kw: Dict[str, Any] = {}
            if stop is not None:
                buf = 1.005 if side == "BUY" else 0.995
                kw["stop_loss"] = {"trigger_price": f"{stop:.2f}", "order_type": g.ORDER_TYPE_STOP_LOSS, "price": f"{stop * buf:.2f}"}
            if target is not None:
                kw["target"] = {"trigger_price": f"{target:.2f}", "order_type": g.ORDER_TYPE_LIMIT, "price": f"{target:.2f}"}
            self.c.write("modify_smart_order", smart_order_id=self._raw_id(pid), smart_order_type=g.SMART_ORDER_TYPE_OCO,
                         segment=self._order_seg(pid), **kw)
            return pid
        except (OrderRejected, UncertainOrder, BrokerError):
            if self._oco_state(cur) != "ACTIVE":                  # already triggered/finished: do not recreate
                raise
            qty = int(_first(cur, "quantity", default=0) or 0)
            symbol = str(_first(cur, "trading_symbol", default=""))
            tgt = target if target is not None else float(_first(cur.get("target", {}) or {}, "trigger_price", default=0) or 0) or None
            self.cancel_protection(pid)
            return self.place_protection(symbol, side, qty, stop if stop is not None else 0.0, tgt, tag="")

    def cancel_protection(self, pid: str) -> None:
        if not pid.startswith(self.OCO_PREFIX):
            return super().cancel_protection(pid)
        g = self.g
        self.c.write("cancel_smart_order", segment=self._order_seg(pid), smart_order_type=g.SMART_ORDER_TYPE_OCO, smart_order_id=self._raw_id(pid))

    @staticmethod
    def _oco_state(r: Dict[str, Any]) -> str:
        return str(_first(r, "status", "smart_order_status", default="ACTIVE")).upper()

    def get_protection(self, pid: str) -> BrokerOrder:
        if not pid.startswith(self.OCO_PREFIX):
            return super().get_protection(pid)
        g = self.g
        r = self.c.read("get_smart_order", segment=self._order_seg(pid), smart_order_type=g.SMART_ORDER_TYPE_OCO, smart_order_id=self._raw_id(pid))
        st = self._oco_state(r)
        symbol = str(_first(r, "trading_symbol", default=""))
        side = str(_first(r, "transaction_type", default="")).upper()
        qty = int(_first(r, "quantity", default=0) or 0)
        if st in ("COMPLETED", "TRIGGERED"):
            fq, px = self.resolve_exit_fill(symbol, side, since=_ts(_first(r, "created_at", "create_time")), qty=qty)
            status = "COMPLETE" if (st == "COMPLETED" and fq >= qty > 0) else "OPEN"      # TRIGGERED = leg sent, not yet filled
            return BrokerOrder(pid, symbol, side, qty, status, filled_qty=fq, avg_price=px)
        status = {"ACTIVE": "TRIGGER PENDING", "CANCELLED": "CANCELLED", "EXPIRED": "CANCELLED", "FAILED": "REJECTED"}.get(st, "TRIGGER PENDING")
        return BrokerOrder(pid, symbol, side, qty, status)

    def resolve_exit_fill(self, symbol: str, side: str, since: Optional[datetime], qty: int) -> tuple:
        """The OCO response does not pin down the fill fields, so read what actually executed from the order book."""
        fq, notional = 0, 0.0
        for o in self.orders():
            if o.symbol == symbol and o.side == side and o.filled_qty and (since is None or o.ts is None or o.ts >= since):
                take = min(o.filled_qty, qty - fq)
                if take <= 0:
                    break
                fq += take; notional += take * o.avg_price
        return fq, (notional / fq if fq else 0.0)

    # ---- F&O: entitlement, option chain, margin ----
    def fno_ready(self) -> List[str]:
        """Reasons F&O trading cannot work on this account right now (empty list = ready). Fails closed."""
        why: List[str] = []
        if self.master is None or len(self.master) == 0:
            return ["instrument master not loaded"]
        p = self.c.read("get_user_profile")
        if "FNO" not in [x.upper() for x in p.get("active_segments", [])]:
            why.append(f"F&O segment not active on the Groww account (active: {p.get('active_segments')})")
        try:
            exp = self.master.expiries("NIFTY")
            if not exp:
                why.append("no NIFTY expiries in the instrument master")
            else:
                parse_chain(self.c.read("get_option_chain", exchange=self.g.EXCHANGE_NSE, underlying="NIFTY", expiry_date=exp[0].isoformat()),
                            "NIFTY", exp[0].isoformat())
        except BrokerError as e:
            why.append(f"option chain / Greeks not available (needs the paid Groww data plan?): {e}")
        return why

    def option_chain(self, underlying: str, expiry: str) -> Chain:
        raw = self.c.read("get_option_chain", exchange=self.g.EXCHANGE_NSE, underlying=underlying, expiry_date=expiry)
        ch = parse_chain(raw, underlying, expiry)
        for c in ch.contracts:                               # Groww symbols are authoritative; fill gaps from the master
            if not c.symbol and self.master is not None:
                from datetime import date as _d
                ins = self.master.find(underlying, _d.fromisoformat(expiry), c.strike, c.kind)
                c.symbol = ins.symbol if ins else ""
        return ch

    def quote_options(self, symbols: List[str]) -> Dict[str, Quote]:
        out: Dict[str, Quote] = {}
        now = datetime.now(IST)
        for i in range(0, len(symbols), 50):
            chunk = symbols[i:i + 50]
            r = self.c.read("get_ltp", exchange_trading_symbols=tuple(f"NSE_{s}" for s in chunk), segment=self.g.SEGMENT_FNO)
            for s in chunk:
                v = r.get(f"NSE_{s}")
                if v is not None:
                    out[s] = Quote(s, float(v["ltp"] if isinstance(v, dict) else v), now, source="groww")
        return out

    def margin_check(self, legs: List[Dict[str, Any]]) -> Dict[str, Any]:
        """Ask Groww what these orders need (read-only; places nothing). legs: [{symbol, side, qty, price, order_type}].
        Returns {ok, required, available, reason}. Fails closed when the response cannot be understood."""
        g = self.g
        orders = [dict(trading_symbol=l["symbol"], transaction_type=g.TRANSACTION_TYPE_BUY if l["side"] == "BUY" else g.TRANSACTION_TYPE_SELL,
                       quantity=l["qty"], price=l.get("price") or 0, order_type=getattr(g, _TYPE[l.get("order_type", "LIMIT")]),
                       product=self._product(l["symbol"]), exchange=g.EXCHANGE_NSE) for l in legs]
        try:
            need = margin_required(self.c.read("get_order_margin_details", segment=g.SEGMENT_FNO, orders=orders))
        except BrokerError as e:
            return {"ok": False, "required": None, "available": None, "reason": f"margin API refused: {e}"}
        have = self.funds()
        if need is None:
            return {"ok": False, "required": None, "available": have, "reason": "margin response not understood - refusing"}
        return {"ok": need <= have, "required": need, "available": have, "reason": "" if need <= have else "insufficient margin"}

    def active_protections(self) -> List[str]:
        """Ids of ACTIVE OCO smart orders in every segment (used by the emergency flatten). Response field names are UNVERIFIED."""
        ids: List[str] = []
        g = self.g
        for seg in self._segs():
            try:
                r = self.c.read("get_smart_order_list", smart_order_type=g.SMART_ORDER_TYPE_OCO, segment=seg, status=g.SMART_ORDER_STATUS_ACTIVE)
            except BrokerError:
                continue
            for x in _first(r, "smart_orders", "orders", "smart_order_list", default=[]) or []:
                sid = _first(x, "smart_order_id", "id")
                if sid:
                    self._seg_of[self.OCO_PREFIX + str(sid)] = seg
                    ids.append(self.OCO_PREFIX + str(sid))
        return ids
