import { createApiClient } from './http';
import { getAdminToken } from './admin';

export type StatisticsBucket = 'all' | 'received' | 'no_code' | 'low' | 'untested' | 'errors';
export type StatisticsSort = 'rate' | 'codes' | 'misses' | 'recent';
export type StatisticsPeriod = 'all' | '7d' | '30d';
export type ErrorBreakdown = Record<'expired' | 'invalid' | 'unavailable' | 'bad_response' | 'other', number>;

export interface NumberStatistics {
  phone: string;
  status: 'untested' | 'low' | 'received' | 'listening' | 'errors' | 'no_code' | 'no_result';
  successRate: number | null;
  rankEligible: boolean;
  startedRounds: number;
  evaluatedRounds: number;
  codeRounds: number;
  smsOnlyRounds: number;
  timeoutRounds: number;
  errorRounds: number;
  cancelledRounds: number;
  pendingRounds: number;
  queryCount: number;
  queryErrors: number;
  errorRecords: number;
  errorBreakdown: ErrorBreakdown;
  legacyQueries: number;
  uniqueSmsCount: number;
  uniqueCodeCount: number;
  activeMappings: number;
  lastQueryAt: string | null;
  lastCodeAt: string | null;
}

export interface StatisticsSummary {
  errorRecords: number;
  errorBreakdown: ErrorBreakdown;
  totalNumbers: number;
  activeNumbers: number;
  receivedNumbers: number;
  noCodeNumbers: number;
  untestedNumbers: number;
  lowRateNumbers: number;
  unobservedNumbers: number;
  startedRounds: number;
  evaluatedRounds: number;
  codeRounds: number;
  errorRounds: number;
  cancelledRounds: number;
  pendingRounds: number;
  queryCount: number;
  queryErrors: number;
  legacyQueries: number;
  uniqueSmsCount: number;
  uniqueCodeCount: number;
  successRate: number | null;
  trackingSince: string | null;
}

export interface StatisticsResult {
  period: StatisticsPeriod;
  windowStart: string | null;
  windowEnd: string;
  ok: boolean;
  message?: string;
  summary: StatisticsSummary;
  minimumSamples: number;
  lowRateThreshold: number;
  leaders: NumberStatistics[];
  attention: NumberStatistics[];
  items: NumberStatistics[];
  total: number;
  offset: number;
  limit: number;
  generatedAt: string;
}

const api = createApiClient({ getToken: getAdminToken });

export async function getNumberStatistics(options: {
  q: string; bucket: StatisticsBucket; sort: StatisticsSort; period: StatisticsPeriod; minimumSamples: number; offset: number; limit: number;
}, signal?: AbortSignal): Promise<StatisticsResult> {
  const { data } = await api.get<StatisticsResult>('/sms/admin/statistics', { params: options, signal });
  if (!data?.ok) throw new Error(data?.message || '号码统计加载失败');
  return data;
}
