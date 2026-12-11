"""Static sector map for the default universe (edit/extend as the watchlist grows). Unknown symbols -> OTHER."""
SECTOR = {
    "RELIANCE": "ENERGY", "ONGC": "ENERGY", "NTPC": "POWER", "POWERGRID": "POWER", "COALINDIA": "ENERGY",
    "TCS": "IT", "INFY": "IT", "HCLTECH": "IT", "WIPRO": "IT", "TECHM": "IT", "LTIM": "IT",
    "HDFCBANK": "BANK", "ICICIBANK": "BANK", "SBIN": "BANK", "AXISBANK": "BANK", "KOTAKBANK": "BANK",
    "BAJFINANCE": "FINANCE", "BAJAJFINSV": "FINANCE", "BHARTIARTL": "TELECOM", "ITC": "FMCG",
    "HINDUNILVR": "FMCG", "NESTLEIND": "FMCG", "LT": "INFRA", "MARUTI": "AUTO", "M&M": "AUTO",
    "SUNPHARMA": "PHARMA", "DRREDDY": "PHARMA", "CIPLA": "PHARMA", "TITAN": "CONSUMER",
    "TATASTEEL": "METAL", "JSWSTEEL": "METAL", "HINDALCO": "METAL", "ADANIPORTS": "INFRA", "ULTRACEMCO": "CEMENT",
}
SECTOR_INDEX = {"IT": "NIFTY IT", "AUTO": "NIFTY AUTO", "PHARMA": "NIFTY PHARMA", "FMCG": "NIFTY FMCG",
                "METAL": "NIFTY METAL", "BANK": "NIFTY BANK"}


def sector_of(symbol: str) -> str:
    return SECTOR.get(symbol, "OTHER")
