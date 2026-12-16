// Прогресс по темам и журнал ошибок/решённых задач: общие данные между чатом (отправляет их серверу
// как контекст профиля) и тренажёром (обновляет их после каждого ответа).
import { readJSON, writeJSON } from './storage.js';

export const KEYS = {
  progress: 'pdd-study-progress-v1',
  journal: 'pdd-study-journal-v1',
  chats: 'pdd-chats-v1',
  activeChat: 'pdd-active-chat',
  round: 'pdd-round-v1',
  usedRules: 'pdd-used-rules-v1',
  theme: 'pdd-theme',
  activity: 'pdd-activity-log-v1',
  goals: 'pdd-goals-v1',
  plan: 'pdd-study-plan-v1',
};
const ACTIVITY_LIMIT = 500;

export const history = readJSON(KEYS.progress, {});

const storedJournal = readJSON(KEYS.journal, {});
// mistakes: задания, где ученик ошибся и ещё не исправился; answered: все решённые задания.
export const journal = {
  mistakes: Array.isArray(storedJournal.mistakes) ? storedJournal.mistakes.slice(-20) : [],
  answered: Array.isArray(storedJournal.answered) ? storedJournal.answered.slice(-50) : [],
};

export function saveProgress() {
  writeJSON(KEYS.progress, history);
  writeJSON(KEYS.journal, journal);
}

export function stats(topic) {
  return history[topic] ?? { right: 0, total: 0 };
}

export function overallTotals() {
  return Object.values(history).reduce((sum, entry) => ({
    right: sum.right + entry.right, total: sum.total + entry.total,
  }), { right: 0, total: 0 });
}

export function errorRate(topic) {
  const { right, total } = stats(topic);
  return total ? (total - right) / total : 0;
}

// Тема с наименьшей точностью среди тех, что уже практиковались — используется и дашбордом, и
// тренажёром («рекомендуем дальше»), чтобы не дублировать один и тот же подсчёт в двух местах.
export function weakestTopic() {
  return Object.keys(history).filter(topic => stats(topic).total >= 1).sort((a, b) => errorRate(b) - errorRate(a))[0];
}

// --- Журнал активности ----------------------------------------------------------------------
// В отличие от journal.mistakes/answered (только готовые 30 задач, см. app.py:StudyAgent.by_id),
// здесь — каждый отвеченный вопрос, включая сгенерированные тренажёром. Нужен дашборду и аналитике
// для реальных «недавних результатов», серии дней занятий и повторяющихся ошибок.
function todayKey(date = new Date()) {
  return date.toISOString().slice(0, 10);
}

export function logActivity({ topic, questionId, correct, ruleIds }) {
  const log = readJSON(KEYS.activity, []);
  const entries = Array.isArray(log) ? log : [];
  entries.push({ date: todayKey(), topic, questionId, correct: Boolean(correct),
                ruleIds: Array.isArray(ruleIds) ? ruleIds : [], timestamp: Date.now() });
  writeJSON(KEYS.activity, entries.slice(-ACTIVITY_LIMIT));
}

export function getActivity() {
  const log = readJSON(KEYS.activity, []);
  return Array.isArray(log) ? log : [];
}

export function currentStreak(today = new Date()) {
  const days = new Set(getActivity().map(entry => entry.date));
  let streak = 0;
  const cursor = new Date(today);
  // Если сегодня ещё не занимались, серия не обрывается немедленно — отсчёт просто начинается со вчера.
  if (!days.has(todayKey(cursor))) cursor.setDate(cursor.getDate() - 1);
  while (days.has(todayKey(cursor))) {
    streak += 1;
    cursor.setDate(cursor.getDate() - 1);
  }
  return streak;
}

export function recentAccuracy(count = 20) {
  const recent = getActivity().slice(-count);
  if (!recent.length) return null;
  return recent.filter(entry => entry.correct).length / recent.length;
}

export function repeatedMistakes() {
  const failuresById = new Map();
  for (const entry of getActivity()) {
    if (!entry.correct) failuresById.set(entry.questionId, (failuresById.get(entry.questionId) ?? 0) + 1);
  }
  return [...failuresById.entries()].filter(([, count]) => count > 1).length;
}

