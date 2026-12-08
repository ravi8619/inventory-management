<template>
  <div class="restocking">
    <div class="page-header">
      <h2>Restocking</h2>
      <p>Set a budget to see recommended items to restock, then place an order.</p>
    </div>

    <div class="card budget-card">
      <div class="budget-row">
        <label for="budget-slider" class="budget-label">Budget</label>
        <input
          id="budget-slider"
          type="range"
          min="0"
          max="500000"
          step="5000"
          v-model.number="budget"
          class="budget-slider"
          @change="loadRecommendations"
        />
        <span class="budget-value">{{ currencySymbol }}{{ budget.toLocaleString() }}</span>
      </div>
    </div>

    <div v-if="loading" class="loading">Loading...</div>
    <div v-else-if="error" class="error">{{ error }}</div>
    <div v-else>
      <div class="stats-grid">
        <div class="stat-card info">
          <div class="stat-label">Total Cost</div>
          <div class="stat-value">{{ currencySymbol }}{{ totalCost.toLocaleString() }}</div>
        </div>
        <div class="stat-card success">
          <div class="stat-label">Remaining Budget</div>
          <div class="stat-value">{{ currencySymbol }}{{ remainingBudget.toLocaleString() }}</div>
        </div>
        <div class="stat-card warning">
          <div class="stat-label">Items</div>
          <div class="stat-value">{{ items.length }}</div>
        </div>
      </div>

      <div class="card">
        <div class="card-header header-row">
          <h3 class="card-title">Recommended Items ({{ items.length }})</h3>
          <button
            class="place-btn"
            :disabled="loading || submitting || items.length === 0"
            @click="placeOrder"
          >
            {{ submitting ? 'Placing...' : 'Place Order' }}
          </button>
        </div>

        <div v-if="submitError" class="inline-error">{{ submitError }}</div>
        <div v-if="placedOrders.length" class="inline-success">
          <strong>Order placed.</strong>
          <ul class="placed-list">
            <li v-for="order in placedOrders" :key="order.id">
              {{ order.order_number }} ({{ order.warehouse }}) - expected delivery {{ formatDate(order.expected_delivery) }}
            </li>
          </ul>
          <span>The order appears in Orders &gt; Submitted Orders.</span>
        </div>

        <div v-if="items.length === 0" class="empty">
          No items need restocking within this budget and filter
        </div>
        <div v-else class="table-container">
          <table>
            <thead>
              <tr>
                <th>Item</th>
                <th>Warehouse</th>
                <th>Category</th>
                <th class="num">Shortfall (units)</th>
                <th class="num">Order Qty</th>
                <th class="num">Unit Cost</th>
                <th class="num">Line Total</th>
                <th class="num">Lead Time (days)</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="item in items" :key="item.sku">
                <td>
                  <strong>{{ item.name }}</strong>
                  <div class="sku">{{ item.sku }}</div>
                </td>
                <td>{{ item.warehouse }}</td>
                <td>{{ item.category }}</td>
                <td class="num">{{ item.shortfall.toLocaleString() }}</td>
                <td class="num">{{ item.quantity.toLocaleString() }}</td>
                <td class="num">{{ currencySymbol }}{{ item.unit_cost.toLocaleString() }}</td>
                <td class="num"><strong>{{ currencySymbol }}{{ item.line_total.toLocaleString() }}</strong></td>
                <td class="num">{{ item.lead_time_days }}</td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>
    </div>
  </div>
</template>

<script>
import { ref, computed, watch, onMounted } from 'vue'
import { api } from '../api'
import { useFilters } from '../composables/useFilters'
import { useI18n } from '../composables/useI18n'

export default {
  name: 'Restocking',
  setup() {
    const { currentCurrency } = useI18n()
    const currencySymbol = computed(() => (currentCurrency.value === 'JPY' ? '¥' : '$'))

    const { selectedLocation } = useFilters()

    const budget = ref(100000)
    const loading = ref(true)
    const error = ref(null)
    const submitting = ref(false)
    const submitError = ref(null)
    const placedOrders = ref([])
    const items = ref([])
    const totalCost = ref(0)
    const remainingBudget = ref(0)

    const loadRecommendations = async () => {
      try {
        loading.value = true
        error.value = null
        submitError.value = null
        placedOrders.value = []
        const result = await api.getRestockRecommendations(budget.value, selectedLocation.value)
        items.value = result.items || []
        totalCost.value = result.total_cost || 0
        remainingBudget.value = result.remaining_budget ?? 0
      } catch (err) {
        error.value = 'Failed to load recommendations: ' + err.message
        console.error('Restock load error:', err)
      } finally {
        loading.value = false
      }
    }

    const placeOrder = async () => {
      if (submitting.value || loading.value || items.value.length === 0) return
      submitting.value = true
      submitError.value = null
      placedOrders.value = []
      try {
        const result = await api.placeRestockOrder({
          budget: budget.value,
          warehouse: selectedLocation.value || 'all',
          items: items.value.map(i => ({ sku: i.sku, quantity: i.quantity }))
        })
        placedOrders.value = Array.isArray(result) ? result : []
      } catch (err) {
        submitError.value = err.response?.data?.detail || 'Failed to place order. Please try again.'
        console.error('Place order error:', err)
      } finally {
        submitting.value = false
      }
    }

    const formatDate = (dateString) => {
      const date = new Date(dateString)
      if (isNaN(date.getTime())) return dateString
      return date.toLocaleDateString('en-US', { year: 'numeric', month: 'short', day: 'numeric' })
    }

    watch(selectedLocation, loadRecommendations)
    onMounted(loadRecommendations)

    return {
      budget,
      loading,
      error,
      submitting,
      submitError,
      placedOrders,
      items,
      totalCost,
      remainingBudget,
      currencySymbol,
      loadRecommendations,
      placeOrder,
      formatDate
    }
  }
}
</script>

<style scoped>
.budget-card {
  margin-bottom: 1.5rem;
  padding: 1rem 1.5rem;
}

.budget-row {
  display: grid;
  grid-template-columns: auto 1fr auto;
  align-items: center;
  gap: 1rem;
}

.budget-label {
  font-weight: 600;
  color: #0f172a;
}

.budget-slider {
  width: 100%;
}

.budget-value {
  min-width: 110px;
  text-align: right;
  font-weight: 600;
  color: #0f172a;
}

.header-row {
  display: grid;
  grid-template-columns: 1fr auto;
  align-items: center;
  gap: 1rem;
}

.place-btn {
  padding: 0.5rem 1.25rem;
  background: #0f172a;
  color: white;
  border: none;
  border-radius: 6px;
  font-weight: 500;
  cursor: pointer;
}

.place-btn:hover:not(:disabled) {
  background: #1e293b;
}

.place-btn:disabled {
  background: #94a3b8;
  cursor: not-allowed;
}

.inline-error,
.inline-success {
  margin: 0 1.5rem 1rem;
  padding: 0.75rem 1rem;
  border-radius: 6px;
  font-size: 0.875rem;
}

.inline-error {
  background: #fef2f2;
  border: 1px solid #fecaca;
  color: #991b1b;
}

.inline-success {
  background: #f0fdf4;
  border: 1px solid #bbf7d0;
  color: #166534;
}

.placed-list {
  margin: 0.5rem 0;
  padding-left: 1.25rem;
}

.empty {
  padding: 2rem;
  text-align: center;
  color: #64748b;
}

.num {
  text-align: right;
}

.sku {
  font-size: 0.813rem;
  color: #64748b;
}
</style>
