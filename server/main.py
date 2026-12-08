from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from typing import List, Optional, Literal
from datetime import date, timedelta
from pydantic import BaseModel
from mock_data import inventory_items, orders, demand_forecasts, backlog_items, spending_summary, monthly_spending, category_spending, recent_transactions, purchase_orders, lead_times
import math
from pydantic import Field

# Writable in-memory copies of the mock data. Created and changed by the POST/PATCH/DELETE
# routes below. The JSON files are never written, so every change is lost on restart.
# Copies are made so the originals loaded from mock_data stay unchanged.
purchase_order_store = [dict(po) for po in purchase_orders]
# Restocking orders are new in this session, so they have no seed data. They are kept
# apart from the main `orders` list, which drives dashboard totals, so submitting a
# restocking order does not change any existing dashboard or report figures.
restock_order_store = []
task_store = []
# Tasks start at 101 because the frontend's mock tasks (in useAuth.js) use IDs 1-4.
# Using the same ID space would make toggle/delete hit the wrong task.
next_task_id = 101

app = FastAPI(title="Factory Inventory Management System")

# Quarter mapping for date filtering
QUARTER_MAP = {
    'Q1-2025': ['2025-01', '2025-02', '2025-03'],
    'Q2-2025': ['2025-04', '2025-05', '2025-06'],
    'Q3-2025': ['2025-07', '2025-08', '2025-09'],
    'Q4-2025': ['2025-10', '2025-11', '2025-12']
}

def filter_by_month(items: list, month: Optional[str]) -> list:
    """Filter items by month/quarter based on order_date field"""
    if not month or month == 'all':
        return items

    if month.startswith('Q'):
        # Handle quarters
        if month in QUARTER_MAP:
            months = QUARTER_MAP[month]
            return [item for item in items if any(m in item.get('order_date', '') for m in months)]
    else:
        # Direct month match
        return [item for item in items if month in item.get('order_date', '')]

    return items

def apply_filters(items: list, warehouse: Optional[str] = None, category: Optional[str] = None,
                 status: Optional[str] = None) -> list:
    """Apply common filters to a list of items"""
    filtered = items

    if warehouse and warehouse != 'all':
        filtered = [item for item in filtered if item.get('warehouse') == warehouse]

    if category and category != 'all':
        filtered = [item for item in filtered if item.get('category', '').lower() == category.lower()]

    if status and status != 'all':
        filtered = [item for item in filtered if item.get('status', '').lower() == status.lower()]

    return filtered

# CORS middleware
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Data models
class InventoryItem(BaseModel):
    id: str
    sku: str
    name: str
    category: str
    warehouse: str
    quantity_on_hand: int
    reorder_point: int
    unit_cost: float
    location: str
    last_updated: str

class Order(BaseModel):
    id: str
    order_number: str
    customer: str
    items: List[dict]
    status: str
    order_date: str
    expected_delivery: str
    total_value: float
    actual_delivery: Optional[str] = None
    warehouse: Optional[str] = None
    category: Optional[str] = None

class DemandForecast(BaseModel):
    id: str
    item_sku: str
    item_name: str
    current_demand: int
    forecasted_demand: int
    trend: str
    period: str

class BacklogItem(BaseModel):
    id: str
    order_id: str
    item_sku: str
    item_name: str
    quantity_needed: int
    quantity_available: int
    days_delayed: int
    priority: str
    has_purchase_order: Optional[bool] = False
    # The dashboard checks this ID to choose between "Create PO" and "View PO".
    # has_purchase_order alone cannot drive that, because the modal needs the PO's ID.
    purchase_order_id: Optional[str] = None

class PurchaseOrder(BaseModel):
    id: str
    backlog_item_id: str
    supplier_name: str
    quantity: int
    unit_cost: float
    expected_delivery_date: str
    status: str
    created_date: str
    notes: Optional[str] = None

class CreatePurchaseOrderRequest(BaseModel):
    backlog_item_id: str
    supplier_name: str
    quantity: int
    unit_cost: float
    expected_delivery_date: str
    notes: Optional[str] = None

