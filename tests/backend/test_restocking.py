"""
Tests for the restocking recommendation and order endpoints.

Order placement writes to an in-memory store in server/main.py. The autouse
fixture clears that store before each test so tests do not depend on order.
"""
from datetime import date, timedelta

import pytest

import main as server_main


@pytest.fixture(autouse=True)
def reset_restock_store():
    """Start every test with no submitted restocking orders."""
    server_main.restock_order_store.clear()
    yield
    server_main.restock_order_store.clear()


def _inventory_by_sku(sku):
    return next(i for i in server_main.inventory_items if i["sku"] == sku)


class TestRestockRecommendations:
    """Tests for GET /api/restocking/recommendations."""

    def test_recommendations_respect_budget(self, client):
        """Test that the total cost never exceeds the budget, even when items are partly ordered."""
        for budget in [0, 1000, 5000, 12345.67]:
            data = client.get(f"/api/restocking/recommendations?budget={budget}").json()
            assert data["total_cost"] <= budget + 0.01
            assert data["remaining_budget"] >= -0.01

    def test_zero_budget_recommends_nothing(self, client):
        """Test that a zero budget returns an empty list."""
        data = client.get("/api/restocking/recommendations?budget=0").json()
        assert data["items"] == []
        assert data["total_cost"] == 0

    def test_recommendations_sorted_by_shortfall_descending(self, client):
        """Test that the largest shortfall is listed first."""
        items = client.get("/api/restocking/recommendations?budget=500000").json()["items"]
        shortfalls = [i["shortfall"] for i in items]
        assert shortfalls == sorted(shortfalls, reverse=True)

    def test_only_items_with_forecast_and_shortfall_are_recommended(self, client):
        """Test that every recommended SKU has a forecast and a positive shortfall."""
        demand = {d["item_sku"]: d for d in server_main.demand_forecasts}
        items = client.get("/api/restocking/recommendations?budget=500000").json()["items"]
        assert items, "expected at least one recommendation with a large budget"
        for item in items:
            assert item["sku"] in demand
            assert item["shortfall"] == demand[item["sku"]]["forecasted_demand"] - _inventory_by_sku(item["sku"])["quantity_on_hand"]
            assert item["shortfall"] > 0

    def test_covered_item_is_not_recommended(self, client):
        """Test that MTR-304 (on hand 60, forecast 35) is skipped because it is already covered."""
        items = client.get("/api/restocking/recommendations?budget=500000").json()["items"]
        assert "MTR-304" not in [i["sku"] for i in items]

    def test_warehouse_filter_limits_results(self, client):
        """Test that the warehouse filter returns only items from that warehouse."""
        items = client.get("/api/restocking/recommendations?budget=500000&warehouse=London").json()["items"]
        assert items
        assert all(i["warehouse"] == "London" for i in items)

    def test_all_warehouse_returns_every_warehouse(self, client):
        """Test that warehouse=all is the same as no filter."""
        unfiltered = client.get("/api/restocking/recommendations?budget=500000").json()["items"]
        all_filter = client.get("/api/restocking/recommendations?budget=500000&warehouse=all").json()["items"]
        assert [i["sku"] for i in unfiltered] == [i["sku"] for i in all_filter]

    def test_lead_time_comes_from_category_table(self, client):
        """Test that each recommendation's lead time matches its category in lead_times.json."""
        items = client.get("/api/restocking/recommendations?budget=500000").json()["items"]
        for item in items:
            assert item["lead_time_days"] == server_main.lead_times[item["category"]]

    def test_negative_budget_returns_422(self, client):
        """Test that a negative budget is rejected by validation."""
        response = client.get("/api/restocking/recommendations?budget=-5")
        assert response.status_code == 422


