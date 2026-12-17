// AI Learning Coach: план на неделю, дневная цель и еженедельный отчёт — всё строится из тех же
// реальных данных, что и дашборд (history/activity-log), просто смотрит на них по-другому: план
// распределяет темы по дням недели, отчёт сравнивает последние 7 дней с предыдущими 7 днями.
// Серии дней (streak) уже считаются в state.js (currentStreak) — здесь не дублируются.
import { t } from '../i18n.js';
import { fetchTopics } from './api.js';
import {
  history, stats, errorRate, goals, saveGoals, todayCount, loadPlan, savePlan,
  entriesInWindow, accuracyOf, topicBreakdownOf, missedRuleFrequency, weakestTopic,
} from './state.js';
import { startConfiguredRound } from './trainer.js';

const DAY_NAMES_KEY = ['coach.sun', 'coach.mon', 'coach.tue', 'coach.wed', 'coach.thu', 'coach.fri', 'coach.sat'];
const WEEK_MS = 7 * 86_400_000;

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text != null) node.textContent = text;
  return node;
}

function button(label, className, onClick) {
  const node = el('button', className, label);
  node.type = 'button';
  node.addEventListener('click', onClick);
  return node;
}

function dateKey(date) {
  return date.toISOString().slice(0, 10);
}

// --- Дневная цель -------------------------------------------------------------------------------
export function renderDailyGoal() {
  const section = el('section', 'dash-section coach-goal');

  function refresh() {
    const done = todayCount();
    const target = goals.dailyQuestionTarget;
    section.replaceChildren();
    section.append(el('h2', null, t('coach.goalTitle')));
    const card = el('div', 'continue-card');
    card.append(el('p', null, t('coach.goalProgress', done, target)));
    const track = el('div', 'track');
    track.setAttribute('aria-hidden', 'true');
    const bar = el('span');
    bar.style.width = `${Math.min(100, target ? (100 * done / target) : 0)}%`;
    track.append(bar);
    card.append(track);
    if (done >= target && target > 0) card.append(el('p', 'muted', t('coach.goalReached')));

    const row = el('div', 'setup-row coach-goal-edit');
    const label = el('label', 'setup-label', t('coach.dailyTarget'));
    label.htmlFor = 'coach-target-input';
    const input = document.createElement('input');
    input.type = 'number';
    input.id = 'coach-target-input';
    input.min = '1';
    input.max = '100';
    input.value = String(target);
    input.className = 'exam-minutes-input';
    input.addEventListener('change', () => {
      const value = Math.min(100, Math.max(1, Number(input.value) || target));
      Object.assign(goals, { dailyQuestionTarget: value });
      saveGoals();
      refresh();
    });
    row.append(label, input);
    card.append(row);

    const daysRow = el('div', 'setup-row');
    daysRow.append(el('span', 'setup-label', t('coach.preferredDays')));
    const dayButtons = el('div', 'setup-options');
    for (let day = 0; day < 7; day += 1) {
      const active = goals.preferredDays.includes(day);
      const dayButton = button(t(DAY_NAMES_KEY[day]), null, () => {
        const next = active ? goals.preferredDays.filter(value => value !== day) : [...goals.preferredDays, day];
        Object.assign(goals, { preferredDays: next.sort() });
        saveGoals();
        refresh();
      });
      dayButton.setAttribute('aria-pressed', String(active));
      dayButtons.append(dayButton);
    }
    daysRow.append(dayButtons);
    card.append(daysRow);
    section.append(card);
  }

  refresh();
  return section;
}

// --- План на неделю -----------------------------------------------------------------------------
async function buildPlan() {
  const topics = await fetchTopics();
  const weak = Object.keys(history).filter(topic => stats(topic).total >= 1).sort((a, b) => errorRate(b) - errorRate(a));
  const untried = topics.filter(topic => !(topic in history));
  const queue = [...weak, ...untried];
  if (!queue.length) queue.push(...topics);
  const start = new Date();
  const days = [];
  for (let offset = 0; offset < 7; offset += 1) {
    const date = new Date(start);
    date.setDate(date.getDate() + offset);
    const dayOfWeek = date.getDay();
    const isRestDay = goals.preferredDays.length > 0 && !goals.preferredDays.includes(dayOfWeek);
    days.push({
      date: dateKey(date), dayOfWeek,
      topic: isRestDay ? null : queue[offset % queue.length] ?? null,
      count: goals.dailyQuestionTarget,
    });
  }
  return { weekStart: dateKey(start), days };
}

