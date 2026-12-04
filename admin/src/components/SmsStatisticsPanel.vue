<template>
  <section class="number-statistics" aria-labelledby="number-stats-title">
    <header class="stats-heading">
      <div>
        <h1 id="number-stats-title">号码接码表现</h1>
        <p>按手机号累计，重发兑换码不清零。先看哪些号码接到了码，再比较监听成功率。</p>
      </div>
      <div class="stats-refresh">
        <span v-if="stats">{{ formatTime(stats.generatedAt) }} 更新 · 北京时间</span>
        <el-select v-model="period" aria-label="统计周期" @change="resetAndLoad"><el-option value="all" label="全部累计" /><el-option value="7d" label="近 7 天" /><el-option value="30d" label="近 30 天" /></el-select><el-button :loading="loading" @click="loadStatistics">刷新统计</el-button>
      </div>
    </header>

    <el-alert v-if="error" :title="error" type="error" :closable="false" show-icon />
    <el-skeleton v-if="!stats && loading" :rows="9" animated class="stats-loading" />

    <template v-if="stats">
      <p class="period-description">{{ periodLabel }} · {{ stats.windowStart ? `${formatTime(stats.windowStart)} 至 ${formatTime(stats.windowEnd)}（北京时间）` : '从统计启用后开始累计' }}</p>
      <div class="coverage-panel">
        <div class="coverage-main">
          <div class="coverage-score">
            <span>已接到验证码的号码</span>
            <div><strong>{{ stats.summary.receivedNumbers }}</strong><span>/ {{ stats.summary.totalNumbers }} 个</span></div>
            <small>{{ periodLabel }} {{ stats.summary.uniqueCodeCount }} 条不同验证码短信 · 当前可用 {{ stats.summary.activeNumbers }} 个号码</small>
          </div>
          <div class="coverage-distribution">
            <div class="coverage-distribution__label">
              <strong>号码接码分布</strong><span>点击下方分类查看号码</span>
            </div>
            <div class="coverage-bar" role="img" :aria-label="coverageDescription">
              <span class="coverage-bar__received" :style="{ width: share(stats.summary.receivedNumbers) }"></span>
              <span class="coverage-bar__none" :style="{ width: share(stats.summary.noCodeNumbers) }"></span>
              <span class="coverage-bar__pending" :style="{ width: share(stats.summary.unobservedNumbers) }"></span>
              <span class="coverage-bar__untested" :style="{ width: share(stats.summary.untestedNumbers) }"></span>
            </div>
            <div class="coverage-legend">
              <button :aria-pressed="bucket === 'received'" @click="chooseBucket('received')"><i class="dot received"></i>接到过码 <b>{{ stats.summary.receivedNumbers }}</b></button>
              <button :aria-pressed="bucket === 'no_code'" @click="chooseBucket('no_code')"><i class="dot none"></i>已查询未接到码 <b>{{ stats.summary.noCodeNumbers }}</b></button>
              <span><i class="dot pending"></i>首条查询未完成 <b>{{ stats.summary.unobservedNumbers }}</b></span>
              <button :aria-pressed="bucket === 'untested'" @click="chooseBucket('untested')"><i class="dot untested"></i>{{ untestedLabel }} <b>{{ stats.summary.untestedNumbers }}</b></button>
            </div>
          </div>
        </div>
        <div class="round-overview">
          <div><span>有效轮次成功率</span><strong>{{ rate(stats.summary.successRate) }}</strong><small>{{ stats.summary.codeRounds }} 次成功 / {{ stats.summary.evaluatedRounds }} 个有效轮次</small></div>
          <div><span>接码偏低的号码</span><button class="metric-link is-warning" @click="chooseBucket('low')">{{ stats.summary.lowRateNumbers }} <small>个</small></button><small>至少 {{ stats.minimumSamples }} 个有效轮次，成功率低于 30%</small></div>
          <div><span>上游异常记录</span><button class="metric-link" @click="chooseBucket('errors')">{{ stats.summary.errorRecords }} <small>条</small></button><small>异常轮次不计入号码成功率</small></div>
          <div><span>监听中 / 主动停止</span><strong>{{ stats.summary.pendingRounds }} <em>/ {{ stats.summary.cancelledRounds }}</em></strong><small>尚未结束或主动停止的轮次不参与比较</small></div>
        </div>
      </div>

      <div class="error-breakdown" aria-label="异常原因分类">
        <strong>异常原因</strong><span v-for="category in errorCategories" :key="category.key">{{ category.label }} <b>{{ stats.summary.errorBreakdown?.[category.key] ?? 0 }}</b></span>
        <small>每条监听或旧版查询记录按最后一次异常分类</small>
      </div>
      <div class="ranking-grid">
        <section class="ranking-panel ranking-panel--good" aria-labelledby="best-numbers-title">
          <div class="ranking-heading"><h2 id="best-numbers-title">成功率最高</h2><span>至少 {{ stats.minimumSamples }} 个有效轮次</span></div>
          <ol v-if="stats.leaders.length" class="leader-list">
            <li v-for="(item, index) in stats.leaders" :key="item.phone" :class="{ 'leader-low': item.successRate !== null && item.successRate < 30 }">
              <span class="leader-place">{{ index + 1 }}</span>
              <div class="leader-content"><div><button class="phone-link" @click="emit('manage', item.phone)">{{ item.phone }}</button><strong>{{ rate(item.successRate) }}</strong></div><div class="leader-track"><i :style="{ width: `${item.successRate ?? 0}%` }"></i></div><small>{{ item.codeRounds }} / {{ item.evaluatedRounds }} 个轮次成功 · {{ item.uniqueCodeCount }} 条不同验证码短信</small></div>
            </li>
          </ol>
          <div v-else class="ranking-empty"><strong>还没有足够样本的号码</strong><p>完成至少 {{ stats.minimumSamples }} 个有效轮次后参与排名。已经接到过码的号码仍可在下方查看。</p></div>
        </section>
        <section class="ranking-panel ranking-panel--attention" aria-labelledby="attention-numbers-title">
          <div class="ranking-heading"><h2 id="attention-numbers-title">优先关注这些号码</h2><button class="text-button" @click="chooseBucket('no_code')">查看未接码号码</button></div>
          <ul v-if="stats.attention.length" class="attention-list">
            <li v-for="item in stats.attention" :key="item.phone">
              <div><button class="phone-link" @click="emit('manage', item.phone)">{{ item.phone }}</button><span>{{ attentionDescription(item) }}</span></div>
              <el-tag :type="statusType(item.status)">{{ statusLabel(item.status) }}</el-tag>
            </li>
          </ul>
          <div v-else class="ranking-empty"><strong>暂时没有需要关注的号码</strong><p>已查询但未观测到验证码，或样本充足但成功率偏低的号码会显示在这里。</p></div>
        </section>
      </div>

      <section class="number-details" aria-labelledby="number-details-title">
        <div class="details-heading"><div><h2 id="number-details-title">全部号码明细</h2><p>成功率 = 接到新验证码的轮次 ÷ 有效轮次；异常、取消和监听中单列。</p></div><label class="sample-setting">排名最低样本<el-select v-model="minimumSamples" aria-label="排名最低样本" @change="resetAndLoad"><el-option v-for="value in [1, 3, 5, 10]" :key="value" :value="value" :label="`${value} 个有效轮次`" /></el-select></label></div>
        <div class="statistics-filters">
          <div class="bucket-buttons" aria-label="号码分类"><button v-for="option in buckets" :key="option.value" :class="{ selected: bucket === option.value }" :aria-pressed="bucket === option.value" @click="chooseBucket(option.value)">{{ option.label }}</button></div>
          <div class="statistics-search"><el-input v-model.trim="search" placeholder="搜索手机号" aria-label="搜索手机号" clearable @keyup.enter="applySearch" @clear="applySearch" /><el-button @click="applySearch">查询</el-button><el-select v-model="sort" aria-label="统计排序" @change="resetAndLoad"><el-option value="rate" label="成功率优先" /><el-option value="codes" label="接码次数优先" /><el-option value="misses" label="未收到轮次优先" /><el-option value="recent" label="最近使用优先" /></el-select></div>
        </div>
        <p v-if="compact" class="mobile-table-hint">左右滑动表格，查看完整成功率和接码次数。</p>
        <el-table v-loading="loading" :data="stats.items" empty-text="当前条件下没有号码记录" :row-class-name="rowClass" class="statistics-table">
          <el-table-column label="手机号" min-width="165" :fixed="compact ? false : 'left'"><template #default="{ row }"><button class="phone-link" @click="emit('manage', row.phone)">{{ row.phone }}</button><small v-if="!row.activeMappings" class="cell-note">当前无可用卡密</small></template></el-table-column>
          <el-table-column label="接码表现" min-width="125"><template #default="{ row }"><el-tag :type="statusType(row.status)">{{ statusLabel(row.status) }}</el-tag></template></el-table-column>
          <el-table-column label="轮次成功率" min-width="175"><template #default="{ row }"><div class="rate-cell"><strong :class="{ 'rate-low': row.rankEligible && row.successRate < 30 }">{{ rate(row.successRate) }}</strong><span>{{ row.codeRounds }} / {{ row.evaluatedRounds }} 轮</span></div><small v-if="!row.evaluatedRounds" class="cell-note">暂无有效样本</small><small v-else-if="!row.rankEligible" class="cell-note">样本不足，暂不参与排名</small></template></el-table-column>
          <el-table-column label="不同验证码短信" min-width="125"><template #default="{ row }"><strong class="code-total">{{ row.uniqueCodeCount }}</strong><small class="cell-note">共 {{ row.uniqueSmsCount }} 条不同短信</small></template></el-table-column>
          <el-table-column label="到期未收到新码" min-width="125"><template #default="{ row }">{{ row.timeoutRounds }} 轮<small v-if="row.smsOnlyRounds" class="cell-note">另 {{ row.smsOnlyRounds }} 轮仅收到普通短信</small></template></el-table-column>
          <el-table-column label="查询 / 异常" min-width="105"><template #default="{ row }">{{ row.queryCount }} / {{ row.queryErrors }} 次</template></el-table-column>
          <el-table-column label="异常原因" min-width="180"><template #default="{ row }"><div class="error-tags"><el-tag v-for="category in errorCategories.filter(item => row.errorBreakdown?.[item.key])" :key="category.key" type="warning" size="small">{{ category.label }} {{ row.errorBreakdown[category.key] }}</el-tag><span v-if="!row.errorRecords">—</span></div></template></el-table-column>
          <el-table-column label="最近接到码" min-width="170"><template #default="{ row }">{{ formatTime(row.lastCodeAt) }}</template></el-table-column>
          <el-table-column label="操作" width="100" :fixed="compact ? false : 'right'"><template #default="{ row }"><el-button link type="primary" @click="emit('manage', row.phone)">管理卡密</el-button></template></el-table-column>
        </el-table>
        <div class="statistics-pagination"><span>共 {{ stats.total }} 个号码</span><el-pagination v-model:current-page="page" :page-size="PAGE_SIZE" :total="stats.total" layout="prev, pager, next" @current-change="loadStatistics" /></div>
      </section>
      <footer class="statistics-notes"><p><strong>统计口径</strong> 从本次功能启用后开始累计，旧数据无法补算。{{ stats.summary.trackingSince ? `首条记录：${formatTime(stats.summary.trackingSince)}（北京时间）。` : '尚未产生接码记录。' }} 重发、停用或删除卡密不会清除号码历史。</p><p>近期轮次按开始时间筛选，不同短信按首次观测时间筛选；滚动 7 天、30 天均截至本次刷新时刻，全部历史号码仍保留在表中。普通短信不结束监听，到期仍无新验证码才结算为仅短信。同一号码的相同短信内容只计一次。首次观测不代表短信刚刚送达；上游没有消息 ID，内容完全相同的新短信也无法再次区分。旧版客户端的 {{ stats.summary.legacyQueries }} 次查询只累计观测，不参与轮次成功率。每 30 秒自动刷新。</p></footer>
    </template>
  </section>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue';
