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
};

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
