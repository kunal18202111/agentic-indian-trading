from tests.test_api import client  # noqa: F401  (fixture)


def test_market_reports_feed_status(client):
    m = client.get("/api/market").json()
    assert "feed" in m and "ok" in m["feed"] and "age_s" in m["feed"]