class RestockRecommendation(BaseModel):
    sku: str
    name: str
    warehouse: str
    category: str
    shortfall: int          # Units short of forecasted demand before any budget limit
    quantity: int           # Units recommended after the budget limit
    unit_cost: float
    line_total: float
    lead_time_days: int

class RestockRecommendationResponse(BaseModel):
    budget: float
    total_cost: float
    remaining_budget: float
    items: List[RestockRecommendation]

class RestockOrderLine(BaseModel):
    sku: str
    quantity: int = Field(gt=0)

class CreateRestockOrderRequest(BaseModel):
    budget: float = Field(ge=0)
    warehouse: Optional[str] = None
    items: List[RestockOrderLine]

class RestockOrder(BaseModel):
    id: str
    order_number: str
    warehouse: Optional[str]
    order_date: str
    lead_time_days: int     # Longest lead time among the order's items
    expected_delivery: str
    status: str
    item_count: int
    total_value: float
    items: List[dict]

class Task(BaseModel):
    id: int
    title: str
    # Field names match the shape TasksModal.vue and useAuth.js already use (dueDate, not due_date).
    priority: Literal['high', 'medium', 'low']
    dueDate: str
    status: Literal['pending', 'completed']

class CreateTaskRequest(BaseModel):
    title: str
    priority: Literal['high', 'medium', 'low']
    dueDate: str

# API endpoints
@app.get("/")
def root():
    return {"message": "Factory Inventory Management System API", "version": "1.0.0"}

@app.get("/api/inventory", response_model=List[InventoryItem])
def get_inventory(
    warehouse: Optional[str] = None,
    category: Optional[str] = None
):
    """Get all inventory items with optional filtering"""
    return apply_filters(inventory_items, warehouse, category)

@app.get("/api/inventory/{item_id}", response_model=InventoryItem)
def get_inventory_item(item_id: str):
    """Get a specific inventory item"""
    item = next((item for item in inventory_items if item["id"] == item_id), None)
    if not item:
        raise HTTPException(status_code=404, detail="Item not found")
    return item

@app.get("/api/orders", response_model=List[Order])
def get_orders(
    warehouse: Optional[str] = None,
    category: Optional[str] = None,
    status: Optional[str] = None,
    month: Optional[str] = None
):
    """Get all orders with optional filtering"""
    filtered_orders = apply_filters(orders, warehouse, category, status)
    filtered_orders = filter_by_month(filtered_orders, month)
    return filtered_orders

@app.get("/api/orders/{order_id}", response_model=Order)
def get_order(order_id: str):
    """Get a specific order"""
    order = next((order for order in orders if order["id"] == order_id), None)
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")
    return order

@app.get("/api/demand", response_model=List[DemandForecast])
def get_demand_forecasts():
    """Get demand forecasts"""
    return demand_forecasts

@app.get("/api/backlog", response_model=List[BacklogItem])
def get_backlog():
    """Get backlog items with purchase order status"""
    # Add has_purchase_order flag to each backlog item
    result = []
    for item in backlog_items:
        item_dict = dict(item)
        # Look up the PO in the writable store so POs created this session show up here
        po = next((po for po in purchase_order_store if po["backlog_item_id"] == item["id"]), None)
        item_dict["has_purchase_order"] = po is not None
        item_dict["purchase_order_id"] = po["id"] if po else None
        result.append(item_dict)
    return result

@app.get("/api/dashboard/summary")
def get_dashboard_summary(
    warehouse: Optional[str] = None,
    category: Optional[str] = None,
    status: Optional[str] = None,
    month: Optional[str] = None
):
    """Get summary statistics for dashboard with optional filtering"""
    # Filter inventory
    filtered_inventory = apply_filters(inventory_items, warehouse, category)

    # Filter orders
    filtered_orders = apply_filters(orders, warehouse, category, status)
    filtered_orders = filter_by_month(filtered_orders, month)

    total_inventory_value = sum(item["quantity_on_hand"] * item["unit_cost"] for item in filtered_inventory)
    low_stock_items = len([item for item in filtered_inventory if item["quantity_on_hand"] <= item["reorder_point"]])
    pending_orders = len([order for order in filtered_orders if order["status"] in ["Processing", "Backordered"]])
    total_backlog_items = len(backlog_items)

    return {
        "total_inventory_value": round(total_inventory_value, 2),
        "low_stock_items": low_stock_items,
        "pending_orders": pending_orders,
        "total_backlog_items": total_backlog_items,
        "total_orders_value": sum(order["total_value"] for order in filtered_orders)
    }

