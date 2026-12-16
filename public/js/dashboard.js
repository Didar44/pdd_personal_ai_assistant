// Дашборд: единственный источник данных — то, что уже реально записано (history/journal/activity-log
// в state.js) плюс список тем с сервера (/api/topics). Ничего не придумываем: при отсутствии данных
// показываем пустое состояние, а не нулевые проценты, которые выглядели бы как реальный результат.
import { t } from '../i18n.js';
import { request } from './api.js';
import { history, journal, stats, errorRate, getActivity, currentStreak, recentAccuracy, repeatedMistakes } from './state.js';
import { readJSON } from './storage.js';
import { roundStatus, nextRecommendedQuestion, showQuiz, startNewRound } from './trainer.js';
import { reviewMistakesPrompt, focusInput, openPhotoPicker } from './chat.js';

const EXAM_HISTORY_KEY = 'pdd-exam-history-v1'; // пока всегда пусто — Экзамен появится в фазе 4.
const MASTERY_MIN_ATTEMPTS = 3;
const MASTERY_THRESHOLD = 0.8;

let root, setView;
let allTopics = null; // кешируем: список тем не меняется между рендерами одной сессии.

async function loadTopics() {
  if (allTopics) return allTopics;
  try { allTopics = await request('/api/topics'); }
  catch { allTopics = Object.keys(history); } // сервер недоступен — хотя бы темы, которые уже встречались.
  return allTopics;
}

function overallTotals() {
  return Object.values(history).reduce((sum, entry) => ({
    right: sum.right + entry.right, total: sum.total + entry.total,
  }), { right: 0, total: 0 });
}

function masteredTopics() {
  return Object.keys(history).filter(topic => {
    const { right, total } = stats(topic);
    return total >= MASTERY_MIN_ATTEMPTS && right / total >= MASTERY_THRESHOLD;
  });
}

function completedExamCount() {
  const log = readJSON(EXAM_HISTORY_KEY, []);
  return Array.isArray(log) ? log.length : 0;
}

// Прозрачная оценка готовности: взвешенная сумма реальных сигналов, каждый — число от 0 до 1.
// Веса и их смысл показываются ученику рядом (details), а не скрываются внутри одной цифры.
function examReadiness(totals, topicsCount) {
  if (!totals.total) return null;
  const topicAccuracy = totals.right / totals.total;
  const topicCoverage = topicsCount ? Math.min(1, Object.keys(history).length / topicsCount) : 0;
  const recent = recentAccuracy(20) ?? topicAccuracy;
  const mistakePenalty = Math.min(1, repeatedMistakes() / 10);
  const examBonus = Math.min(1, completedExamCount() / 3);
  const score = 0.4 * topicAccuracy + 0.25 * topicCoverage + 0.2 * recent + 0.1 * (1 - mistakePenalty) + 0.05 * examBonus;
  return { score, topicAccuracy, topicCoverage, recent, mistakePenalty, examBonus };
}

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text != null) node.textContent = text;
  return node;
}

function statCard(label, value, hint) {
  const card = el('div', 'stat-card');
  card.append(el('p', 'stat-card-label', label), el('p', 'stat-card-value', value));
  if (hint) card.append(el('p', 'stat-card-hint', hint));
  return card;
}

function actionButton(label, className, onClick) {
  const button = el('button', className, label);
  button.type = 'button';
  button.addEventListener('click', onClick);
  return button;
}

function renderWelcome(totals) {
  const section = el('section', 'dash-welcome');
  const today = new Date();
  section.append(el('p', 'dash-greeting', t('dashboard.greeting')));
  section.append(el('p', 'muted dash-date', today.toLocaleDateString(undefined, { weekday: 'long', day: 'numeric', month: 'long' })));
  const todayCount = getActivity().filter(entry => entry.date === new Date().toISOString().slice(0, 10)).length;
  const streak = currentStreak();
  const summary = totals.total
    ? t('dashboard.summary', totals.total, Math.round(100 * totals.right / totals.total))
    : t('dashboard.summaryEmpty');
  section.append(el('p', 'muted dash-summary', summary));
  const badges = el('div', 'dash-badges');
  badges.append(el('span', 'badge', t('dashboard.today', todayCount)));
  if (streak > 0) badges.append(el('span', 'badge badge-streak', t('dashboard.streak', streak)));
  section.append(badges);
  return section;
}

