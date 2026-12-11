"""Fake Groww client for offline tests of the live workflow."""
import data

class FakeGroww:
    EXCHANGE_NSE="NSE"; SEGMENT_CASH="CASH"; PRODUCT_CNC="CNC"; PRODUCT_MIS="MIS"; VALIDITY_DAY="DAY"
    ORDER_TYPE_LIMIT="LIMIT"; TRANSACTION_TYPE_BUY="BUY"; TRANSACTION_TYPE_SELL="SELL"
    SMART_ORDER_TYPE_GTT="GTT"; TRIGGER_DIRECTION_DOWN="DOWN"
    CANDLE_INTERVAL_MIN_30="30minute"; CANDLE_INTERVAL_DAY="1day"
    def __init__(self): self.calls=[]
    def get_historical_candles(self, exchange, segment, groww_symbol, start_time, end_time, candle_interval):
        sym=groww_symbol.split("-",1)[1]
        df=data.demo(sym, 900)
        s,e=start_time[:10],end_time[:10]
        df=df.loc[s:e]
        return {"candles":[[str(i.date())+"T00:00:00",r.open,r.high,r.low,r.close,r.volume,None] for i,r in df.iterrows()]}
    def get_ltp(self, segment, exchange_trading_symbols):
        sym=exchange_trading_symbols.split("_",1)[1]
        return {exchange_trading_symbols: float(data.demo(sym,900).close.iloc[-1])}
    def place_order(self, **k): self.calls.append(("place_order",k)); return {"groww_order_id":"GMK123","order_status":"OPEN","order_reference_id":k["order_reference_id"],"remark":""}
    def get_order_status(self, groww_order_id, segment): return {"order_status":"EXECUTED"}
    def create_smart_order(self, **k): self.calls.append(("gtt",k)); return {"smart_order_id":"gtt_1","status":"ACTIVE"}
    def cancel_smart_order(self, **k): self.calls.append(("cancel_gtt",k)); return {}
    def cancel_order(self, **k): self.calls.append(("cancel",k)); return {}
