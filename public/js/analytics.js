// Центр аналитики: только то, что уже реально записано (history/activity-log, см. state.js) —
// без вымышленных метрик. Там, где спецификация просит метрику, для которой в проекте нет точных
// данных («число сессий»), используется прозрачно названный честный показатель (дни с активностью),
// а не придуманное число, похожее на то, что просили.
import { t } from '../i18n.js';
import { history, stats, errorRate, getActivity, overallTotals, mistakeSummaries, entriesInWindow,
        topicBreakdownOf } from './state.js';
import { horizontalBarChart, trendLine, statusColor, cssVar } from './charts.js';

let root;

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text != null) node.textContent = text;
  return node;
}

// На узких экранах график не сжимается (мелкий текст стал бы нечитаемым) — у него есть минимальная
// ширина, а когда она не помещается, появляется горизонтальная прокрутка внутри карточки, а не всей
// страницы: обычный, доступный с тачскрина способ показать насыщенные данными графики на телефоне.
function chartWrap(svg) {
  const wrap = el('div', 'chart-scroll');
  wrap.append(svg);
  return wrap;
}

function statCard(label, value, hint) {
  const card = el('div', 'stat-card');
  card.append(el('p', 'stat-card-label', label), el('p', 'stat-card-value', value));
  if (hint) card.append(el('p', 'stat-card-hint', hint));
  return card;
}

function activeDayCount() {
  return new Set(getActivity().map(entry => entry.date)).size;
}

function renderOverall(totals) {
  const section = el('section', 'dash-section');
  section.append(el('h2', null, t('analytics.overall')));
  const grid = el('div', 'stat-grid');
  grid.append(
    statCard(t('analytics.totalQuestions'), totals.total, null),
    statCard(t('analytics.correct'), totals.right, null),
    statCard(t('analytics.incorrect'), totals.total - totals.right, null),
    statCard(t('analytics.accuracy'), totals.total ? `${Math.round(100 * totals.right / totals.total)}%` : '—', null),
    statCard(t('analytics.sessions'), activeDayCount(), t('analytics.sessionsHint')),
  );
  section.append(grid);
  return section;
}

function renderTopicChart() {
  const section = el('section', 'dash-section');
  section.append(el('h2', null, t('analytics.byTopic')));
  const items = Object.keys(history).filter(topic => stats(topic).total >= 1)
    .map(topic => ({ label: topic, value: Math.round(100 * stats(topic).right / stats(topic).total) }))
    .sort((a, b) => a.value - b.value);
  if (!items.length) {
    section.append(el('p', 'muted', t('analytics.empty')));
    return section;
  }
  section.append(chartWrap(horizontalBarChart({
    items, max: 100, colorOf: item => statusColor(item.value / 100), valueText: item => `${item.value}%`,
  })));
  return section;
}

function weeklyAccuracyPoints() {
  const points = [];
  for (let week = 5; week >= 0; week -= 1) {
    const entries = entriesInWindow(7 * (week + 1), 7 * week);
    if (!entries.length) continue;
    const accuracy = entries.filter(entry => entry.correct).length / entries.length;
    const start = new Date(Date.now() - 7 * (week + 1) * 86_400_000);
    points.push({ label: start.toLocaleDateString(undefined, { day: 'numeric', month: 'short' }), value: Math.round(100 * accuracy) });
  }
  return points;
}

function renderTrend() {
  const section = el('section', 'dash-section');
  section.append(el('h2', null, t('analytics.trend')));
  const points = weeklyAccuracyPoints();
  if (points.length < 2) {
    section.append(el('p', 'muted', t('analytics.trendEmpty')));
    return section;
  }
  section.append(chartWrap(trendLine({ points, max: 100, valueText: point => `${point.value}%` })));
  return section;
}

function renderActivity() {
  const section = el('section', 'dash-section');
  section.append(el('h2', null, t('analytics.activity')));
  const byDate = new Map();
  for (const entry of getActivity()) byDate.set(entry.date, (byDate.get(entry.date) ?? 0) + 1);
  const items = [];
  for (let daysAgo = 13; daysAgo >= 0; daysAgo -= 1) {
    const date = new Date(Date.now() - daysAgo * 86_400_000);
    const key = date.toISOString().slice(0, 10);
    items.push({ label: date.toLocaleDateString(undefined, { day: 'numeric', month: 'short' }), value: byDate.get(key) ?? 0 });
  }
  if (!items.some(item => item.value > 0)) {
    section.append(el('p', 'muted', t('analytics.empty')));
    return section;
  }
  section.append(chartWrap(horizontalBarChart({ items, colorOf: () => cssVar('--accent'), valueText: item => String(item.value) })));
  return section;
}

function renderMistakeAnalytics() {
  const section = el('section', 'dash-section');
  section.append(el('h2', null, t('analytics.mistakes')));

  const mostMissed = mistakeSummaries().sort((a, b) => b.failCount - a.failCount).slice(0, 5);
  const hardestTopics = Object.keys(history).filter(topic => stats(topic).total >= 2)
    .sort((a, b) => errorRate(b) - errorRate(a)).slice(0, 5);
  const thisWeek = topicBreakdownOf(entriesInWindow(7, 0));
  const lastWeek = topicBreakdownOf(entriesInWindow(14, 7));
  const declining = Object.keys(thisWeek).filter(topic => {
    if (!(topic in lastWeek)) return false;
    return thisWeek[topic].right / thisWeek[topic].total < lastWeek[topic].right / lastWeek[topic].total;
  });

  const grid = el('div', 'analytics-mistake-grid');

  const missedCard = el('div', 'mistake-card');
  missedCard.append(el('h3', null, t('analytics.mostMissed')));
  if (mostMissed.length) {
    const list = el('ol', 'analytics-rank-list');
    for (const item of mostMissed) list.append(el('li', null, t('analytics.missedLine', item.topic, item.failCount)));
    missedCard.append(list);
  } else missedCard.append(el('p', 'muted', t('analytics.empty')));
  grid.append(missedCard);

  const hardestCard = el('div', 'mistake-card');
  hardestCard.append(el('h3', null, t('analytics.hardestTopics')));
  if (hardestTopics.length) {
    const list = el('ol', 'analytics-rank-list');
    for (const topic of hardestTopics) {
      const { right, total } = stats(topic);
      list.append(el('li', null, `${topic} — ${Math.round(100 * right / total)}%`));
    }
    hardestCard.append(list);
  } else hardestCard.append(el('p', 'muted', t('analytics.empty')));
  grid.append(hardestCard);

  const decliningCard = el('div', 'mistake-card');
  decliningCard.append(el('h3', null, t('analytics.declining')));
  decliningCard.append(el('p', 'muted', declining.length ? t('analytics.decliningLine', declining) : t('analytics.decliningEmpty')));
  grid.append(decliningCard);

  section.append(grid);
  return section;
}

export function renderAnalytics() {
  const totals = overallTotals();
  root.replaceChildren(
    renderOverall(totals),
    renderTopicChart(),
    renderTrend(),
    renderActivity(),
    renderMistakeAnalytics(),
  );
}

export function initAnalytics() {
  root = document.querySelector('#analytics-view');
}