class TestRestockOrders:
    """Tests for POST and GET /api/restocking/orders."""

    def _order_payload(self, *lines, budget=500000, warehouse=None):
        payload = {"budget": budget, "items": [{"sku": sku, "quantity": qty} for sku, qty in lines]}
        if warehouse is not None:
            payload["warehouse"] = warehouse
        return payload

    def test_place_order_returns_201_with_lead_time_and_delivery(self, client):
        """Test that a submitted order has a lead time and an expected delivery date that matches it."""
        response = client.post(
            "/api/restocking/orders",
            json=self._order_payload(("WDG-001", 10)),
        )
        assert response.status_code == 201

        orders = response.json()
        assert len(orders) == 1
        order = orders[0]
        assert order["warehouse"] == "San Francisco"
        assert order["status"] == "Processing"
        assert order["item_count"] == 1
        assert order["lead_time_days"] == server_main.lead_times["Actuators"]

        expected = date.fromisoformat(order["order_date"]) + timedelta(days=order["lead_time_days"])
        assert order["expected_delivery"] == expected.isoformat()

    def test_order_is_split_per_warehouse(self, client):
        """Test that lines from different warehouses become separate orders."""
        response = client.post(
            "/api/restocking/orders",
            json=self._order_payload(("WDG-001", 10), ("BRG-102", 5), ("GSK-203", 20)),
        )
        assert response.status_code == 201

        orders = response.json()
        warehouses = sorted(o["warehouse"] for o in orders)
        assert warehouses == ["London", "San Francisco", "Tokyo"]
        assert sum(o["item_count"] for o in orders) == 3

    def test_lead_time_is_longest_item_in_order(self, client):
        """Test that one warehouse order uses the slowest item's lead time."""
        # Both items are in London. CTL-330 is Controllers (12 days), BRG-102 is Actuators (14 days).
        response = client.post(
            "/api/restocking/orders",
            json=self._order_payload(("BRG-102", 5), ("CTL-330", 2), warehouse="London"),
        )
        order = response.json()[0]
        assert order["lead_time_days"] == max(server_main.lead_times["Actuators"], server_main.lead_times["Controllers"])

    def test_server_ignores_client_prices(self, client):
        """Test that the price comes from inventory, not from the request."""
        payload = self._order_payload(("WDG-001", 10))
        payload["items"][0]["unit_price"] = 0.01  # Extra field the client should not be able to set
        payload["items"][0]["total_value"] = 0.01
        order = client.post("/api/restocking/orders", json=payload).json()[0]

        assert order["items"][0]["unit_price"] == _inventory_by_sku("WDG-001")["unit_cost"]
        assert order["total_value"] == round(10 * _inventory_by_sku("WDG-001")["unit_cost"], 2)

    def test_order_over_budget_returns_400(self, client):
        """Test that an order costing more than the budget is rejected."""
        response = client.post(
            "/api/restocking/orders",
            json=self._order_payload(("WDG-001", 1000), budget=100),
        )
        assert response.status_code == 400
        assert "exceeds budget" in response.json()["detail"]
        assert server_main.restock_order_store == []

    def test_unknown_sku_returns_404(self, client):
        """Test that an order for a SKU not in inventory is rejected."""
        response = client.post("/api/restocking/orders", json=self._order_payload(("NOPE-999", 1)))
        assert response.status_code == 404

    def test_duplicate_sku_returns_400(self, client):
        """Test that the same SKU cannot appear twice in one order."""
        response = client.post(
            "/api/restocking/orders",
            json=self._order_payload(("WDG-001", 5), ("WDG-001", 5)),
        )
        assert response.status_code == 400

    def test_zero_quantity_returns_422(self, client):
        """Test that a line quantity must be greater than zero."""
        response = client.post("/api/restocking/orders", json=self._order_payload(("WDG-001", 0)))
        assert response.status_code == 422

    def test_placed_orders_are_listed(self, client):
        """Test that submitted orders appear in GET /api/restocking/orders."""
        client.post("/api/restocking/orders", json=self._order_payload(("WDG-001", 3)))
        listed = client.get("/api/restocking/orders").json()
        assert len(listed) == 1
        assert listed[0]["order_number"] == "RST-0001"

    def test_warehouse_filter_on_listed_orders(self, client):
        """Test that the warehouse filter on GET returns only that warehouse's orders."""
        client.post(
            "/api/restocking/orders",
            json=self._order_payload(("WDG-001", 3), ("BRG-102", 2)),
        )
        london = client.get("/api/restocking/orders?warehouse=London").json()
        assert [o["warehouse"] for o in london] == ["London"]

    def test_submitting_orders_does_not_change_dashboard_totals(self, client):
        """Test that restocking orders stay separate from the main orders used by the dashboard."""
        before = client.get("/api/dashboard/summary").json()
        client.post("/api/restocking/orders", json=self._order_payload(("WDG-001", 10)))
        after = client.get("/api/dashboard/summary").json()
        assert before == after


class TestRestockingData:
    """Checks on the mock data the restocking feature depends on."""

    def test_inventory_ids_are_unique(self):
        """Test that the new inventory rows did not reuse an existing ID."""
        ids = [i["id"] for i in server_main.inventory_items]
        assert len(ids) == len(set(ids))

    def test_every_inventory_category_has_a_lead_time(self):
        """Test that each inventory category has a lead time, so none falls back silently."""
        categories = {i["category"] for i in server_main.inventory_items}
        missing = categories - set(server_main.lead_times)
        assert not missing, f"categories without lead time: {missing}"
