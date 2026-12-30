import { createApiClient } from './http';

// 接码（短信）接口：只与本项目后端交互（/api/sms/*），由后端解析兑换码并转发到上游。
const api = createApiClient();

export interface SmsCard {
  code: string;
  phone: string;
}

export interface SmsFetchResult {
  phone: string;
  hasSms: boolean;
  code: string;
  content: string;
  isNew?: boolean;
  roundOutcome?: string;
}

interface BaseResult {
  ok: boolean;
  message?: string;
  errorCode?: string;
  retryable?: boolean;
}

// 后端业务失败时返回 HTTP 200 + ok:false，这里统一转成异常。
function unwrap<T extends BaseResult>(data: T): T {
  if (!data?.ok) {
    throw Object.assign(new Error(data?.message || '请求失败'), {
      errorCode: data?.errorCode, retryable: data?.retryable === true,
    });
  }
  return data;
}

// 校验兑换码，返回绑定的手机号（不含查询地址）。
export async function verifySmsCard(cardCode: string, signal?: AbortSignal): Promise<SmsCard> {
  const { data } = await api.post<BaseResult & { card?: SmsCard }>('/sms/card/verify', {
    cardCode: cardCode.trim(),
  }, { signal });
  const card = unwrap(data).card;
  if (!card) {
    throw new Error('兑换码校验返回为空');
  }
  return card;
}

// 拉取一次最新短信，可重复调用（长期接码）。
export async function fetchSms(cardCode: string, signal?: AbortSignal, roundId?: string): Promise<SmsFetchResult> {
  const { data } = await api.post<BaseResult & SmsFetchResult>('/sms/fetch', {
    cardCode: cardCode.trim(),
    roundId,
  }, { signal });
  const result = unwrap(data);
  return {
    phone: result.phone || '',
    hasSms: Boolean(result.hasSms),
    code: result.code || '',
    content: result.content || '',
    isNew: result.isNew !== false,
    roundOutcome: result.roundOutcome,
  };
}

export function createSmsRoundId(): string {
  if (typeof crypto.randomUUID === 'function') return crypto.randomUUID();
  // HTTP/IP 访问也支持 getRandomValues，不依赖仅安全上下文提供的 randomUUID。
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  bytes[6] = (bytes[6] & 15) | 64;
  bytes[8] = (bytes[8] & 63) | 128;
  const hex = [...bytes].map(value => value.toString(16).padStart(2, '0')).join('');
  return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`;
}

export async function finishSmsRound(cardCode: string, roundId: string, reason: 'cancelled' | 'timeout'): Promise<void> {
  // 页面关闭时仍尽力送达；是否超时由后端时钟判断，客户端不能伪造接码成功。
  await fetch('/api/sms/round/finish', {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, keepalive: true,
    body: JSON.stringify({ cardCode, roundId, reason }),
  });
}