import { getNumberStatistics, type NumberStatistics, type StatisticsBucket, type StatisticsResult, type StatisticsSort, type StatisticsPeriod, type ErrorBreakdown } from '../api/statistics';

const emit = defineEmits<{ manage: [phone: string] }>();
const PAGE_SIZE = 50;
const stats = ref<StatisticsResult | null>(null);
const loading = ref(false);
const error = ref('');
const bucket = ref<StatisticsBucket>('all');
const sort = ref<StatisticsSort>('rate');
const period = ref<StatisticsPeriod>('all');
const periodLabel = computed(() => ({ all: '全部累计', '7d': '近 7 天', '30d': '近 30 天' })[stats.value?.period ?? 'all']);
const untestedLabel = computed(() => !stats.value?.period || stats.value.period === 'all' ? '尚未使用' : '本期无记录');
const errorCategories: { key: keyof ErrorBreakdown; label: string }[] = [
  { key: 'expired', label: '号码过期' }, { key: 'invalid', label: '凭证失效' },
  { key: 'unavailable', label: '供应商故障' }, { key: 'bad_response', label: '格式异常' }, { key: 'other', label: '其他' },
];
const minimumSamples = ref(3);
const page = ref(1);
const search = ref('');
const appliedSearch = ref('');
const compact = ref(false);
let requestId = 0;
let controller: AbortController | undefined;
let refreshTimer: ReturnType<typeof setInterval> | undefined;

