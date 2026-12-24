<template>
  <!-- 未登录：居中登录卡 -->
  <div v-if="!authed" class="admin-login-wrap">
    <div class="admin-card admin-login">
      <div class="admin-card__head">
        <div>
          <p class="kicker">Login</p>
          <h3>管理员登录</h3>
        </div>
      </div>
      <el-form label-position="top" @submit.prevent>
        <el-form-item label="管理员口令">
          <el-input v-model.trim="tokenInput" type="password" show-password placeholder="ASKWHY_ADMIN_TOKEN" @keyup.enter="handleLogin" />
        </el-form-item>
        <el-button :loading="loggingIn" type="primary" style="width: 100%" @click="handleLogin">登 录</el-button>
      </el-form>
    </div>
  </div>

  <div v-else class="admin-workspace">
    <nav class="admin-section-nav" aria-label="接码后台功能">
      <div>
        <button :class="{ active: activeSection === 'statistics' }" :aria-pressed="activeSection === 'statistics'" @click="showSection('statistics')">号码统计</button>
        <button :class="{ active: activeSection === 'cards' }" :aria-pressed="activeSection === 'cards'" @click="showSection('cards')">卡密管理</button>
      </div>
      <el-button size="small" @click="handleLogout">退出登录</el-button>
    </nav>
    <SmsStatisticsPanel v-if="activeSection === 'statistics'" @manage="openNumberCards" />
    <div v-else class="admin-card">
      <div class="admin-card__head">
        <div><p class="kicker">SMS Management</p><h3>接码卡密管理</h3></div>
        <div class="admin-toolbar">
          <span style="font-size: 13px; color: var(--recharge-muted)">接码卡密 {{ smsTotal }}</span>
        </div>
      </div>
      <el-form label-position="top" @submit.prevent>
        <el-form-item label="接码卡密（每行一条，支持 手机号----查询URL 或 手机号|查询URL，最多 500 条号码）">
          <el-input
            v-model="smsImportRaw"
            type="textarea"
            :rows="4"
            :disabled="smsImporting || smsFileReading"
            resize="vertical"
            placeholder="13527097093----https://api.k8sms.com/q/xxxxxxxx"
          />
        </el-form-item>
        <div style="margin: -8px 0 18px; font-size: 12px; color: var(--recharge-muted)">
          <input ref="smsFileInput" type="file" accept=".txt,text/plain" hidden @change="handleSmsImportFile" />
          <el-button :disabled="smsImporting" :loading="smsFileReading" size="small" @click="smsFileInput?.click()">选择 TXT 文件</el-button>
          <span style="margin-left: 10px">也可粘贴文件全文，自动识别国家区号和整组链接说明。</span>
        </div>
        <el-form-item label="备注（可选）">
          <el-input v-model.trim="smsImportNote" maxlength="255" placeholder="例如 批次/来源" style="max-width: 360px" />
        </el-form-item>
        <el-button :loading="smsImporting" :disabled="smsFileReading" type="primary" @click="handleSmsImport">导入并生成兑换码</el-button>
      </el-form>

      <template v-if="smsImportResults.length">
        <div class="admin-result-bar">
          <span>导入结果</span>
          <strong>新建 {{ smsImportCreated }} / 共 {{ smsImportResults.length }}</strong>
          <el-button size="small" @click="copyNewSmsExternals">复制全部新兑换码</el-button>
        </div>
        <el-table :data="smsImportResults" border size="small" empty-text="无结果">
          <el-table-column label="手机号" min-width="140">
            <template #default="{ row }"><span class="mono">{{ row.phone || '-' }}</span></template>
          </el-table-column>
          <el-table-column label="兑换码" min-width="170">
            <template #default="{ row }"><span class="mono">{{ row.externalCode || '-' }}</span></template>
          </el-table-column>
          <el-table-column label="结果" width="90">
            <template #default="{ row }">
              <el-tag :type="smsImportTagType(row.status)" size="small">{{ smsImportLabel(row.status) }}</el-tag>
            </template>
          </el-table-column>
          <el-table-column label="说明" min-width="150" show-overflow-tooltip>
            <template #default="{ row }">{{ row.message || '-' }}</template>
          </el-table-column>
        </el-table>
      </template>

      <!-- 批量反查接码原始卡密：粘贴兑换码 → 反查 手机号----URL -->
      <div class="admin-card__head admin-section-gap">
        <div><p class="kicker">Lookup</p><h3>批量反查原始卡密</h3></div>
      </div>
      <el-form label-position="top" @submit.prevent>
        <el-form-item label="兑换码（每行一个，反查对应接码原始卡密，最多 500）">
          <el-input v-model="smsLookupRaw" type="textarea" :rows="4" resize="vertical" placeholder="SM 开头兑换码，每行一个" />
        </el-form-item>
        <el-button :loading="smsLookupLoading" type="primary" @click="handleSmsLookup">查询并反查原始卡密</el-button>
      </el-form>

      <template v-if="smsLookupResults.length">
        <div class="admin-result-bar">
          <span>反查结果</span>
          <strong>命中 {{ smsLookupFound }} / 共 {{ smsLookupResults.length }}</strong>
          <el-button size="small" @click="copyLookupReals(smsLookupResults)">复制全部原始卡密</el-button>
          <el-button size="small" @click="copyLookupDual(smsLookupResults)">复制双码</el-button>
          <el-button size="small" type="primary" plain @click="exportLookupDual(smsLookupResults)">导出双码CSV</el-button>
        </div>
        <el-table :data="smsLookupResults" border size="small" empty-text="无结果">
          <el-table-column label="输入兑换码" min-width="150">
            <template #default="{ row }"><span class="mono">{{ row.input }}</span></template>
          </el-table-column>
          <el-table-column label="手机号" min-width="130">
            <template #default="{ row }"><span class="mono">{{ row.phone || '-' }}</span></template>
          </el-table-column>
          <el-table-column label="完整卡密（手机号----URL）" min-width="240" show-overflow-tooltip>
            <template #default="{ row }">
              <span v-if="row.found" class="mono">{{ row.realCard }}</span>
              <el-tag v-else type="info" size="small">未找到</el-tag>
            </template>
          </el-table-column>
          <el-table-column label="操作" width="80">
            <template #default="{ row }">
              <el-button v-if="row.found" link type="primary" size="small" @click="copyText(row.realCard)">复制</el-button>
              <span v-else>-</span>
            </template>
          </el-table-column>
        </el-table>
      </template>

      <div class="admin-card__head admin-section-gap">
        <div><p class="kicker">SMS Cards</p><h3>接码卡密列表</h3></div>
        <div class="admin-toolbar">
          <span v-if="smsSelected.length" style="font-size: 13px; color: var(--recharge-muted)">已选 {{ smsSelected.length }}</span>
          <el-button :loading="smsBatching" :disabled="!smsSelected.length" size="small" @click="batchSms('enable')">批量启用</el-button>
          <el-button :loading="smsBatching" :disabled="!smsSelected.length" size="small" @click="batchSms('disable')">批量停用</el-button>
          <el-button :loading="smsBatching" :disabled="!smsSelected.length" size="small" type="danger" @click="batchSms('delete')">批量删除</el-button>
          <el-button :loading="smsExporting" size="small" type="primary" plain @click="exportSmsDual">{{ smsSelected.length ? '导出选中双码CSV' : smsAppliedSearch ? '导出筛选结果CSV' : '导出全部双码CSV' }}</el-button>
          <el-input v-model.trim="smsSearch" placeholder="搜兑换码/手机号" style="width: 180px" clearable @keyup.enter="searchSmsMappings" />
          <el-button :loading="smsLoading" @click="searchSmsMappings">查询 / 刷新</el-button>
        </div>
      </div>
      <el-table v-loading="smsLoading" :data="smsMappings" border empty-text="暂无接码卡密" @selection-change="onSmsSelectionChange">
        <el-table-column type="selection" width="44" />
        <el-table-column label="兑换码" min-width="170">
          <template #default="{ row }">
            <span class="mono">{{ row.externalCode }}</span>
            <el-button link type="primary" size="small" @click="copyText(row.externalCode)">复制</el-button>
          </template>
        </el-table-column>
        <el-table-column label="手机号" min-width="140">
          <template #default="{ row }"><span class="mono">{{ row.phone || '-' }}</span></template>
        </el-table-column>
        <el-table-column label="完整卡密（手机号----URL）" min-width="240" show-overflow-tooltip>
          <template #default="{ row }">
            <span class="mono">{{ row.realCard || '-' }}</span>
          </template>
        </el-table-column>
        <el-table-column label="状态" width="100">
          <template #default="{ row }">
            <el-tag :type="mappingStatusType(row.status)" size="small">
              {{ mappingStatusLabel(row.status) }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="备注" min-width="110" show-overflow-tooltip>
          <template #default="{ row }">{{ row.note || '-' }}</template>
        </el-table-column>
        <el-table-column label="操作" width="200">
          <template #default="{ row }">
            <template v-if="row.status !== 'reissued'">
              <el-button link type="primary" size="small" @click="toggleSmsStatus(row)">
                {{ row.status === 'active' ? '停用' : '启用' }}
              </el-button>
              <el-button link type="warning" size="small" @click="reissueSmsMappingRow(row)">重新生成</el-button>
            </template>
            <el-button link type="danger" size="small" @click="removeSmsMapping(row)">删除</el-button>
          </template>
        </el-table-column>
      </el-table>
      <el-pagination v-model:current-page="smsPage" :page-size="SMS_PAGE_SIZE" :pager-count="5" :total="smsTotal" layout="total, prev, pager, next" @current-change="loadSmsMappings" />
    </div>
  </div>
</template>

<script setup lang="ts">
import { ElMessage, ElMessageBox } from 'element-plus';
import { computed, onMounted, ref, type Ref } from 'vue';
import SmsStatisticsPanel from '../components/SmsStatisticsPanel.vue';
import {
  adminCheck, batchSmsMappings, deleteSmsMapping, exportSmsMappings, getAdminToken,
  importSmsMappings, listSmsMappings, lookupSmsMappings, reissueSmsMapping,
  setAdminToken, updateSmsMappingStatus,
  type BatchAction, type LookupResultItem, type SmsImportResultItem, type SmsMappingItem,
} from '../api/admin';

const authed = ref(false);
const activeSection = ref<'statistics' | 'cards'>('statistics');
const tokenInput = ref('');
const loggingIn = ref(false);
const smsLookupRaw = ref('');
const smsLookupLoading = ref(false);
const smsLookupResults = ref<LookupResultItem[]>([]);
const smsLookupFound = computed(() => smsLookupResults.value.filter((r) => r.found).length);
const smsImportRaw = ref('');
const smsFileInput = ref<HTMLInputElement | null>(null);
const smsFileReading = ref(false);
const smsImportNote = ref('');
const smsImporting = ref(false);
const smsImportResults = ref<SmsImportResultItem[]>([]);
const smsImportCreated = ref(0);
const smsMappings = ref<SmsMappingItem[]>([]);
const smsLoading = ref(false);
const smsSearch = ref('');
const smsSelected = ref<SmsMappingItem[]>([]);
const smsBatching = ref(false);
const SMS_PAGE_SIZE = 100;
const smsPage = ref(1);
const smsTotal = ref(0);
const smsAppliedSearch = ref('');
const smsExporting = ref(false);
let smsLoadId = 0;

function fallbackCopy(text: string): boolean {
  // 非安全上下文（http://IP 访问）下 navigator.clipboard 不可用，退回 execCommand。
  const ta = document.createElement('textarea');
  ta.value = text;
  ta.setAttribute('readonly', '');
  ta.style.position = 'fixed';
  ta.style.top = '-9999px';
  ta.style.opacity = '0';
  document.body.appendChild(ta);
  ta.focus();
  ta.select();
  let ok = false;
  try {
    ok = document.execCommand('copy');
  } catch {
    ok = false;
  }
  document.body.removeChild(ta);
  return ok;
}

async function copyText(text: string) {
  try {
    if (navigator.clipboard && window.isSecureContext) {
      await navigator.clipboard.writeText(text);
      ElMessage.success('已复制');
      return;
    }
  } catch {
    // 安全上下文下仍失败则继续走兜底
  }
  if (fallbackCopy(text)) {
    ElMessage.success('已复制');
  } else {
    ElMessage.warning('复制失败，请手动选择文本复制');
  }
}

function copyLookupReals(results: LookupResultItem[]) {
  const cards = results.filter((r) => r.found && r.realCard).map((r) => r.realCard);
  if (!cards.length) {
    ElMessage.warning('没有可复制的原始卡密');
    return;
  }
  void copyText(cards.join('\n'));
}

function exportLookupDual(results: LookupResultItem[]) {
  const found = results.filter((r) => r.found && r.realCard);
  if (!found.length) {
    ElMessage.warning('没有命中的可导出');
    return;
  }
  const esc = (v: string) => `"${String(v ?? '').replace(/"/g, '""')}"`;
  const lines = ['映射后码,原码', ...found.map((r) => `${esc(r.externalCode || r.input)},${esc(r.realCard)}`)];
  const content = '﻿' + lines.join('\r\n'); // BOM，Excel 中文不乱码
  const blob = new Blob([content], { type: 'text/csv;charset=utf-8' });
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = `lookup-dual-${found.length}.csv`;
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(url);
  ElMessage.success(`已导出 ${found.length} 条（映射后码/原码）`);
}

function copyLookupDual(results: LookupResultItem[]) {
  const lines = results
    .filter((r) => r.found && r.realCard)
    .map((r) => `${r.externalCode || r.input}----${r.realCard}`);
  if (!lines.length) {
    ElMessage.warning('没有命中的可复制');
    return;
  }
  void copyText(lines.join('\n'));
}

async function handleSmsLookup() {
  const codes = Array.from(new Set(smsLookupRaw.value.split(/\r?\n/).map((s) => s.trim()).filter(Boolean)));
  if (!codes.length) {
    ElMessage.warning('请至少输入一个兑换码');
    return;
  }
  smsLookupLoading.value = true;
  try {
    smsLookupResults.value = await lookupSmsMappings(codes);
    ElMessage.success(`反查完成，命中 ${smsLookupFound.value} / ${smsLookupResults.value.length}`);
  } catch (error) {
    ElMessage.error((error as Error).message);
  } finally {
    smsLookupLoading.value = false;
  }
}

async function handleLogin() {
  if (!tokenInput.value) {
    ElMessage.warning('请输入管理员口令');
    return;
  }
  loggingIn.value = true;
  setAdminToken(tokenInput.value);
  try {
    await adminCheck();
    authed.value = true;
    if (activeSection.value === 'cards') await loadSmsMappings();
  } catch (error) {
    setAdminToken('');
    ElMessage.error((error as Error).message);
  } finally {
    loggingIn.value = false;
  }
}

function showSection(section: 'statistics' | 'cards') {
  activeSection.value = section;
  if (section === 'cards') void loadSmsMappings();
}

function openNumberCards(phone: string) {
  activeSection.value = 'cards';
  smsSearch.value = phone;
  smsPage.value = 1;
  void loadSmsMappings();
}

function handleLogout() {
  activeSection.value = 'statistics';
  smsLoadId += 1;
  setAdminToken('');
  authed.value = false;
  tokenInput.value = '';
  smsMappings.value = [];
  smsImportResults.value = [];
  smsLookupResults.value = [];
  smsSelected.value = [];
  smsTotal.value = 0;
  smsPage.value = 1;
  smsSearch.value = '';
  smsAppliedSearch.value = '';
}

function smsImportLabel(status: string) {
  return { created: '已生成', exists: '已存在', duplicate: '重复', invalid: '格式错误' }[status] || status;
}

function smsImportTagType(status: string) {
  return { created: 'success', exists: 'warning', duplicate: 'info', invalid: 'danger' }[status] || 'info';
}

function copyNewSmsExternals() {
  const codes = smsImportResults.value
    .filter((r) => r.status === 'created' && r.externalCode)
    .map((r) => r.externalCode as string);
  if (!codes.length) {
    ElMessage.warning('没有新生成的兑换码');
    return;
  }
  void copyText(codes.join('\n'));
}

async function handleSmsImportFile(event: Event) {
  const input = event.target as HTMLInputElement;
  const file = input.files?.[0];
  if (!file) return;
  smsFileReading.value = true;
  try {
    if (file.size > 2 * 1024 * 1024) throw new Error('TXT 文件不能超过 2 MB');
    const text = new TextDecoder('utf-8', { fatal: true }).decode(await file.arrayBuffer());
    if (text.includes('\0')) throw new Error('文件不是有效的文本文件');
    if (!text.trim()) throw new Error('TXT 文件没有可导入内容');
    smsImportRaw.value = text;
    ElMessage.success('文件已读取，请检查内容后点击导入');
  } catch (cause) {
    ElMessage.error(cause instanceof TypeError ? '无法读取，请使用 UTF-8 编码的 TXT 文件' : (cause as Error).message);
  } finally {
    input.value = '';
    smsFileReading.value = false;
  }
}

async function handleSmsImport() {
  if (smsFileReading.value) return;
  const cards = smsImportRaw.value.split(/\r\n?|\n/).map(s => s.trim()).filter(Boolean);
  if (!cards.length) {
    ElMessage.warning('请至少输入一个接码卡密');
    return;
  }
  smsImporting.value = true;
  try {
    const r = await importSmsMappings(cards, smsImportNote.value);
    smsImportResults.value = r.results;
    smsImportCreated.value = r.created;
    ElMessage.success(`导入完成，新建 ${r.created} 条${r.ignoredLines ? `，已跳过 ${r.ignoredLines} 行说明` : ''}`);
    smsImportRaw.value = '';
    await loadSmsMappings();
  } catch (error) {
    ElMessage.error((error as Error).message);
  } finally {
    smsImporting.value = false;
  }
}

async function loadSmsMappings() {
  const id = ++smsLoadId;
  const q = smsSearch.value;
  smsLoading.value = true;
  try {
    const result = await listSmsMappings(q, (smsPage.value - 1) * SMS_PAGE_SIZE, SMS_PAGE_SIZE);
    if (id !== smsLoadId || !authed.value) return;
    smsTotal.value = result.total;
    const lastPage = Math.max(1, Math.ceil(result.total / SMS_PAGE_SIZE));
    if (smsPage.value > lastPage) {
      smsPage.value = lastPage;
      await loadSmsMappings();
      return;
    }
    smsMappings.value = result.items;
    smsSelected.value = [];
    smsAppliedSearch.value = q;
  } catch (error) {
    if (id === smsLoadId && authed.value) ElMessage.error((error as Error).message);
  } finally {
    if (id === smsLoadId) smsLoading.value = false;
  }
}

function searchSmsMappings() {
  smsPage.value = 1;
  void loadSmsMappings();
}

async function toggleSmsStatus(row: SmsMappingItem) {
  const next = row.status === 'active' ? 'disabled' : 'active';
  try {
    await updateSmsMappingStatus(row.id, next);
    row.status = next;
    ElMessage.success('已更新');
  } catch (error) {
    ElMessage.error((error as Error).message);
  }
}

async function reissueSmsMappingRow(row: SmsMappingItem) {
  try {
    await ElMessageBox.confirm(
      `确认为兑换码 ${row.externalCode} 重新生成新码？旧码将立即失效，新码指向同一张接码卡密。`,
      '重新生成确认',
      { type: 'warning', confirmButtonText: '确认生成' },
    );
  } catch {
    return;
  }
  try {
    const next = await reissueSmsMapping(row.id);
    await loadSmsMappings();
    ElMessage.success(next ? `已生成新兑换码 ${next}` : '已重新生成');
    if (next) void copyText(next);
  } catch (error) {
    ElMessage.error((error as Error).message);
  }
}

async function removeSmsMapping(row: SmsMappingItem) {
  try {
    await ElMessageBox.confirm(`确认删除兑换码 ${row.externalCode} 的接码卡密？`, '删除确认', { type: 'warning' });
  } catch {
    return;
  }
  try {
    await deleteSmsMapping(row.id);
    await loadSmsMappings();
    ElMessage.success('已删除');
  } catch (error) {
    ElMessage.error((error as Error).message);
  }
}

const BATCH_LABELS: Record<BatchAction, string> = { enable: '启用', disable: '停用', delete: '删除' };

function onSmsSelectionChange(rows: SmsMappingItem[]) {
  smsSelected.value = rows;
}

async function runBatch<T extends { id: number }>(
  action: BatchAction,
  selected: T[],
  apiCall: (ids: number[], action: BatchAction) => Promise<number>,
  reload: () => Promise<void>,
  busy: Ref<boolean>,
) {
  if (!selected.length) {
    ElMessage.warning('请先勾选要操作的卡密');
    return;
  }
  const label = BATCH_LABELS[action];
  if (action === 'delete') {
    try {
      await ElMessageBox.confirm(`确认删除选中的 ${selected.length} 条卡密？此操作不可恢复。`, '批量删除确认', {
        type: 'warning',
        confirmButtonText: '确认删除',
      });
    } catch {
      return;
    }
  }
  busy.value = true;
  try {
    const affected = await apiCall(selected.map((r) => r.id), action);
    ElMessage.success(`已${label} ${affected} 条`);
    await reload();
  } catch (error) {
    ElMessage.error((error as Error).message);
  } finally {
    busy.value = false;
  }
}

function batchSms(action: BatchAction) {
  void runBatch(action, smsSelected.value, batchSmsMappings, loadSmsMappings, smsBatching);
}

async function exportSmsDual() {
  if (smsExporting.value) return;
  const selected = [...smsSelected.value];
  const q = smsAppliedSearch.value;
  smsExporting.value = true;
  try {
    let blob: Blob;
    if (selected.length) {
      const esc = (v: string) => `"${String(v ?? '').replace(/"/g, '""')}"`;
      const lines = ['原码,映射后码', ...selected.map((row) => `${esc(row.realCard)},${esc(row.externalCode)}`)];
      blob = new Blob(['\ufeff' + lines.join('\r\n')], { type: 'text/csv;charset=utf-8' });
    } else {
      blob = await exportSmsMappings(q);
    }
    if (!authed.value) return;
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = selected.length ? `sms-dual-selected-${selected.length}.csv` : 'sms-dual-all.csv';
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
    ElMessage.success('双码CSV已导出');
  } catch (error) {
    if (authed.value) ElMessage.error((error as Error).message);
  } finally {
    smsExporting.value = false;
  }
}

function mappingStatusLabel(status: string) {
  return { active: '启用', disabled: '停用', reissued: '已重发' }[status] || status;
}

function mappingStatusType(status: string) {
  return { active: 'success', disabled: 'info', reissued: 'info' }[status] || 'info';
}

onMounted(async () => {
  if (!getAdminToken()) return;
  try {
    await adminCheck();
    authed.value = true;
    if (activeSection.value === 'cards') await loadSmsMappings();
  } catch {
    setAdminToken('');
  }
});
</script>
