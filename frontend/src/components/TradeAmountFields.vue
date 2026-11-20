<template>
  <div class="trade-fields">
    <el-form-item label="计价方式">
      <div class="mode-row">
        <el-radio-group v-model="mode">
          <el-radio-button value="grams">{{ modeLabels[0] }}</el-radio-button>
          <el-radio-button value="amount">{{ modeLabels[1] }}</el-radio-button>
        </el-radio-group>
        <span class="mode-hint">{{ modeHint }}</span>
      </div>
    </el-form-item>

    <el-form-item v-if="kind === 'opening'" :label="gramsLabel" prop="grams">
      <el-input-number
        :model-value="grams"
        :min="0.001"
        :step="1"
        :precision="3"
        style="width: 100%"
        @update:model-value="onGramsInput"
      />
    </el-form-item>

    <el-form-item v-if="showPrice" :label="priceLabel" prop="price_per_gram">
      <div class="price-row">
        <el-input-number
          class="price-input"
          :model-value="pricePerGram"
          :min="0.01"
          :step="1"
          :precision="2"
          @update:model-value="onPriceInput"
        />
        <el-tooltip :disabled="!quote" :content="quoteTip" placement="top">
          <span class="quote-wrap">
            <el-button :disabled="!quote" :loading="quoteLoading" @click="applyQuote">
              {{ quoteText }}
            </el-button>
          </span>
        </el-tooltip>
      </div>
    </el-form-item>

    <el-form-item v-if="mode === 'amount'" :label="amountLabel">
      <el-input-number
        :model-value="amountInput"
        :min="0"
        :step="100"
        :precision="2"
        style="width: 100%"
        @update:model-value="onAmountInput"
      />
    </el-form-item>

    <el-form-item v-if="kind !== 'opening' && mode === 'grams'" :label="gramsLabel" prop="grams">
      <el-input-number
        :model-value="grams"
        :min="0.001"
        :step="1"
        :precision="3"
        style="width: 100%"
        @update:model-value="onGramsInput"
      />
    </el-form-item>

    <el-form-item v-if="kind !== 'opening' && mode === 'amount'" :label="gramsLabel" prop="grams">
      <div class="auto-value">
        ≈ {{ derivedGrams.toFixed(3) }} 克
        <span class="auto-note">自动计算</span>
      </div>
    </el-form-item>

    <el-form-item v-if="kind === 'opening' && mode === 'amount'" :label="priceLabel" prop="price_per_gram">
      <div class="auto-value">
        ≈ {{ formatPrice(derivedPrice) }} /克
        <span class="auto-note">自动计算</span>
      </div>
    </el-form-item>

    <slot name="extra" />

    <div v-if="mode === 'grams'" class="derived-row">
      <span class="derived-label">{{ moneyLabel }}</span>
      <span class="derived-value">{{ formatPrice(totalAmount) }}</span>
      <span class="derived-note">自动计算</span>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { priceApi } from '@/api/modules/gold'
import type { PriceQuote } from '@/api/modules/gold'
import { formatDateTime, formatPrice, today } from '@/utils/format'

type Mode = 'grams' | 'amount'
type Kind = 'buy' | 'sell' | 'opening'

const props = withDefaults(
  defineProps<{
    grams: number
    pricePerGram: number
    symbol: string
    date: string
    /** buy / sell 为买入卖出记账，opening 为「录入当前持仓」 */
    kind?: Kind
  }>(),
  { kind: 'buy' }
)

const emit = defineEmits<{
  'update:grams': [value: number]
  'update:pricePerGram': [value: number]
}>()

const mode = ref<Mode>('grams')

function round(value: number, digits: number) {
  if (!Number.isFinite(value)) return 0
  return Number(value.toFixed(digits))
}

/** 按金额计价时的金额输入（期初持仓时为总投入） */
const amountInput = ref<number>()
const quote = ref<PriceQuote | null>(null)
const quoteLoading = ref(false)
/** 行情请求序号，避免快速切换品种时旧响应覆盖新结果 */
let quoteSeq = 0

const modeLabels = computed<[string, string]>(() =>
  props.kind === 'opening' ? ['按均价', '按总投入'] : ['按克数', '按金额']
)

const modeHint = computed(() => {
  if (props.kind === 'opening') {
    return mode.value === 'grams' ? '填克数与均价，总投入自动算' : '填克数与总投入，均价自动算'
  }
  return mode.value === 'grams' ? '填单价与克数，金额自动算' : '填单价与金额，克数自动算'
})

const priceLabel = computed(() => {
  if (props.kind === 'opening') return '平均成本价'
  return props.kind === 'sell' ? '卖出单价' : '买入单价'
})

const gramsLabel = computed(() => {
  if (props.kind === 'opening') return '持有克数'
  return props.kind === 'sell' ? '卖出克数' : '买入克数'
})

const amountLabel = computed(() => {
  if (props.kind === 'opening') return '总投入'
  return props.kind === 'sell' ? '卖出金额' : '花费金额'
})

/** 单价输入框：期初持仓的「按总投入」模式下由总投入反推，不单独输入 */
const showPrice = computed(() => props.kind !== 'opening' || mode.value === 'grams')

const totalAmount = computed(() => round(props.grams * props.pricePerGram, 2))

