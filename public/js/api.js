import { t } from '../i18n.js';

export async function request(url, data) {
  const options = { signal: AbortSignal.timeout(120_000) };
  if (data) Object.assign(options, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(data) });
  const response = await fetch(url, options);
  const value = await response.json();
  if (!response.ok) throw new Error(value.error || t('requestFailed'));
  return value;
}

// Список тем не меняется в течение сессии — кешируем, чтобы дашборд и Центр тренировок не запрашивали
// его повторно при каждом открытии раздела.
let topicsPromise = null;
export function fetchTopics() {
  topicsPromise ??= request('/api/topics').catch(error => { topicsPromise = null; throw error; });
  return topicsPromise;
}