@app.get("/api/spending/summary")
def get_spending_summary():
    """Get spending summary statistics"""
    return spending_summary

@app.get("/api/spending/monthly")
def get_monthly_spending():
    """Get monthly spending breakdown"""
    return monthly_spending

@app.get("/api/spending/categories")
def get_category_spending():
    """Get spending by category"""
    return category_spending

@app.get("/api/spending/transactions")
def get_recent_transactions():
    """Get recent transactions"""
    return recent_transactions

@app.get("/api/reports/quarterly")
def get_quarterly_reports():
    """Get quarterly performance reports"""
    # Calculate quarterly statistics from orders
    quarters = {}

    for order in orders:
        order_date = order.get('order_date', '')
        # Determine quarter
        if '2025-01' in order_date or '2025-02' in order_date or '2025-03' in order_date:
            quarter = 'Q1-2025'
        elif '2025-04' in order_date or '2025-05' in order_date or '2025-06' in order_date:
            quarter = 'Q2-2025'
        elif '2025-07' in order_date or '2025-08' in order_date or '2025-09' in order_date:
            quarter = 'Q3-2025'
        elif '2025-10' in order_date or '2025-11' in order_date or '2025-12' in order_date:
            quarter = 'Q4-2025'
        else:
            continue

        if quarter not in quarters:
            quarters[quarter] = {
                'quarter': quarter,
                'total_orders': 0,
                'total_revenue': 0,
                'delivered_orders': 0,
                'avg_order_value': 0
            }

        quarters[quarter]['total_orders'] += 1
        quarters[quarter]['total_revenue'] += order.get('total_value', 0)
        if order.get('status') == 'Delivered':
            quarters[quarter]['delivered_orders'] += 1

    # Calculate averages and fulfillment rate
    result = []
    for q, data in quarters.items():
        if data['total_orders'] > 0:
            data['avg_order_value'] = round(data['total_revenue'] / data['total_orders'], 2)
            data['fulfillment_rate'] = round((data['delivered_orders'] / data['total_orders']) * 100, 1)
        result.append(data)

    # Sort by quarter
    result.sort(key=lambda x: x['quarter'])
    return result

@app.get("/api/reports/monthly-trends")
def get_monthly_trends():
    """Get month-over-month trends"""
    months = {}

    for order in orders:
        order_date = order.get('order_date', '')
        if not order_date:
            continue

        # Extract month (format: YYYY-MM-DD)
        month = order_date[:7]  # Gets YYYY-MM

        if month not in months:
            months[month] = {
                'month': month,
                'order_count': 0,
                'revenue': 0,
                'delivered_count': 0
            }

        months[month]['order_count'] += 1
        months[month]['revenue'] += order.get('total_value', 0)
        if order.get('status') == 'Delivered':
            months[month]['delivered_count'] += 1

    # Convert to list and sort
    result = list(months.values())
    result.sort(key=lambda x: x['month'])
    return result

@app.get("/api/tasks", response_model=List[Task])
def get_tasks():
    """Get all tasks created through the API (mock tasks live in the frontend)"""
    return task_store

@app.post("/api/tasks", response_model=Task, status_code=201)
def create_task(req: CreateTaskRequest):
    """Create a task. Starts as pending and gets the next ID from the counter."""
    global next_task_id
    task = Task(id=next_task_id, title=req.title, priority=req.priority,
                dueDate=req.dueDate, status='pending')
    next_task_id += 1
    task_store.insert(0, task.model_dump())  # Newest first, matching the client's unshift()
    return task