function renderStats(totals, topicsCount) {
  const grid = el('div', 'stat-grid');
  const readiness = examReadiness(totals, topicsCount);
  const readinessCard = statCard(t('dashboard.readiness'),
    readiness ? `${Math.round(100 * readiness.score)}%` : '—',
    readiness ? t('dashboard.readinessHint') : t('dashboard.readinessEmpty'));
  if (readiness) {
    const details = el('details', 'readiness-details');
    const summary = el('summary', null, t('dashboard.readinessHow'));
    details.append(summary);
    const list = el('ul', 'readiness-breakdown');
    for (const [key, weight, value] of [
      ['dashboard.readinessAccuracy', 40, readiness.topicAccuracy],
      ['dashboard.readinessCoverage', 25, readiness.topicCoverage],
      ['dashboard.readinessRecent', 20, readiness.recent],
      ['dashboard.readinessMistakes', 10, 1 - readiness.mistakePenalty],
      ['dashboard.readinessExams', 5, readiness.examBonus],
    ]) {
      list.append(el('li', null, `${t(key)} (${weight}%): ${Math.round(100 * value)}%`));
    }
    details.append(list, el('p', 'muted readiness-disclaimer', t('dashboard.readinessDisclaimer')));
    readinessCard.append(details);
  }
  grid.append(
    readinessCard,
    statCard(t('dashboard.totalAnswered'), totals.total, null),
    statCard(t('dashboard.accuracy2'), totals.total ? `${Math.round(100 * totals.right / totals.total)}%` : '—', null),
    statCard(t('dashboard.mastered'), masteredTopics().length, t('dashboard.masteredHint')),
    statCard(t('dashboard.toReview2'), journal.mistakes.length, null),
    statCard(t('dashboard.streakCard'), currentStreak(), null),
  );
  return grid;
}

function renderContinue() {
  const section = el('section', 'dash-section');
  section.append(el('h2', null, t('dashboard.continue')));
  const roundInfo = roundStatus();
  const card = el('div', 'continue-card');
  if (roundInfo.total && roundInfo.solved < roundInfo.total) {
    card.append(el('p', null, t('dashboard.continueRound', roundInfo.solved, roundInfo.total)));
    card.append(actionButton(t('dashboard.continueButton'), 'primary', () => { setView('practice'); showQuiz()?.focus(); }));
  } else {
    const next = nextRecommendedQuestion();
    if (next) {
      card.append(el('p', null, t('dashboard.recommendedTopic', next.topic)));
      card.append(actionButton(t('dashboard.continueButton'), 'primary', () => { setView('practice'); showQuiz(next)?.focus(); }));
    } else {
      card.append(el('p', 'muted', t('dashboard.noQuestionsLeft')));
    }
  }
  section.append(card);
  return section;
}

async function renderRecommendations() {
  const section = el('section', 'dash-section');
  section.append(el('h2', null, t('dashboard.recommendations')));
  const list = el('div', 'recommendation-list');
  const cards = [];
  const repeated = repeatedMistakes();
  if (repeated > 0) {
    cards.push(buildRecommendation(t('dashboard.reasonRepeated', repeated), t('dashboard.reviewAction'),
      reviewMistakesPrompt));
  }
  const weakest = Object.keys(history)
    .filter(topic => stats(topic).total >= 1)
    .sort((a, b) => errorRate(b) - errorRate(a))[0];
  if (weakest && errorRate(weakest) > 0) {
    cards.push(buildRecommendation(
      t('dashboard.reasonWeak', weakest, Math.round(100 * (1 - errorRate(weakest)))),
      t('dashboard.practiceAction'),
      () => { setView('practice'); showQuiz(nextRecommendedQuestion())?.focus(); },
    ));
  }
  const topics = await loadTopics();
  const untried = topics.filter(topic => !(topic in history));
  if (untried.length) {
    cards.push(buildRecommendation(t('dashboard.reasonNew', untried[0]), t('dashboard.newRoundAction'),
      event => startNewRound(event.currentTarget)));
  }
  if (!cards.length) {
    list.append(el('p', 'muted', t('dashboard.noRecommendations')));
  } else {
    list.append(...cards.slice(0, 3));
  }
  section.append(list);
  return section;
}

function buildRecommendation(reason, actionLabel, onClick) {
  const card = el('div', 'recommendation-card');
  card.append(el('p', null, reason));
  card.append(actionButton(actionLabel, 'secondary', onClick));
  return card;
}

function renderQuickActions() {
  const section = el('section', 'dash-section');
  section.append(el('h2', null, t('dashboard.quickActions')));
  const grid = el('div', 'quick-actions');
  grid.append(
    actionButton(t('dashboard.actionPractice'), 'quick-action', () => { setView('practice'); showQuiz()?.focus(); }),
    actionButton(t('dashboard.actionExam'), 'quick-action', () => setView('exam')),
    actionButton(t('dashboard.actionReview'), 'quick-action', reviewMistakesPrompt),
    actionButton(t('dashboard.actionAsk'), 'quick-action', () => { setView('assistant'); focusInput(); }),
    actionButton(t('dashboard.actionPhoto'), 'quick-action', () => { setView('assistant'); focusInput(); openPhotoPicker(); }),
  );
  section.append(grid);
  return section;
}

export async function renderDashboard() {
  const totals = overallTotals();
  const topics = await loadTopics();
  root.replaceChildren(
    renderWelcome(totals),
    renderStats(totals, topics.length),
    renderContinue(),
    await renderRecommendations(),
    renderQuickActions(),
  );
}

export function initDashboard(injectedSetView) {
  setView = injectedSetView;
  root = document.querySelector('#dashboard-view');
}