// --- Еженедельные сравнения (AI Learning Coach) ----------------------------------------------
// Скользящее окно «последние 7 дней» / «7 дней до этого», а не календарная неделя: отчёт одинаково
// понятен независимо от того, в какой день недели ученик его открыл.
export function entriesInWindow(startDaysAgo, endDaysAgo) {
  const now = Date.now();
  const from = now - startDaysAgo * 86_400_000;
  const to = now - endDaysAgo * 86_400_000;
  return getActivity().filter(entry => entry.timestamp >= from && entry.timestamp < to);
}

export function accuracyOf(entries) {
  if (!entries.length) return null;
  return entries.filter(entry => entry.correct).length / entries.length;
}

export function topicBreakdownOf(entries) {
  const breakdown = {};
  for (const entry of entries) {
    const bucket = breakdown[entry.topic] ?? { right: 0, total: 0 };
    bucket.total += 1;
    if (entry.correct) bucket.right += 1;
    breakdown[entry.topic] = bucket;
  }
  return breakdown;
}

export function missedRuleFrequency(entries, limit = 3) {
  const counts = new Map();
  for (const entry of entries) {
    if (entry.correct) continue;
    for (const ruleId of entry.ruleIds ?? []) counts.set(ruleId, (counts.get(ruleId) ?? 0) + 1);
  }
  return [...counts.entries()].sort((a, b) => b[1] - a[1]).slice(0, limit);
}

// --- Цели и план занятий (AI Learning Coach) --------------------------------------------------
const DEFAULT_GOALS = { dailyQuestionTarget: 10, preferredDays: [1, 2, 3, 4, 5] }; // пн–пт, 0=вс
export const goals = { ...DEFAULT_GOALS, ...readJSON(KEYS.goals, {}) };

export function saveGoals() {
  writeJSON(KEYS.goals, goals);
}

export function todayCount() {
  const key = todayKey();
  return getActivity().filter(entry => entry.date === key).length;
}

export function loadPlan() {
  return readJSON(KEYS.plan, null);
}

export function savePlan(plan) {
  writeJSON(KEYS.plan, plan);
}

// --- Ошибки и мастерство по вопросу (Mistakes & Learning) --------------------------------------
// «Освоено» — это не один верный ответ подряд: нужно минимум 2 последних подряд верных ответа,
// сделанных в РАЗНЫЕ дни (небольшой honest-эквивалент интервальных повторений без полноценного SRS).
export function attemptsFor(questionId) {
  return getActivity().filter(entry => entry.questionId === questionId).sort((a, b) => a.timestamp - b.timestamp);
}

export function masteryOf(questionId) {
  const attempts = attemptsFor(questionId);
  if (!attempts.length) return 'new';
  if (!attempts[attempts.length - 1].correct) return 'struggling';
  const dates = new Set();
  let consecutiveCorrect = 0;
  for (let index = attempts.length - 1; index >= 0; index -= 1) {
    if (!attempts[index].correct) break;
    consecutiveCorrect += 1;
    dates.add(attempts[index].date);
  }
  return consecutiveCorrect >= 2 && dates.size >= 2 ? 'mastered' : 'reinforcing';
}

// Сводка по каждому вопросу, где хоть раз была ошибка — используется журналом ошибок (Mistakes
// Center). journal.mistakes/review_mistakes (agent.py) не трогаем: это отдельный, более узкий
// механизм (только 30 готовых задач), которым уже пользуется чат, и его поведение не меняется.
export function mistakeSummaries() {
  const byQuestion = new Map();
  for (const entry of getActivity()) {
    const existing = byQuestion.get(entry.questionId) ?? {
      questionId: entry.questionId, topic: entry.topic, ruleIds: entry.ruleIds ?? [],
      failCount: 0, totalAttempts: 0, lastAttempt: 0,
    };
    existing.totalAttempts += 1;
    if (!entry.correct) existing.failCount += 1;
    if (entry.ruleIds?.length) existing.ruleIds = entry.ruleIds;
    existing.lastAttempt = Math.max(existing.lastAttempt, entry.timestamp);
    byQuestion.set(entry.questionId, existing);
  }
  return [...byQuestion.values()]
    .filter(item => item.failCount > 0)
    .map(item => ({ ...item, mastery: masteryOf(item.questionId) }))
    .filter(item => item.mastery !== 'mastered')
    .sort((a, b) => b.lastAttempt - a.lastAttempt);
}