const derivedGrams = computed(() => {
  const amount = amountInput.value ?? 0
  if (props.pricePerGram <= 0 || amount <= 0) return 0
  return round(amount / props.pricePerGram, 3)
})

const derivedPrice = computed(() => {
  const total = amountInput.value ?? 0
  if (props.grams <= 0 || total <= 0) return 0
  return round(total / props.grams, 2)
})

const moneyLabel = computed(() => {
  if (props.kind === 'opening') return '总投入'
  return props.kind === 'sell' ? '成交金额' : '花费'
})

const quoteDate = computed(() =>
  props.date && props.date !== today() ? props.date : undefined
)

const quoteText = computed(() => {
  if (quoteLoading.value) return '查询行情…'
  if (!quote.value) return '暂无行情'
  return `${quoteDate.value ? '用当日价' : '用当前价'} ${formatPrice(quote.value.price)}`
})

const quoteTip = computed(() =>
  quote.value ? `行情时间 ${formatDateTime(quote.value.timestamp)}` : ''
)

async function loadQuote() {
  const symbol = props.symbol.trim()
  if (!symbol) {
    quote.value = null
    return
  }
  const seq = ++quoteSeq
  quoteLoading.value = true
  try {
    const result = await priceApi.getQuote(symbol, quoteDate.value)
    if (seq === quoteSeq) quote.value = result
  } catch {
    if (seq === quoteSeq) quote.value = null
  } finally {
    if (seq === quoteSeq) quoteLoading.value = false
  }
}

function emitGramsFromAmount(price: number) {
  const amount = amountInput.value ?? 0
  emit('update:grams', price > 0 && amount > 0 ? round(amount / price, 3) : 0)
}

function onPriceInput(value: number | undefined) {
  const price = value ?? 0
  emit('update:pricePerGram', price)
  if (mode.value === 'amount' && props.kind !== 'opening') {
    emitGramsFromAmount(price)
  }
}

function onAmountInput(value: number | undefined) {
  amountInput.value = value
  if (props.kind === 'opening') {
    const total = value ?? 0
    emit('update:pricePerGram', props.grams > 0 && total > 0 ? round(total / props.grams, 2) : 0)
    return
  }
  emitGramsFromAmount(props.pricePerGram)
}

function onGramsInput(value: number | undefined) {
  const grams = value ?? 0
  emit('update:grams', grams)
  if (props.kind === 'opening' && mode.value === 'amount') {
    const total = amountInput.value ?? 0
    emit('update:pricePerGram', grams > 0 && total > 0 ? round(total / grams, 2) : 0)
  }
}

function applyQuote() {
  if (!quote.value) return
  emit('update:pricePerGram', quote.value.price)
  if (mode.value === 'amount' && props.kind !== 'opening') {
    emitGramsFromAmount(quote.value.price)
  }
}

/** 弹窗打开时重置：回到「按克数」并把当前值换算成金额，再刷新行情 */
function reset() {
  mode.value = 'grams'
  amountInput.value =
    props.grams > 0 && props.pricePerGram > 0
      ? round(props.grams * props.pricePerGram, 2)
      : undefined
  void loadQuote()
}

/** 「全部卖出」等场景：直接设定克数，按金额模式下同步金额 */
function fillGrams(value: number) {
  emit('update:grams', value)
  if (mode.value !== 'amount') return
  const total = round(value * props.pricePerGram, 2)
  amountInput.value = total > 0 ? total : undefined
  if (props.kind === 'opening') {
    emit('update:pricePerGram', props.pricePerGram)
  }
}

watch(mode, (next) => {
  if (next !== 'amount') return
  const total = round(props.grams * props.pricePerGram, 2)
  amountInput.value = total > 0 ? total : undefined
})

watch([() => props.symbol, () => props.date], loadQuote)

onMounted(loadQuote)

defineExpose({ reset, fillGrams })
</script>

<style lang="scss" scoped>
.trade-fields {
  .mode-row {
    display: flex;
    align-items: center;
    gap: 12px;
    flex-wrap: wrap;
  }

  .mode-hint {
    font-size: 12px;
    color: var(--text-muted);
  }

  .price-row {
    display: flex;
    align-items: center;
    gap: 8px;
    width: 100%;
  }

  .price-input {
    flex: 1;
    min-width: 0;
  }

  .quote-wrap {
    flex: none;
  }

  .auto-value {
    display: flex;
    align-items: baseline;
    gap: 8px;
    font-size: 14px;
    color: var(--text-primary);
    font-variant-numeric: tabular-nums;
  }

  .auto-note {
    font-size: 12px;
    color: var(--text-muted);
  }

  .derived-row {
    display: flex;
    align-items: baseline;
    gap: 8px;
    flex-wrap: wrap;
    margin: 0 0 18px 96px;
    padding: 8px 12px;
    border-radius: 6px;
    background: var(--el-fill-color-lighter);
  }

  .derived-label {
    font-size: 12px;
    color: var(--text-muted);
  }

  .derived-value {
    font-size: 16px;
    font-weight: 600;
    color: var(--text-primary);
    font-variant-numeric: tabular-nums;
  }

  .derived-note {
    font-size: 12px;
    color: var(--text-muted);
  }
}
</style>