const buckets = computed<{ value: StatisticsBucket; label: string }[]>(() => [
  { value: 'all', label: '全部号码' }, { value: 'received', label: '接到过码' },
  { value: 'no_code', label: '已查询未接到码' }, { value: 'low', label: '接码偏低' },
  { value: 'untested', label: untestedLabel.value }, { value: 'errors', label: '有上游异常' },
]);
const coverageDescription = computed(() => stats.value ? `共 ${stats.value.summary.totalNumbers} 个号码，${stats.value.summary.receivedNumbers} 个接到过码，${stats.value.summary.noCodeNumbers} 个已查询未接到码，${stats.value.summary.untestedNumbers} 个${untestedLabel.value}，${stats.value.summary.unobservedNumbers} 个首条查询未完成` : '正在加载号码统计');

function share(count: number) { return `${stats.value?.summary.totalNumbers ? count * 100 / stats.value.summary.totalNumbers : 0}%`; }
function rate(value: number | null) { return value === null ? '—' : `${value.toFixed(1).replace(/\.0$/, '')}%`; }
function formatTime(value: string | null) {
  if (!value) return '—';
  return new Intl.DateTimeFormat('zh-CN', { timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hour12: false }).format(new Date(value));
}
function statusLabel(status: NumberStatistics['status']) {
  return { untested: untestedLabel.value, no_result: '尚无查询结果', received: '接到过验证码', low: '接码偏低', listening: '监听中', errors: '上游异常', no_code: '尚未观测到码' }[status];
}
function statusType(status: NumberStatistics['status']) {
  return ({ untested: 'info', no_result: 'info', received: 'success', low: 'danger', listening: 'primary', errors: 'warning', no_code: 'warning' } as const)[status];
}
function attentionDescription(item: NumberStatistics) {
  if (item.status === 'errors') return `${item.queryErrors} 次上游异常，暂无有效样本`;
  if (item.status === 'listening') return `${item.pendingRounds} 轮监听中，等待结果`;
  if (!item.uniqueCodeCount) return `已查询 ${item.queryCount} 次，尚未观测到验证码`;
  return `${item.codeRounds} / ${item.evaluatedRounds} 轮成功，成功率 ${rate(item.successRate)}`;
}
function rowClass({ row }: { row: NumberStatistics }) { return row.status === 'low' ? 'number-row-low' : ''; }