@app.delete("/api/tasks/{task_id}")
def delete_task(task_id: int):
    """Delete a task by ID"""
    index = next((i for i, t in enumerate(task_store) if t["id"] == task_id), None)
    if index is None:
        raise HTTPException(status_code=404, detail="Task not found")
    task_store.pop(index)
    return {"id": task_id, "deleted": True}

@app.patch("/api/tasks/{task_id}", response_model=Task)
def toggle_task(task_id: int):
    """Toggle a task between pending and completed.

    Non-obvious: this is a toggle, not a set. The client sends no body and
    expects the new state back, mirroring the mock-task toggle in App.vue.
    """
    task = next((t for t in task_store if t["id"] == task_id), None)
    if task is None:
        raise HTTPException(status_code=404, detail="Task not found")
    task["status"] = "completed" if task["status"] == "pending" else "pending"
    return task

@app.get("/api/purchase-orders/{backlog_item_id}", response_model=PurchaseOrder)
def get_purchase_order_by_backlog_item(backlog_item_id: str):
    """Get the purchase order for a backlog item (one PO per backlog item)"""
    po = next((po for po in purchase_order_store if po["backlog_item_id"] == backlog_item_id), None)
    if not po:
        raise HTTPException(status_code=404, detail="Purchase order not found")
    return po

@app.post("/api/purchase-orders", response_model=PurchaseOrder, status_code=201)
def create_purchase_order(req: CreatePurchaseOrderRequest):
    """Create a purchase order for a backlog item. Each backlog item may have only one PO."""
    if not any(item["id"] == req.backlog_item_id for item in backlog_items):
        raise HTTPException(status_code=404, detail="Backlog item not found")
    if any(po["backlog_item_id"] == req.backlog_item_id for po in purchase_order_store):
        raise HTTPException(status_code=400, detail="Backlog item already has a purchase order")
    if req.quantity <= 0:
        raise HTTPException(status_code=400, detail="Quantity must be greater than zero")

    # IDs are PO-0001, PO-0002, ... Using the store length is safe only because
    # POs are never deleted. If a delete route is added, switch to a max-based or counter ID.
    po = PurchaseOrder(
        id=f"PO-{len(purchase_order_store) + 1:04d}",
        backlog_item_id=req.backlog_item_id,
        supplier_name=req.supplier_name,
        quantity=req.quantity,
        unit_cost=req.unit_cost,
        expected_delivery_date=req.expected_delivery_date,
        status="Pending",  # Assumed default; the seed data has no POs to confirm the vocabulary
        created_date=date.today().isoformat(),
        notes=req.notes,
    )
    purchase_order_store.append(po.model_dump())
    return po

def _lead_time_for(category: str) -> int:
    """Lead time in days for a category.

    Categories missing from lead_times.json fall back to the longest known lead time.
    Using the longest value keeps unknown categories from showing unrealistically fast delivery.
    """
    return lead_times.get(category, max(lead_times.values()))

def _build_restock_recommendations(budget: float, warehouse: Optional[str]) -> tuple:
    """Pick items to restock, largest shortfall first, until the budget runs out.

    Only items that have a demand forecast are considered. Demand is keyed by SKU, and
    most forecast SKUs have no inventory row, so those items are skipped.
    Shortfall = forecasted demand minus units on hand. Items at or above forecast are skipped.
    """
    demand_by_sku = {d["item_sku"]: d for d in demand_forecasts}

    candidates = []
    for item in inventory_items:
        if warehouse and warehouse != 'all' and item["warehouse"] != warehouse:
            continue
        forecast = demand_by_sku.get(item["sku"])
        if not forecast:
            continue
        shortfall = forecast["forecasted_demand"] - item["quantity_on_hand"]
        if shortfall > 0:
            candidates.append((item, shortfall))

    candidates.sort(key=lambda c: c[1], reverse=True)

    remaining = budget
    recommendations = []
    for item, shortfall in candidates:
        # Round down to whole units so the order never exceeds the remaining budget.
        # A partial quantity is allowed: if the budget runs out mid-list, the last item is partly ordered.
        affordable = math.floor(remaining / item["unit_cost"]) if item["unit_cost"] > 0 else shortfall
        quantity = min(shortfall, affordable)
        if quantity <= 0:
            continue
        line_total = round(quantity * item["unit_cost"], 2)
        # Round the running budget to cents. Without this, float error can leave a tiny
        # negative remainder and wrongly block the next line.
        remaining = round(remaining - line_total, 2)
        recommendations.append(RestockRecommendation(
            sku=item["sku"],
            name=item["name"],
            warehouse=item["warehouse"],
            category=item["category"],
            shortfall=shortfall,
            quantity=quantity,
            unit_cost=item["unit_cost"],
            line_total=line_total,
            lead_time_days=_lead_time_for(item["category"]),
        ))
    return recommendations, remaining

