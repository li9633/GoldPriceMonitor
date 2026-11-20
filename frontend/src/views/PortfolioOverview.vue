<template>
  <div class="portfolio">
    <div class="page-header">
      <div class="header-actions">
        <el-button text :loading="loading" @click="refreshAll">
          <font-awesome-icon icon="rotate" /> 刷新
        </el-button>
        <el-button type="primary" @click="openLotDialog()">
          <font-awesome-icon icon="plus" /> 记一笔买入
        </el-button>
        <el-button @click="openSaleDialog()">
          <font-awesome-icon icon="minus" /> 记一笔卖出
        </el-button>
        <el-button @click="openPlanDialog()">
          <font-awesome-icon icon="layer-group" /> 新建计划
        </el-button>
      </div>
      <div class="header-left">
        <h1 class="page-title"><font-awesome-icon icon="coins" /> 我的持仓</h1>
        <p class="page-subtitle">记录买入、跟踪成本与浮盈亏，并管理分批买入计划</p>
      </div>
    </div>

    <PositionSummary :summary="summary" />

    <el-card class="section-card" shadow="hover">
      <template #header>
        <div class="card-header">
          <span class="card-title">购买计划</span>
          <span class="card-hint">目标型计划会在每日摘要和关键节点提示你该不该执行</span>
        </div>
      </template>
      <el-table :data="summary?.plans ?? []" size="small" empty-text="还没有购买计划">
        <el-table-column label="计划" min-width="120">
          <template #default="{ row }">
            <span class="mono">#{{ row.plan_id }}</span>
            <span class="muted"> {{ row.symbol }}</span>
          </template>
        </el-table-column>
        <el-table-column label="类型" width="100">
          <template #default="{ row }">
            <el-tag size="small" effect="plain">{{ planTypeLabel(row.goal_type) }}</el-tag>
          </template>
        </el-table-column>
        <el-table-column label="目标与结论" min-width="340">
          <template #default="{ row }">
            <template v-if="row.goal">
              <div class="plan-headline" :class="goalClass(row.goal.status)">
                {{ row.goal.headline }}
              </div>
              <div class="plan-sub muted">
                <span v-if="row.goal.days_left !== null">剩余 {{ row.goal.days_left }} 天</span>
                <span v-if="row.goal.probability_pct !== null">
                  · 历史达标 {{ row.goal.probability_pct }}%
                  <span class="muted"
                    >（{{ row.goal.probability_samples }} 个窗口，仅供参考）</span
                  >
                </span>
                <span v-if="row.goal.required_capital">
                  · 需资金 {{ formatPrice(row.goal.required_capital) }}
                </span>
              </div>
            </template>
            <template v-else-if="row.goal_type !== 'accumulate'">
              <span class="muted">等待行情或持仓数据，暂时无法评估目标</span>
            </template>
            <template v-else>
              <el-progress
                :percentage="Math.min(row.progress_pct, 100)"
                :stroke-width="12"
                :status="row.progress_pct >= 100 ? 'success' : undefined"
              />
              <div class="progress-text">
                {{ row.filled_grams }} / {{ row.target_grams }} g
                <span v-if="row.progress_pct > 100" class="over"
                  >（超买 {{ row.progress_pct }}%）</span
                >
              </div>
            </template>
          </template>
        </el-table-column>
        <el-table-column label="已投入" width="110" align="right">
          <template #default="{ row }">{{ formatPrice(row.invested_amount) }}</template>
        </el-table-column>
        <el-table-column label="状态" width="90">
          <template #default="{ row }">
            <el-tag size="small" :type="statusTagType(row.status)">
              {{ statusLabel(row.status) }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="操作" width="120" align="right">
          <template #default="{ row }">
            <el-button
              text
              type="primary"
              size="small"
              @click="togglePlanStatus(row as PlanProgress)"
            >
              {{ row.status === 'active' ? '暂停' : '启用' }}
            </el-button>
            <el-button text type="danger" size="small" @click="removePlan(row as PlanProgress)">
              删除
            </el-button>
          </template>
        </el-table-column>
      </el-table>
    </el-card>

    <el-card class="section-card" shadow="hover">
      <template #header>
        <div class="card-header">
          <span class="card-title">买入记录</span>
          <span class="card-hint">共 {{ lots.length }} 笔</span>
        </div>
      </template>
      <el-table :data="lots" size="small" empty-text="还没有买入记录，点右上角「记一笔买入」">
        <el-table-column prop="trade_date" label="日期" width="110" sortable />
        <el-table-column prop="symbol" label="品种" width="120" />
        <el-table-column label="克数" width="100" align="right">
          <template #default="{ row }">{{ row.grams }}</template>
        </el-table-column>
        <el-table-column label="单价" width="110" align="right">
          <template #default="{ row }">{{ formatPrice(row.price_per_gram) }}</template>
        </el-table-column>
        <el-table-column label="金额" width="120" align="right">
          <template #default="{ row }">{{ formatPrice(row.amount) }}</template>
        </el-table-column>
        <el-table-column label="手续费" width="100" align="right">
          <template #default="{ row }">
            {{ row.fee > 0 ? formatPrice(row.fee) : '—' }}
          </template>
        </el-table-column>
        <el-table-column prop="channel" label="渠道" min-width="110">
          <template #default="{ row }">{{ row.channel || '—' }}</template>
        </el-table-column>
        <el-table-column label="计划" width="90">
          <template #default="{ row }">
            <span v-if="row.plan_id" class="mono">#{{ row.plan_id }}</span>
            <span v-else class="muted">—</span>
          </template>
        </el-table-column>
        <el-table-column prop="note" label="备注" min-width="120" show-overflow-tooltip />
        <el-table-column label="操作" width="120" align="right">
          <template #default="{ row }">
            <el-button text type="primary" size="small" @click="openLotDialog(row as PurchaseLot)">
              编辑
            </el-button>
            <el-button text type="danger" size="small" @click="removeLot(row as PurchaseLot)">
              删除
            </el-button>
          </template>
        </el-table-column>
      </el-table>
    </el-card>

    <el-card class="section-card" shadow="hover">
      <template #header>
        <div class="card-header">
          <span class="card-title">卖出记录</span>
          <span class="card-hint">
            共 {{ sales.length }} 笔，累计已实现盈亏
            <span :class="realizedClass">{{ formatPrice(summary?.total_realized_pnl ?? 0) }}</span>
            （不含手续费）
          </span>
        </div>
      </template>
      <el-table :data="sales" size="small" empty-text="还没有卖出记录">
        <el-table-column prop="sale_date" label="日期" width="110" sortable />
        <el-table-column prop="symbol" label="品种" width="120" />
        <el-table-column label="克数" width="100" align="right">
          <template #default="{ row }">{{ row.grams }}</template>
        </el-table-column>
        <el-table-column label="单价" width="110" align="right">
          <template #default="{ row }">{{ formatPrice(row.price_per_gram) }}</template>
        </el-table-column>
        <el-table-column label="金额" width="120" align="right">
          <template #default="{ row }">{{ formatPrice(row.amount) }}</template>
        </el-table-column>
        <el-table-column label="已实现盈亏" width="140" align="right">
          <template #default="{ row }">
            <span :class="row.realized_pnl >= 0 ? 'is-up' : 'is-down'">
              {{ row.realized_pnl === null ? '—' : formatPrice(row.realized_pnl) }}
            </span>
          </template>
        </el-table-column>
        <el-table-column prop="channel" label="渠道" min-width="110">
          <template #default="{ row }">{{ row.channel || '—' }}</template>
        </el-table-column>
        <el-table-column prop="note" label="备注" min-width="100" show-overflow-tooltip />
        <el-table-column label="操作" width="120" align="right">
          <template #default="{ row }">
            <el-button text type="primary" size="small" @click="openSaleDialog(row as SaleRecord)">
              编辑
            </el-button>
            <el-button text type="danger" size="small" @click="removeSale(row as SaleRecord)">
              删除
            </el-button>
          </template>
        </el-table-column>
      </el-table>
    </el-card>

    <LotFormDialog
      v-model="lotDialogVisible"
      :lot="editingLot"
      :plans="plans"
      :symbols="symbolCodes"
      :default-symbol="defaultSymbol"
      @saved="refreshAll"
    />

    <SaleFormDialog
      v-model="saleDialogVisible"
      :sale="editingSale"
      :symbols="symbolCodes"
      :default-symbol="defaultSymbol"
      @saved="refreshAll"
    />

    <el-dialog v-model="planDialogVisible" title="新建计划" width="560px">
      <el-form ref="planFormRef" :model="planForm" :rules="planRules" label-width="110px">
        <el-form-item label="计划类型">
          <el-radio-group v-model="planGoalType">
            <el-radio-button value="accumulate">定投买够</el-radio-button>
            <el-radio-button value="avg_cost">摊薄成本</el-radio-button>
            <el-radio-button value="return_target">收益目标</el-radio-button>
          </el-radio-group>
          <div class="field-hint block">{{ goalTypeHint }}</div>
        </el-form-item>
        <el-form-item label="品种" prop="symbol">
          <el-select
            v-model="planForm.symbol"
            filterable
            allow-create
            default-first-option
            style="width: 100%"
          >
            <el-option v-for="item in symbolCodes" :key="item" :label="item" :value="item" />
          </el-select>
        </el-form-item>

        <template v-if="planGoalType === 'accumulate'">
          <el-form-item label="计划总克数" prop="target_grams">
            <el-input-number
              v-model="planForm.target_grams"
              :min="1"
              :step="10"
              :precision="2"
              style="width: 100%"
            />
          </el-form-item>
          <el-form-item label="买入方式">
            <el-radio-group v-model="planMode">
              <el-radio-button value="once">一次性</el-radio-button>
              <el-radio-button value="split">分批</el-radio-button>
            </el-radio-group>
          </el-form-item>
          <el-form-item v-if="planMode === 'split'" label="分几批">
            <el-input-number v-model="planForm.tranches" :min="2" :max="60" :step="1" />
            <span class="field-hint">每批约 {{ trancheGrams }} g</span>
          </el-form-item>
          <el-form-item v-if="planMode === 'split'" label="触发方式">
            <el-select v-model="triggerType" style="width: 100%">
              <el-option label="按时间间隔" value="interval" />
              <el-option label="按跌幅补仓" value="drop_pct" />
            </el-select>
          </el-form-item>
          <el-form-item
            v-if="planMode === 'split' && triggerType === 'interval'"
            label="间隔天数"
          >
            <el-input-number v-model="triggerDays" :min="1" :max="365" :step="1" />
          </el-form-item>
          <el-form-item v-if="planMode === 'split' && triggerType === 'drop_pct'" label="跌幅阈值">
            <el-input-number
              v-model="triggerPct"
              :min="0.1"
              :max="50"
              :step="0.5"
              :precision="1"
            />
            <span class="field-hint">%</span>
          </el-form-item>
          <el-form-item label="开始日期">
            <el-date-picker
              v-model="planForm.start_date"
              type="date"
              value-format="YYYY-MM-DD"
              style="width: 100%"
            />
          </el-form-item>
        </template>

        <template v-else-if="planGoalType === 'avg_cost'">
          <el-form-item label="目标均价" prop="target_avg_price">
            <el-input-number
              v-model="planForm.target_avg_price"
              :min="1"
              :step="10"
              :precision="2"
              style="width: 100%"
            />
            <span class="field-hint">元/克</span>
          </el-form-item>
          <el-form-item label="额外预算">
            <el-input-number
              v-model="planForm.budget"
              :min="0"
              :step="1000"
              :precision="0"
              style="width: 100%"
            />
            <div class="field-hint block">
              留空表示不限预算；预算不够时按预算给出最多能摊到的均价
            </div>
          </el-form-item>
          <el-form-item label="开始日期">
            <el-date-picker
              v-model="planForm.start_date"
              type="date"
              value-format="YYYY-MM-DD"
              style="width: 100%"
            />
          </el-form-item>
        </template>

        <template v-else>
          <el-form-item label="目标收益率" prop="target_return_pct">
            <el-input-number
              v-model="planForm.target_return_pct"
              :min="-99"
              :max="1000"
              :step="1"
              :precision="1"
            />
            <span class="field-hint">%</span>
          </el-form-item>
          <el-form-item label="截止日期">
            <el-date-picker
              v-model="planForm.end_date"
              type="date"
              value-format="YYYY-MM-DD"
              style="width: 100%"
            />
            <div class="field-hint block">用于计算剩余天数与历史达标占比，可留空</div>
          </el-form-item>
          <el-form-item label="补仓触发价">
            <el-input-number
              v-model="triggerPrice"
              :min="0"
              :step="10"
              :precision="2"
              style="width: 100%"
            />
            <div class="field-hint block">可选：现价低于该价格时，建议里会提示补仓</div>
          </el-form-item>
        </template>

        <el-form-item label="每日摘要">
          <el-switch v-model="planForm.notify_daily" />
          <span class="field-hint">每天 20:00 把目标进度写进摘要</span>
        </el-form-item>

        <el-alert v-if="planPreview.length" type="info" :closable="false" class="plan-preview">
          <div v-for="line in planPreview" :key="line" class="preview-line">{{ line }}</div>
        </el-alert>
      </el-form>
      <template #footer>
        <el-button @click="planDialogVisible = false">取消</el-button>
        <el-button type="primary" :loading="planSaving" @click="submitPlan">创建</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import type { FormInstance, FormRules } from 'element-plus'
import { faCoins, faLayerGroup, faMinus, faPlus, faRotate } from '@fortawesome/free-solid-svg-icons'
import { library } from '@fortawesome/fontawesome-svg-core'
import { portfolioApi } from '@/api/modules/portfolio'
import type {
  PlanGoal,
  PlanGoalType,
  PlanProgress,
  PlanStatus,
  PortfolioSummary,
  PurchaseLot,
  PurchasePlan,
  PurchasePlanPayload,
  SaleRecord
} from '@/api/modules/portfolio'
import { settingsApi } from '@/api/modules/settings'
import { formatPrice, today } from '@/utils/format'
import PositionSummary from '@/components/PositionSummary.vue'
import LotFormDialog from '@/components/LotFormDialog.vue'
import SaleFormDialog from '@/components/SaleFormDialog.vue'

library.add(faCoins, faLayerGroup, faMinus, faPlus, faRotate)

const loading = ref(false)
const summary = ref<PortfolioSummary | null>(null)
const lots = ref<PurchaseLot[]>([])
const sales = ref<SaleRecord[]>([])
const plans = ref<PurchasePlan[]>([])
const symbolCodes = ref<string[]>([])
const defaultSymbol = ref('')

const lotDialogVisible = ref(false)
const editingLot = ref<PurchaseLot | null>(null)

const saleDialogVisible = ref(false)
const editingSale = ref<SaleRecord | null>(null)

const planDialogVisible = ref(false)
const planSaving = ref(false)
const planFormRef = ref<FormInstance>()
const planGoalType = ref<PlanGoalType>('accumulate')
const planMode = ref<'once' | 'split'>('split')
const triggerType = ref<'interval' | 'drop_pct'>('interval')
const triggerDays = ref(7)
const triggerPct = ref(1)
const triggerPrice = ref<number | null>(null)

const planForm = ref<PurchasePlanPayload>({
  symbol: '',
  goal_type: 'accumulate',
  target_grams: 100,
  target_avg_price: null,
  target_return_pct: 5,
  notify_daily: true,
  tranches: 4,
  start_date: today(),
  end_date: null
})

const goalTypeHint = computed(() => {
  if (planGoalType.value === 'avg_cost') {
    return '设定目标均价，系统按现价算出需要补多少克、多少钱，预算不够时给出可摊到的位置'
  }
  if (planGoalType.value === 'return_target') {
    return '按持仓均价计算目标价，提示当前还差多少、剩余天数与历史同类窗口的达标占比'
  }
  return '按批次买够设定克数，可由时间间隔或跌幅触发'
})

const planRules: FormRules = {
  symbol: [{ required: true, message: '请选择或输入品种', trigger: 'change' }],
  target_grams: [
    {
      validator: (_rule, value, callback) => {
        if (planGoalType.value === 'accumulate' && !(Number(value) > 0)) {
          callback(new Error('请输入计划总克数'))
          return
        }
        callback()
      },
      trigger: 'blur'
    }
  ],
  target_avg_price: [
    {
      validator: (_rule, value, callback) => {
        if (planGoalType.value === 'avg_cost' && !(Number(value) > 0)) {
          callback(new Error('请输入目标均价'))
          return
        }
        callback()
      },
      trigger: 'blur'
    }
  ],
  target_return_pct: [
    {
      validator: (_rule, value, callback) => {
        if (planGoalType.value === 'return_target' && value === null) {
          callback(new Error('请输入目标收益率'))
          return
        }
        callback()
      },
      trigger: 'blur'
    }
  ]
}

const trancheGrams = computed(() => {
  const total = planForm.value.target_grams ?? 0
  const tranches = Math.max(planForm.value.tranches ?? 1, 1)
  return (total / tranches).toFixed(2)
})

const currentPosition = computed(() => {
  const list = summary.value?.positions ?? []
  return list.find((item) => item.symbol === planForm.value.symbol) ?? null
})

/** 新建计划时的即时预览 —— 只做粗算，最终结论以后端返回的 goal.headline 为准 */
const planPreview = computed<string[]>(() => {
  const position = currentPosition.value
  const price = position?.latest_price ?? null

  if (planGoalType.value === 'return_target') {
    const rate = Number(planForm.value.target_return_pct ?? 0)
    if (!position || position.total_grams <= 0) {
      return ['该品种还没有持仓，保存后会提示你先记一笔买入']
    }
    if (!rate) return []
    const targetPrice = position.avg_cost * (1 + rate / 100)
    const lines = [
      `目标价 ¥${targetPrice.toFixed(2)}（当前均价 ¥${position.avg_cost.toFixed(2)}，目标 +${rate}%）`
    ]
    if (price) {
      const currentReturn = ((price - position.avg_cost) / position.avg_cost) * 100
      const remain = ((targetPrice - price) / price) * 100
      lines.push(
        targetPrice <= price
          ? `现价 ¥${price.toFixed(2)} 已达到目标价，可考虑止盈`
          : `现价 ¥${price.toFixed(2)}，当前收益 ${currentReturn.toFixed(1)}%，距目标还差 ${remain.toFixed(1)}%`
      )
    }
    if (planForm.value.end_date) {
      const days = Math.ceil(
        (new Date(planForm.value.end_date).getTime() - Date.now()) / 86400000
      )
      lines.push(`距截止 ${days} 天；历史达标占比会在保存后由后端计算`)
    }
    return lines
  }

  if (planGoalType.value === 'avg_cost') {
    const target = Number(planForm.value.target_avg_price ?? 0)
    if (!position || position.total_grams <= 0) {
      return ['该品种还没有持仓，保存后会提示你先记一笔买入']
    }
    if (!target) return []
    if (position.avg_cost <= target) {
      return [`当前均价 ¥${position.avg_cost.toFixed(2)} 已不高于目标 ¥${target.toFixed(2)}，无需补仓`]
    }
    if (!price || price >= target) {
      return [
        `现价 ¥${price ? price.toFixed(2) : '—'} 未低于目标 ¥${target.toFixed(2)}，此时补仓会抬高成本，需等回落`
      ]
    }
    const grams = (position.total_grams * (position.avg_cost - target)) / (target - price)
    const capital = grams * price
    const budget = Number(planForm.value.budget ?? 0)
    if (budget > 0 && capital > budget) {
      const buyGrams = budget / price
      const achievable =
        (position.total_grams * position.avg_cost + budget) /
        (position.total_grams + buyGrams)
      return [
        `按现价需补 ${grams.toFixed(2)}g / 约 ¥${capital.toFixed(0)}`,
        `预算 ¥${budget.toFixed(0)} 只能买入 ${buyGrams.toFixed(2)}g，均价可摊到 ¥${achievable.toFixed(2)}`
      ]
    }
    return [
      `当前均价 ¥${position.avg_cost.toFixed(2)}，按现价 ¥${price.toFixed(2)} 需补 ${grams.toFixed(2)}g / 约 ¥${capital.toFixed(0)}`
    ]
  }

  const total = Number(planForm.value.target_grams ?? 0)
  if (!total) return []
  const tranches = planMode.value === 'split' ? Math.max(planForm.value.tranches ?? 1, 1) : 1
  const lines = [
    tranches > 1
      ? `计划买入 ${total}g，分 ${tranches} 批，每批约 ${(total / tranches).toFixed(2)}g`
      : `计划一次性买入 ${total}g`
  ]
  if (position && position.avg_cost > 0) {
    lines.push(`当前持仓 ${position.total_grams}g，均价 ¥${position.avg_cost.toFixed(2)}`)
  }
  return lines
})

const realizedClass = computed(() =>
  (summary.value?.total_realized_pnl ?? 0) >= 0 ? 'is-up' : 'is-down'
)

async function loadLots() {
  lots.value = await portfolioApi.listLots()
}

async function loadSales() {
  sales.value = await portfolioApi.listSales()
}

async function loadPlans() {
  plans.value = await portfolioApi.listPlans()
}

async function loadSummary() {
  summary.value = await portfolioApi.getSummary()
}

async function loadSymbols() {
  try {
    const mappings = await settingsApi.getSymbols()
    symbolCodes.value = mappings.map((item) => item.symbol)
    defaultSymbol.value = symbolCodes.value[0] ?? ''
  } catch {
    // 拿不到品种配置也不影响记账
    symbolCodes.value = []
  }
}

async function refreshAll() {
  loading.value = true
  try {
    await Promise.all([loadLots(), loadSales(), loadPlans(), loadSummary()])
  } catch {
    // 错误提示已由 request 拦截器统一处理
  } finally {
    loading.value = false
  }
}

function openLotDialog(row?: PurchaseLot) {
  editingLot.value = row ?? null
  lotDialogVisible.value = true
}

function openSaleDialog(row?: SaleRecord) {
  editingSale.value = row ?? null
  saleDialogVisible.value = true
}

async function removeSale(row: SaleRecord) {
  try {
    await ElMessageBox.confirm(
      `确定删除 ${row.sale_date} 卖出 ${row.grams}g 的记录吗？删除后持仓会相应恢复。`,
      '删除卖出记录',
      { type: 'warning' }
    )
  } catch {
    return
  }
  try {
    await portfolioApi.deleteSale(row.id)
    ElMessage.success('已删除')
    await refreshAll()
  } catch {
    // 错误提示已由 request 拦截器统一处理
  }
}

async function removeLot(row: PurchaseLot) {
  try {
    await ElMessageBox.confirm(
      `确认删除 ${row.trade_date} 的 ${row.grams}g 买入记录？`,
      '删除买入记录',
      { type: 'warning' }
    )
  } catch {
    return
  }
  try {
    await portfolioApi.deleteLot(row.id)
    ElMessage.success('已删除')
    await refreshAll()
  } catch {
    /* 拦截器已提示 */
  }
}

function openPlanDialog() {
  planGoalType.value = 'accumulate'
  planMode.value = 'split'
  triggerType.value = 'interval'
  triggerDays.value = 7
  triggerPct.value = 1
  triggerPrice.value = null
  planForm.value = {
    symbol: defaultSymbol.value,
    goal_type: 'accumulate',
    target_grams: 100,
    target_avg_price: null,
    target_return_pct: 5,
    notify_daily: true,
    tranches: 4,
    trigger_policy: {},
    start_date: today(),
    end_date: null
  }
  planDialogVisible.value = true
}

async function submitPlan() {
  const valid = await planFormRef.value?.validate().catch(() => false)
  if (!valid) return

  const payload: PurchasePlanPayload = {
    symbol: planForm.value.symbol,
    goal_type: planGoalType.value,
    notify_daily: planForm.value.notify_daily ?? true,
    start_date: planForm.value.start_date ?? null,
    budget: planForm.value.budget ?? null,
    trigger_policy: {}
  }

  if (planGoalType.value === 'accumulate') {
    payload.target_grams = planForm.value.target_grams ?? 0
    payload.target_avg_price = null
    payload.target_return_pct = null
    payload.end_date = null
    if (planMode.value === 'once') {
      payload.tranches = 1
    } else {
      payload.tranches = planForm.value.tranches ?? 4
      payload.trigger_policy =
        triggerType.value === 'interval'
          ? { type: 'interval', days: triggerDays.value }
          : { type: 'drop_pct', pct: triggerPct.value }
    }
  } else if (planGoalType.value === 'avg_cost') {
    payload.target_grams = 0
    payload.target_avg_price = planForm.value.target_avg_price ?? null
    payload.target_return_pct = null
    payload.tranches = 1
    payload.end_date = null
  } else {
    payload.target_grams = 0
    payload.target_avg_price = null
    payload.target_return_pct = planForm.value.target_return_pct ?? null
    payload.tranches = 1
    payload.end_date = planForm.value.end_date ?? null
    if (triggerPrice.value && triggerPrice.value > 0) {
      payload.trigger_policy = { type: 'price_below', price: triggerPrice.value }
    }
  }

  planSaving.value = true
  try {
    await portfolioApi.createPlan(payload)
    ElMessage.success('计划已创建')
    planDialogVisible.value = false
    await refreshAll()
  } catch {
    /* 拦截器已提示 */
  } finally {
    planSaving.value = false
  }
}

async function togglePlanStatus(row: PlanProgress) {
  const next: PlanStatus = row.status === 'active' ? 'paused' : 'active'
  try {
    await portfolioApi.updatePlan(row.plan_id, { status: next })
    ElMessage.success(next === 'active' ? '已启用' : '已暂停')
    await refreshAll()
  } catch {
    /* 拦截器已提示 */
  }
}

async function removePlan(row: PlanProgress) {
  try {
    await ElMessageBox.confirm(
      '删除计划不会删除已记录的买入，只会解除关联。确认删除？',
      '删除购买计划',
      { type: 'warning' }
    )
  } catch {
    return
  }
  try {
    await portfolioApi.deletePlan(row.plan_id)
    ElMessage.success('已删除')
    await refreshAll()
  } catch {
    /* 拦截器已提示 */
  }
}

function statusLabel(status: PlanStatus) {
  return { active: '进行中', paused: '已暂停', done: '已完成', cancelled: '已取消' }[status]
}

function planTypeLabel(type: PlanGoalType) {
  return { accumulate: '定投', avg_cost: '摊薄成本', return_target: '收益目标' }[type]
}

function goalClass(status: PlanGoal['status']) {
  if (status === 'actionable') return 'is-actionable'
  if (status === 'done') return 'is-done'
  return 'is-waiting'
}

function statusTagType(status: PlanStatus): 'success' | 'warning' | 'info' | 'danger' {
  if (status === 'active') return 'success'
  if (status === 'paused') return 'warning'
  if (status === 'cancelled') return 'danger'
  return 'info'
}

onMounted(async () => {
  await loadSymbols()
  await refreshAll()
})
</script>

<style lang="scss" scoped>
.portfolio {
  max-width: 1200px;
  margin: 0 auto;
}

.page-header {
  margin-bottom: 28px;

  .header-actions {
    display: flex;
    justify-content: flex-end;
    align-items: center;
    gap: 12px;
    margin-bottom: 8px;
  }

  .header-left {
    text-align: center;
  }

  .page-title {
    font-size: 24px;
    color: var(--text-primary);
    margin: 0 0 6px 0;
  }

  .page-subtitle {
    font-size: 14px;
    color: var(--text-secondary);
    margin: 0;
  }
}

.section-card {
  background: var(--card-bg);
  border: 1px solid var(--card-border);
  border-radius: 10px;
  margin-bottom: 20px;

  .card-header {
    display: flex;
    align-items: baseline;
    justify-content: space-between;
  }

  .card-title {
    font-size: 16px;
    font-weight: 600;
    color: var(--text-primary);
  }

  .card-hint {
    font-size: 12px;
    color: var(--text-muted);
  }
}

.progress-text {
  font-size: 12px;
  color: var(--text-secondary);
  margin-top: 2px;

  .over {
    color: var(--price-up);
  }
}

.plan-headline {
  font-size: 13px;
  line-height: 1.5;
  color: var(--text-primary);

  &.is-actionable {
    color: var(--price-up);
  }

  &.is-done {
    color: var(--text-secondary);
  }

  &.is-waiting {
    color: var(--text-secondary);
  }
}

.plan-sub {
  font-size: 12px;
  margin-top: 2px;
}

.plan-preview {
  margin-top: 4px;

  .preview-line {
    line-height: 1.6;
  }
}

.field-hint.block {
  display: block;
  margin-left: 0;
  line-height: 1.4;
}

.field-hint {
  font-size: 12px;
  color: var(--text-muted);
  margin-left: 8px;
}

.is-up {
  color: var(--price-up);
}

.is-down {
  color: var(--price-down);
}

.mono {
  font-family: monospace;
  color: var(--text-primary);
}

.muted {
  color: var(--text-muted);
}
</style>
