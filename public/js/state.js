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
};
const ACTIVITY_LIMIT = 300;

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

export function logActivity({ topic, questionId, correct }) {
  const log = readJSON(KEYS.activity, []);
  const entries = Array.isArray(log) ? log : [];
  entries.push({ date: todayKey(), topic, questionId, correct: Boolean(correct), timestamp: Date.now() });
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