@app.get("/api/restocking/recommendations", response_model=RestockRecommendationResponse)
def get_restock_recommendations(
    budget: float = Query(ge=0),
    warehouse: Optional[str] = None
):
    """Recommend restocking quantities for the given budget and warehouse filter"""
    items, remaining = _build_restock_recommendations(budget, warehouse)
    return RestockRecommendationResponse(
        budget=budget,
        total_cost=round(budget - remaining, 2),
        remaining_budget=remaining,
        items=items,
    )

@app.post("/api/restocking/orders", response_model=List[RestockOrder], status_code=201)
def place_restock_order(req: CreateRestockOrderRequest):
    """Submit a restocking order. Creates one order per warehouse in the request.

    Prices and lead times are looked up on the server. Client-sent prices are ignored,
    so the budget check cannot be bypassed by editing the request.
    """
    seen_skus = set()
    lines_by_warehouse = {}
    total = 0.0

    for line in req.items:
        if line.sku in seen_skus:
            raise HTTPException(status_code=400, detail=f"Duplicate SKU in request: {line.sku}")
        seen_skus.add(line.sku)

        item = next((i for i in inventory_items if i["sku"] == line.sku), None)
        if not item:
            raise HTTPException(status_code=404, detail=f"SKU not found: {line.sku}")
        if req.warehouse and req.warehouse != 'all' and item["warehouse"] != req.warehouse:
            raise HTTPException(status_code=400, detail=f"{line.sku} is not in warehouse {req.warehouse}")

        line_total = round(line.quantity * item["unit_cost"], 2)
        total += line_total
        lines_by_warehouse.setdefault(item["warehouse"], []).append({
            "sku": item["sku"],
            "name": item["name"],
            "category": item["category"],
            "quantity": line.quantity,
            "unit_price": item["unit_cost"],
            "line_total": line_total,
            "lead_time_days": _lead_time_for(item["category"]),
        })

    if round(total, 2) > req.budget:
        raise HTTPException(
            status_code=400,
            detail=f"Order total {round(total, 2)} exceeds budget {req.budget}"
        )

    order_date = date.today()
    created = []
    for warehouse, lines in lines_by_warehouse.items():
        # Each warehouse ships separately, so its delivery date is set by its slowest item.
        lead_time = max(line["lead_time_days"] for line in lines)
        number = len(restock_order_store) + 1
        order = RestockOrder(
            id=str(number),
            order_number=f"RST-{number:04d}",
            warehouse=warehouse,
            order_date=order_date.isoformat(),
            lead_time_days=lead_time,
            expected_delivery=(order_date + timedelta(days=lead_time)).isoformat(),
            status="Processing",  # Reuses an existing status so the Orders tab translates it
            item_count=len(lines),
            total_value=round(sum(line["line_total"] for line in lines), 2),
            items=lines,
        )
        restock_order_store.append(order.model_dump())
        created.append(order)
    return created

@app.get("/api/restocking/orders", response_model=List[RestockOrder])
def get_restock_orders(warehouse: Optional[str] = None):
    """Get submitted restocking orders, optionally filtered by warehouse"""
    if not warehouse or warehouse == 'all':
        return restock_order_store
    return [o for o in restock_order_store if o["warehouse"] == warehouse]

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8001)
