"""
Tests for the writable task and purchase-order endpoints.

These routes change in-memory stores in server/main.py. Each test starts from a
clean state through the autouse fixture below, so tests do not depend on order.
"""
import pytest

# conftest.py already adds server/ to sys.path; importing main here gives us the
# same module object the TestClient uses, so we can reset its stores directly.
import main as server_main


@pytest.fixture(autouse=True)
def reset_stores():
    """Restore the writable stores to their starting state before every test."""
    server_main.task_store.clear()
    server_main.next_task_id = 101
    server_main.purchase_order_store[:] = [dict(po) for po in server_main.purchase_orders]
    yield
    server_main.task_store.clear()
    server_main.purchase_order_store[:] = [dict(po) for po in server_main.purchase_orders]


def _first_backlog_id():
    """Return the ID of a backlog item. Taken from the data, not hardcoded."""
    return server_main.backlog_items[0]["id"]


VALID_PO = {
    "supplier_name": "Acme Components",
    "quantity": 100,
    "unit_cost": 12.5,
    "expected_delivery_date": "2026-01-15",
    "notes": "Rush order",
}


class TestTasksEndpoints:
    """Tests for /api/tasks."""

    def test_get_tasks_starts_empty(self, client):
        """Test that no API tasks exist before any are created."""
        response = client.get("/api/tasks")
        assert response.status_code == 200
        assert response.json() == []

    def test_create_task_returns_201_and_pending_status(self, client):
        """Test that a new task is created as pending with the next ID."""
        response = client.post(
            "/api/tasks",
            json={"title": "Check stock", "priority": "high", "dueDate": "2026-02-01"},
        )
        assert response.status_code == 201

        task = response.json()
        assert task["id"] == 101
        assert task["title"] == "Check stock"
        assert task["priority"] == "high"
        assert task["dueDate"] == "2026-02-01"
        assert task["status"] == "pending"

    def test_create_task_puts_newest_first(self, client):
        """Test that the newest task is first in the list, like the client's unshift()."""
        client.post("/api/tasks", json={"title": "First", "priority": "low", "dueDate": "2026-02-01"})
        client.post("/api/tasks", json={"title": "Second", "priority": "low", "dueDate": "2026-02-02"})

        titles = [t["title"] for t in client.get("/api/tasks").json()]
        assert titles == ["Second", "First"]

    def test_create_task_ids_do_not_collide_with_mock_tasks(self, client):
        """Test that API task IDs start above the frontend mock task IDs (1-4)."""
        task = client.post(
            "/api/tasks", json={"title": "X", "priority": "medium", "dueDate": "2026-02-01"}
        ).json()
        assert task["id"] > 4

    def test_create_task_rejects_invalid_priority(self, client):
        """Test that priority is limited to high, medium, or low."""
        response = client.post(
            "/api/tasks",
            json={"title": "Bad", "priority": "urgent", "dueDate": "2026-02-01"},
        )
        assert response.status_code == 422

    def test_toggle_task_switches_pending_and_completed(self, client):
        """Test that PATCH flips status each time it is called."""
        task_id = client.post(
            "/api/tasks", json={"title": "Toggle me", "priority": "low", "dueDate": "2026-02-01"}
        ).json()["id"]

        first = client.patch(f"/api/tasks/{task_id}")
        assert first.status_code == 200
        assert first.json()["status"] == "completed"

        second = client.patch(f"/api/tasks/{task_id}")
        assert second.json()["status"] == "pending"

    def test_toggle_nonexistent_task_returns_404(self, client):
        """Test that toggling an unknown task returns 404."""
        response = client.patch("/api/tasks/9999")
        assert response.status_code == 404
        assert "not found" in response.json()["detail"].lower()

    def test_delete_task_removes_it(self, client):
        """Test that a deleted task no longer appears in the list."""
        task_id = client.post(
            "/api/tasks", json={"title": "Delete me", "priority": "low", "dueDate": "2026-02-01"}
        ).json()["id"]

        response = client.delete(f"/api/tasks/{task_id}")
        assert response.status_code == 200
        assert client.get("/api/tasks").json() == []

    def test_delete_nonexistent_task_returns_404(self, client):
        """Test that deleting an unknown task returns 404."""
        response = client.delete("/api/tasks/9999")
        assert response.status_code == 404


class TestPurchaseOrderEndpoints:
    """Tests for /api/purchase-orders and the PO fields on /api/backlog."""

    def test_create_purchase_order_returns_201(self, client):
        """Test that a PO is created for a backlog item with a sequential ID."""
        backlog_id = _first_backlog_id()
        response = client.post(
            "/api/purchase-orders",
            json={**VALID_PO, "backlog_item_id": backlog_id},
        )
        assert response.status_code == 201

        po = response.json()
        assert po["id"] == "PO-0001"
        assert po["backlog_item_id"] == backlog_id
        assert po["supplier_name"] == "Acme Components"
        assert po["quantity"] == 100
        assert po["status"] == "Pending"
        assert po["notes"] == "Rush order"

    def test_create_purchase_order_for_unknown_backlog_item_returns_404(self, client):
        """Test that a PO cannot reference a backlog item that does not exist."""
        response = client.post(
            "/api/purchase-orders",
            json={**VALID_PO, "backlog_item_id": "does-not-exist"},
        )
        assert response.status_code == 404

    def test_duplicate_purchase_order_returns_400(self, client):
        """Test that a backlog item can have only one PO."""
        backlog_id = _first_backlog_id()
        client.post("/api/purchase-orders", json={**VALID_PO, "backlog_item_id": backlog_id})

        response = client.post(
            "/api/purchase-orders",
            json={**VALID_PO, "backlog_item_id": backlog_id},
        )
        assert response.status_code == 400
        assert "already has" in response.json()["detail"].lower()

    def test_zero_quantity_returns_400(self, client):
        """Test that a PO with zero quantity is rejected."""
        response = client.post(
            "/api/purchase-orders",
            json={**VALID_PO, "quantity": 0, "backlog_item_id": _first_backlog_id()},
        )
        assert response.status_code == 400

    def test_get_purchase_order_by_backlog_item(self, client):
        """Test that the PO can be fetched by its backlog item ID."""
        backlog_id = _first_backlog_id()
        created = client.post(
            "/api/purchase-orders",
            json={**VALID_PO, "backlog_item_id": backlog_id},
        ).json()

        response = client.get(f"/api/purchase-orders/{backlog_id}")
        assert response.status_code == 200
        assert response.json()["id"] == created["id"]

    def test_get_purchase_order_without_po_returns_404(self, client):
        """Test that fetching a PO for a backlog item with none returns 404."""
        response = client.get(f"/api/purchase-orders/{_first_backlog_id()}")
        assert response.status_code == 404

    def test_backlog_reports_purchase_order_id_after_create(self, client):
        """Test that /api/backlog exposes the new PO ID so the dashboard button flips to View PO."""
        backlog_id = _first_backlog_id()
        created = client.post(
            "/api/purchase-orders",
            json={**VALID_PO, "backlog_item_id": backlog_id},
        ).json()

        items = client.get("/api/backlog").json()
        item = next(i for i in items if i["id"] == backlog_id)
        assert item["has_purchase_order"] is True
        assert item["purchase_order_id"] == created["id"]

    def test_backlog_purchase_order_id_is_null_without_po(self, client):
        """Test that items without a PO report null and has_purchase_order false."""
        items = client.get("/api/backlog").json()
        assert all(item["purchase_order_id"] is None for item in items)
        assert all(item["has_purchase_order"] is False for item in items)