async function loadStatistics() {
  const id = ++requestId;
  controller?.abort();
  const current = new AbortController();
  controller = current;
  loading.value = true;
  error.value = '';
  try {
    const result = await getNumberStatistics({ q: appliedSearch.value, bucket: bucket.value, sort: sort.value, period: period.value, minimumSamples: minimumSamples.value, offset: (page.value - 1) * PAGE_SIZE, limit: PAGE_SIZE }, current.signal);
    if (id !== requestId || current.signal.aborted) return;
    const lastPage = Math.max(1, Math.ceil(result.total / PAGE_SIZE));
    if (page.value > lastPage) { page.value = lastPage; await loadStatistics(); return; }
    stats.value = result;
  } catch (cause) {
    if (id === requestId && !current.signal.aborted) error.value = `${(cause as Error).message}${stats.value ? '；当前保留上次成功加载的统计结果。' : ''}`;
  } finally {
    if (id === requestId) { loading.value = false; controller = undefined; }
  }
}
function resetAndLoad() { page.value = 1; void loadStatistics(); }
function chooseBucket(value: StatisticsBucket) { bucket.value = value; resetAndLoad(); }
function applySearch() { appliedSearch.value = search.value; resetAndLoad(); }
function updateCompact() { compact.value = window.innerWidth < 760; }