async function currentPlan() {
  const stored = loadPlan();
  if (stored && Date.now() - new Date(stored.weekStart).getTime() < WEEK_MS) return stored;
  const plan = await buildPlan();
  savePlan(plan);
  return plan;
}

export async function renderStudyPlan(setView) {
  const section = el('section', 'dash-section');
  section.append(el('h2', null, t('coach.planTitle')));
  const plan = await currentPlan();
  const today = dateKey(new Date());
  const list = el('ol', 'coach-plan-list');
  const doneDates = new Set();
  for (const day of plan.days) {
    const row = el('li', day.date === today ? 'coach-plan-day today' : 'coach-plan-day');
    const dayLabel = el('span', 'coach-plan-date', t(DAY_NAMES_KEY[day.dayOfWeek]));
    row.append(dayLabel);
    if (!day.topic) {
      row.append(el('span', 'muted', t('coach.restDay')));
    } else {
      const { total, right } = stats(day.topic);
      const objective = total ? t('coach.objectiveWeak', day.topic, Math.round(100 * right / total))
        : t('coach.objectiveNew', day.topic);
      row.append(el('span', null, objective));
      row.append(el('span', 'muted', t('coach.questionsCount', day.count)));
      row.append(button(t('coach.startDay'), 'secondary', () => {
        setView('practice');
        const trigger = document.querySelector('#setup-start');
        const errorLine = document.querySelector('#setup-error');
        startConfiguredRound({ count: day.count, topic: day.topic, difficulty: 'any' }, trigger,
          message => { if (errorLine) errorLine.textContent = message; });
      }));
    }
    list.append(row);
  }
  section.append(list);
  return section;
}

// --- Еженедельный отчёт ---------------------------------------------------------------------------
function ruleLabel(ruleId) {
  const match = /^pdd-ru-(.+)$/.exec(ruleId);
  return match ? t('ruleN', match[1]) : ruleId;
}

export function renderWeeklyReport() {
  const section = el('section', 'dash-section');
  section.append(el('h2', null, t('coach.reportTitle')));
  const thisWeek = entriesInWindow(7, 0);
  const lastWeek = entriesInWindow(14, 7);
  if (!thisWeek.length) {
    section.append(el('p', 'muted', t('coach.reportEmpty')));
    return section;
  }
  const card = el('div', 'continue-card');
  card.append(el('p', null, t('coach.reportCompleted', thisWeek.length)));
  const thisAccuracy = accuracyOf(thisWeek);
  const lastAccuracy = accuracyOf(lastWeek);
  if (thisAccuracy != null) {
    const pct = Math.round(100 * thisAccuracy);
    if (lastAccuracy != null) {
      const deltaPct = Math.round(100 * (thisAccuracy - lastAccuracy));
      card.append(el('p', null, t('coach.reportAccuracy', pct, deltaPct)));
    } else {
      card.append(el('p', null, t('coach.reportAccuracyNoBaseline', pct)));
    }
  }
  const thisBreakdown = topicBreakdownOf(thisWeek);
  const lastBreakdown = topicBreakdownOf(lastWeek);
  const improved = Object.keys(thisBreakdown).filter(topic => {
    if (!(topic in lastBreakdown)) return false;
    return thisBreakdown[topic].right / thisBreakdown[topic].total > lastBreakdown[topic].right / lastBreakdown[topic].total;
  });
  if (improved.length) card.append(el('p', null, t('coach.reportImproved', improved)));
  const persistent = Object.keys(thisBreakdown).filter(topic => {
    const thisAcc = thisBreakdown[topic].right / thisBreakdown[topic].total;
    const lastAcc = lastBreakdown[topic] ? lastBreakdown[topic].right / lastBreakdown[topic].total : null;
    return thisAcc < 0.6 && lastAcc != null && lastAcc < 0.6;
  });
  if (persistent.length) card.append(el('p', null, t('coach.reportPersistent', persistent)));
  const missed = missedRuleFrequency(thisWeek, 3);
  if (missed.length) card.append(el('p', null, t('coach.reportMissedRules', missed.map(([id]) => ruleLabel(id)))));
  const next = weakestTopic();
  if (next) card.append(el('p', 'muted', t('coach.reportNextWeek', next)));
  section.append(card);
  return section;
}
