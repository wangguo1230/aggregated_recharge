import { createApiClient } from './http';

const TOKEN_KEY = 'askwhy:adminToken';

export function getAdminToken(): string {
  try {
    return localStorage.getItem(TOKEN_KEY) || '';
  } catch {
    return '';
  }
}

export function setAdminToken(token: string): void {
  try {
    if (token) localStorage.setItem(TOKEN_KEY, token);
    else localStorage.removeItem(TOKEN_KEY);
  } catch {
    // 忽略
  }
}

const api = createApiClient({ getToken: getAdminToken });

const IMPORT_TIMEOUT = 180_000;

export type BatchAction = 'enable' | 'disable' | 'delete';

export interface LookupResultItem {
  input: string;
  found: boolean;
  externalCode: string;
  realCard: string;
  phone?: string;
  status?: string;
}

interface BaseResult {
  ok: boolean;
  message?: string;
}

function unwrap<T extends BaseResult>(data: T): T {
  if (!data?.ok) throw new Error(data?.message || '请求失败');
  return data;
}

export async function adminCheck(): Promise<void> {
  const { data } = await api.post<BaseResult>('/sms/admin/session', {});
  unwrap(data);
}

export interface SmsMappingItem {
  id: number;
  externalCode: string;
  phone: string;
  realCard: string;
  status: string;
  note: string;
  createdAt: string;
}

export interface SmsImportResultItem {
  phone: string;
  externalCode?: string;
  status: string;
  message?: string;
}

export async function importSmsMappings(
  realCards: string[],
  note = '',
): Promise<{ created: number; total: number; ignoredLines: number; results: SmsImportResultItem[] }> {
  const { data } = await api.post<BaseResult & { created: number; total: number; ignoredLines?: number; results: SmsImportResultItem[] }>(
    '/sms/admin/mappings/import',
    { realCards, note },
    { timeout: IMPORT_TIMEOUT },
  );
  const r = unwrap(data);
  return { created: r.created, total: r.total, ignoredLines: r.ignoredLines || 0, results: r.results };
}

export async function listSmsMappings(q = '', offset = 0, limit = 100): Promise<{ items: SmsMappingItem[]; total: number }> {
  const { data } = await api.get<BaseResult & { items: SmsMappingItem[]; total: number }>('/sms/admin/mappings', {
    params: { q, offset, limit },
  });
  const result = unwrap(data);
  return { items: result.items || [], total: result.total };
}

export async function exportSmsMappings(q = ''): Promise<Blob> {
  const { data } = await api.get<Blob>('/sms/admin/mappings/export', {
    params: { q }, responseType: 'blob', timeout: IMPORT_TIMEOUT,
  });
  return data;
}

export async function lookupSmsMappings(externalCodes: string[]): Promise<LookupResultItem[]> {
  const { data } = await api.post<BaseResult & { results: LookupResultItem[] }>('/sms/admin/mappings/lookup', {
    externalCodes,
  });
  return unwrap(data).results || [];
}

export async function updateSmsMappingStatus(id: number, status: 'active' | 'disabled'): Promise<void> {
  const { data } = await api.patch<BaseResult>(`/sms/admin/mappings/${id}`, { status });
  unwrap(data);
}

export async function reissueSmsMapping(id: number): Promise<string> {
  const { data } = await api.post<BaseResult & { externalCode?: string }>(`/sms/admin/mappings/${id}/reissue`, {});
  return unwrap(data).externalCode || '';
}

export async function deleteSmsMapping(id: number): Promise<void> {
  const { data } = await api.delete<BaseResult>(`/sms/admin/mappings/${id}`);
  unwrap(data);
}

export async function batchSmsMappings(ids: number[], action: BatchAction): Promise<number> {
  const { data } = await api.post<BaseResult & { affected: number }>('/sms/admin/mappings/batch', { ids, action });
  return unwrap(data).affected || 0;
}