onMounted(() => {
  updateCompact();
  window.addEventListener('resize', updateCompact);
  void loadStatistics();
  refreshTimer = setInterval(() => { if (!loading.value && document.visibilityState === 'visible') void loadStatistics(); }, 30_000);
});
onBeforeUnmount(() => { requestId += 1; controller?.abort(); if (refreshTimer !== undefined) clearInterval(refreshTimer); window.removeEventListener('resize', updateCompact); });
</script>

<style scoped>
.number-statistics { --stats-green: #087354; --stats-amber: #a36f08; --stats-red: #b33b2e; display: grid; gap: 22px; }
.stats-heading, .stats-refresh, .coverage-main, .coverage-distribution__label, .ranking-heading, .details-heading, .statistics-pagination { display: flex; justify-content: space-between; gap: 18px; }
.stats-heading { align-items: flex-start; }
.stats-heading h1 { margin: 0; font-size: 28px; letter-spacing: -.7px; color: #15211d; }
.stats-heading p, .details-heading p { margin: 8px 0 0; color: #64726c; font-size: 13px; line-height: 1.7; }
.stats-refresh { align-items: center; flex-shrink: 0; flex-direction: column; gap: 8px; }
.stats-refresh .el-select { width: 150px; }
.period-description { margin: -10px 0 0; font-size: 12px; color: #64726c; }
.error-breakdown { display: flex; flex-wrap: wrap; align-items: center; gap: 12px 24px; padding: 16px 20px; background: #fff9ed; border: 1px solid #e9dbbc; border-radius: 8px; font-size: 13px; }
.error-breakdown b { margin-left: 8px; color: #87580d; }
.error-breakdown small { color: #64726c; font-size: 11px; }
.error-tags { display: flex; flex-wrap: wrap; gap: 5px; }
.stats-refresh span { font-size: 11px; color: #64726c; }
.stats-loading { padding: 32px; background: #fff; }
.coverage-panel { border: 1px solid #d7ded6; background: #fff; border-radius: 10px; overflow: hidden; }
.coverage-main { padding: 28px 30px; align-items: center; }
.coverage-score { min-width: 280px; }
.coverage-score > span { font-weight: 700; font-size: 15px; }
.coverage-score > div { display: flex; gap: 14px; align-items: baseline; margin: 10px 0; }
.coverage-score strong { color: var(--stats-green); font-size: 66px; line-height: 1; letter-spacing: -3px; font-variant-numeric: tabular-nums; }
.coverage-score > div > span { color: #64726c; font-size: 20px; }
.coverage-score small, .leader-content small { font-size: 12px; color: #64726c; line-height: 1.6; }
.coverage-distribution { flex: 1; max-width: 650px; min-width: 0; }
.coverage-distribution__label { align-items: baseline; margin-bottom: 15px; }
.coverage-distribution__label strong { font-size: 14px; }
.coverage-distribution__label > span { color: #64726c; font-size: 12px; }
.coverage-bar { display: flex; height: 36px; overflow: hidden; border-radius: 5px; background: #e5e9e7; }
.coverage-bar__received, .dot.received { background: var(--stats-green); }
.coverage-bar__none, .dot.none { background: #d8a546; }
.coverage-bar__pending, .dot.pending { background: #4d8b9b; }
.coverage-bar__untested, .dot.untested { background: #c7cfcb; }
.coverage-legend { display: grid; grid-template-columns: 1fr 1fr; gap: 12px 20px; margin-top: 18px; }
.coverage-legend > button, .coverage-legend > span { display: flex; gap: 8px; align-items: center; border: 0; background: transparent; padding: 2px 0; font-size: 12px; color: #44534d; text-align: left; }
.coverage-legend > button { cursor: pointer; }
.coverage-legend b { margin-left: auto; font-size: 16px; font-variant-numeric: tabular-nums; }
.dot { width: 9px; height: 9px; border-radius: 2px; flex-shrink: 0; }
.round-overview { display: grid; grid-template-columns: repeat(4, 1fr); background: #f8faf9; border-top: 1px solid #e3e9e5; }
.round-overview > div { padding: 18px 22px; border-right: 1px solid #e3e9e5; display: flex; align-items: flex-start; flex-direction: column; gap: 8px; }
.round-overview > div:last-child { border: 0; }
.round-overview > div > span { color: #64726c; font-size: 12px; }
.round-overview strong, .metric-link { color: #15211d; font-size: 27px; font-weight: 750; line-height: 1.2; font-variant-numeric: tabular-nums; }
.round-overview em { font-size: 19px; font-style: normal; font-weight: 500; color: #64726c; }
.round-overview > div > small { color: #64726c; font-size: 11px; line-height: 1.6; }
.metric-link { border: 0; background: none; padding: 0; cursor: pointer; }
.metric-link small { font-size: 13px; font-weight: 500; }
.metric-link.is-warning { color: var(--stats-red); }
.ranking-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 22px; }
.ranking-panel { padding: 22px 24px; background: #fff; border: 1px solid #d7ded6; border-radius: 8px; border-top: 3px solid var(--stats-green); }
.ranking-panel--attention { border-top-color: #d8a546; }
.ranking-heading { align-items: center; }
h2 { margin: 0; font-size: 17px; font-weight: 750; color: #15211d; }
.ranking-heading > span, .text-button { font-size: 11px; color: #64726c; }
.text-button { padding: 0; border: 0; background: transparent; cursor: pointer; text-decoration: underline; text-underline-offset: 3px; }
.leader-list, .attention-list { padding: 0; margin: 20px 0 0; list-style: none; }
.leader-list > li { display: flex; gap: 14px; align-items: flex-start; padding: 12px 0; border-bottom: 1px solid #eef1ef; }
.leader-list > li:last-child, .attention-list > li:last-child { border: 0; }
.leader-place { padding-top: 2px; font-size: 16px; font-weight: 700; color: #8a9791; width: 15px; }
.leader-list > li:first-child .leader-place { color: var(--stats-green); }
.leader-content { flex: 1; min-width: 0; }
.leader-content > div:first-child { display: flex; justify-content: space-between; align-items: baseline; gap: 10px; }
.leader-content strong { font-size: 18px; color: var(--stats-green); }
.leader-track { height: 5px; background: #edf3ef; margin: 8px 0; border-radius: 3px; overflow: hidden; }
.leader-track i { display: block; height: 100%; background: #118264; }
.leader-low .leader-content strong { color: var(--stats-red); }
.leader-low .leader-track i { background: var(--stats-red); }
.phone-link { border: 0; padding: 0; background: transparent; color: #1d2925; font-size: 14px; font-weight: 650; cursor: pointer; text-align: left; font-variant-numeric: tabular-nums; }
.phone-link:hover { color: var(--stats-green); text-decoration: underline; text-underline-offset: 3px; }
.attention-list > li { display: flex; justify-content: space-between; align-items: center; gap: 12px; padding: 17px 0; border-bottom: 1px solid #eef1ef; }
.attention-list > li > div { display: grid; gap: 7px; }
.attention-list span:not(.el-tag) { color: #64726c; font-size: 12px; }
.ranking-empty { min-height: 210px; display: flex; flex-direction: column; justify-content: center; align-items: flex-start; }
.ranking-empty strong { color: #64726c; font-size: 15px; }
.ranking-empty p { color: #8a9791; font-size: 12px; line-height: 1.8; max-width: 340px; margin-bottom: 0; }
.number-details { padding: 24px; background: #fff; border: 1px solid #d7ded6; border-radius: 8px; min-width: 0; }
.details-heading { align-items: center; margin-bottom: 18px; }
.sample-setting { display: flex; gap: 10px; align-items: center; font-size: 12px; color: #64726c; flex-shrink: 0; }
.sample-setting .el-select { width: 150px; }
.statistics-filters { display: grid; gap: 14px; margin-bottom: 20px; }
.bucket-buttons { display: flex; flex-wrap: wrap; gap: 6px; }
.bucket-buttons > button { padding: 7px 12px; background: #f5f7f6; border: 1px solid transparent; border-radius: 5px; cursor: pointer; color: #64726c; font-size: 12px; }
.bucket-buttons > button.selected { color: #075f47; background: #e8f3ed; border-color: #b9d9c8; font-weight: 700; }
.statistics-search { display: flex; gap: 8px; flex-wrap: wrap; }
.statistics-search .el-input { max-width: 230px; }
.statistics-search .el-select { width: 160px; }
.mobile-table-hint { color: #64726c; font-size: 11px; margin: 0 0 12px; }
.rate-cell { display: flex; align-items: baseline; gap: 9px; }
.rate-cell strong { font-size: 18px; font-variant-numeric: tabular-nums; }
.rate-cell span { color: #64726c; font-size: 11px; }
.rate-low { color: var(--stats-red); }
.cell-note { display: block; margin-top: 4px; color: #8a9791; font-size: 10px; }
.code-total { color: var(--stats-green); font-size: 17px; font-variant-numeric: tabular-nums; }
.statistics-table :deep(.number-row-low) { --el-table-tr-bg-color: #fff7f3; }
.statistics-pagination { align-items: center; margin-top: 16px; }
.statistics-pagination > span { color: #64726c; font-size: 12px; }
.statistics-notes { padding: 0 2px; color: #7b8982; font-size: 11px; line-height: 1.8; }
.statistics-notes p { margin: 0 0 6px; }
.statistics-notes strong { color: #64726c; margin-right: 5px; }
button:focus-visible { outline: 2px solid #28677a; outline-offset: 4px; }
@media (max-width: 1050px) { .coverage-main { align-items: flex-start; flex-direction: column; } .coverage-distribution { width: 100%; max-width: none; } .round-overview { grid-template-columns: 1fr 1fr; } .ranking-heading { align-items: flex-start; flex-direction: column; gap: 8px; } }
@media (max-width: 760px) { .stats-heading, .details-heading { flex-direction: column; align-items: flex-start; } .stats-refresh { flex-direction: row; flex-wrap: wrap; } .stats-heading h1 { font-size: 24px; } .coverage-main, .number-details, .ranking-panel { padding: 20px 16px; } .coverage-score strong { font-size: 56px; } .coverage-score { min-width: 0; } .ranking-grid { grid-template-columns: 1fr; } .round-overview > div { padding: 16px; } .statistics-pagination { flex-wrap: wrap; } .coverage-distribution__label > span { display: none; } .sample-setting { flex-wrap: wrap; } }
</style>
