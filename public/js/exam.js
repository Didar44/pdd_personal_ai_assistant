// Экзамен-симулятор: настраиваемая практика, НЕ официальный экзамен и не его копия — в репозитории
// нигде нет проверенных официальных параметров (число вопросов, время, проходной балл) реального
// теоретического экзамена ПДД РК, поэтому все параметры здесь задаёт сам ученик, и это явно написано
// в интерфейсе. В отличие от тренажёра, ответ не проверяется сразу: можно перейти к другому вопросу,
// вернуться и изменить ответ — проверка происходит только при явном завершении экзамена.
import { t } from '../i18n.js';
import { request } from './api.js';
import { readJSON, writeJSON } from './storage.js';
import { renderSources } from './sources.js';
import { buildConfiguredQuestions } from './trainer.js';

const SESSION_KEY = 'pdd-exam-session-v1';
const HISTORY_KEY = 'pdd-exam-history-v1';
const HISTORY_LIMIT = 20;
const COUNT_OPTIONS = [10, 20, 30, 40];
const THRESHOLD_OPTIONS = [60, 70, 80, 90];

let root, setView;
let askAssistant = () => {};
let session = loadSession();
let timerHandle = null;
let setupChoice = { count: 20, timerEnabled: false, timerMinutes: 20, passThreshold: 70 };

function loadSession() {
  const stored = readJSON(SESSION_KEY, null);
  if (!stored || !Array.isArray(stored.questions) || !stored.questions.length) return null;
  return stored;
}

function saveSession() {
  if (session) writeJSON(SESSION_KEY, session);
}

function clearSession() {
  session = null;
  writeJSON(SESSION_KEY, null);
}

function loadHistory() {
  const history = readJSON(HISTORY_KEY, []);
  return Array.isArray(history) ? history : [];
}

function saveHistoryEntry(entry) {
  const history = [entry, ...loadHistory()].slice(0, HISTORY_LIMIT);
  writeJSON(HISTORY_KEY, history);
  return history;
}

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

function stopTimer() {
  if (timerHandle) clearInterval(timerHandle);
  timerHandle = null;
}

// --- Настройка --------------------------------------------------------------------------------
function renderSetup() {
  stopTimer();
  root.replaceChildren();
  const wrap = el('div', 'exam-setup');
  wrap.append(el('h2', null, t('exam.title')));
  wrap.append(el('p', 'muted exam-disclaimer', t('exam.disclaimer')));

  const countRow = el('div', 'setup-row');
  countRow.append(el('span', 'setup-label', t('exam.count')));
  const countOptions = el('div', 'setup-options');
  for (const count of COUNT_OPTIONS) {
    const pressed = count === setupChoice.count;
    const optionButton = button(String(count), null, () => {
      setupChoice = { ...setupChoice, count };
      renderSetup();
    });
    optionButton.setAttribute('aria-pressed', String(pressed));
    countOptions.append(optionButton);
  }
  countRow.append(countOptions);

  const timerRow = el('div', 'setup-row');
  const timerLabel = el('label', 'setup-label');
  const timerCheckbox = document.createElement('input');
  timerCheckbox.type = 'checkbox';
  timerCheckbox.checked = setupChoice.timerEnabled;
  timerCheckbox.addEventListener('change', () => { setupChoice = { ...setupChoice, timerEnabled: timerCheckbox.checked }; renderSetup(); });
  timerLabel.append(timerCheckbox, document.createTextNode(` ${t('exam.timer')}`));
  timerRow.append(timerLabel);
  if (setupChoice.timerEnabled) {
    const minutesInput = document.createElement('input');
    minutesInput.type = 'number';
    minutesInput.min = '1';
    minutesInput.max = '180';
    minutesInput.className = 'exam-minutes-input';
    minutesInput.value = String(setupChoice.timerMinutes);
    minutesInput.addEventListener('change', () => {
      const minutes = Math.min(180, Math.max(1, Number(minutesInput.value) || setupChoice.timerMinutes));
      setupChoice = { ...setupChoice, timerMinutes: minutes };
    });
    timerRow.append(minutesInput, el('span', 'muted', t('exam.minutes')));
  }

  const thresholdRow = el('div', 'setup-row');
  thresholdRow.append(el('span', 'setup-label', t('exam.passThreshold')));
  const thresholdOptions = el('div', 'setup-options');
  for (const threshold of THRESHOLD_OPTIONS) {
    const pressed = threshold === setupChoice.passThreshold;
    const optionButton = button(`${threshold}%`, null, () => { setupChoice = { ...setupChoice, passThreshold: threshold }; renderSetup(); });
    optionButton.setAttribute('aria-pressed', String(pressed));
    thresholdOptions.append(optionButton);
  }
  thresholdRow.append(thresholdOptions);

  const startButton = button(t('exam.start'), 'primary', () => startExam(startButton));
  const errorLine = el('p', 'muted', '');
  errorLine.setAttribute('role', 'status');

  wrap.append(countRow, timerRow, thresholdRow, startButton, errorLine);
  root.append(wrap);

  const history = loadHistory();
  if (history.length) {
    const historySection = el('section', 'exam-history');
    historySection.append(el('h3', null, t('exam.historyTitle')));
    const list = el('ol', 'exam-history-list');
    for (const entry of history) {
      const item = el('li', entry.passed ? 'exam-history-item pass' : 'exam-history-item fail');
      const dateLabel = new Date(entry.date).toLocaleDateString();
      item.append(button(
        t('exam.historyEntry', dateLabel, entry.score.right, entry.score.total, entry.passed ? t('exam.passed') : t('exam.failed')),
        'link-button', () => renderResults(entry),
      ));
      list.append(item);
    }
    historySection.append(list);
    root.append(historySection);
  }

  // сохраняем ссылку на поле ошибки для startExam()
  wrap.dataset.role = 'setup';
  wrap._errorLine = errorLine;
}

async function startExam(trigger) {
  const wrap = trigger.closest('.exam-setup');
  const errorLine = wrap?._errorLine;
  trigger.disabled = true;
  trigger.textContent = t('setup.starting');
  try {
    const questions = await buildConfiguredQuestions({ count: setupChoice.count, topic: '', difficulty: 'any' });
    if (!questions.length) throw new Error(t('exam.noQuestions'));
    session = {
      questions, answers: {}, currentIndex: 0,
      config: { ...setupChoice },
      startedAt: Date.now(),
      deadline: setupChoice.timerEnabled ? Date.now() + setupChoice.timerMinutes * 60_000 : null,
    };
    saveSession();
    renderTaking();
  } catch (error) {
    trigger.disabled = false;
    trigger.textContent = t('exam.start');
    if (errorLine) errorLine.textContent = error.message || t('requestFailed');
  }
}

// --- Прохождение -------------------------------------------------------------------------------
function formatRemaining(ms) {
  const totalSeconds = Math.max(0, Math.round(ms / 1000));
  const minutes = Math.floor(totalSeconds / 60);
  const seconds = totalSeconds % 60;
  return `${minutes}:${String(seconds).padStart(2, '0')}`;
}

function renderTaking() {
  stopTimer();
  root.replaceChildren();
  const current = session.questions[session.currentIndex];

  const head = el('div', 'exam-head');
  head.append(el('span', 'round-label', t('exam.progressLabel', session.currentIndex + 1, session.questions.length)));
  const timerLabel = el('span', 'exam-timer');
  head.append(timerLabel);
  root.append(head);

  const nav = el('div', 'exam-nav');
  session.questions.forEach((question, index) => {
    const navButton = button(String(index + 1), 'exam-nav-item', () => { session.currentIndex = index; saveSession(); renderTaking(); });
    if (index === session.currentIndex) navButton.classList.add('current');
    if (question.id in session.answers) navButton.classList.add('answered');
    nav.append(navButton);
  });
  root.append(nav);

  const card = el('div', 'exam-question');
  card.append(el('p', 'muted', current.topic));
  card.append(el('h3', null, current.question));
  const options = current.options.map((option, index) => {
    const optionButton = button(option, 'option', () => {
      session.answers[current.id] = index;
      saveSession();
      renderTaking();
    });
    if (session.answers[current.id] === index) optionButton.classList.add('selected');
    return optionButton;
  });
  card.append(...options);
  root.append(card);

  const controls = el('div', 'exam-controls');
  controls.append(button(t('exam.previous'), 'secondary', () => {
    session.currentIndex = Math.max(0, session.currentIndex - 1); saveSession(); renderTaking();
  }));
  if (session.currentIndex < session.questions.length - 1) {
    controls.append(button(t('exam.next'), 'secondary', () => {
      session.currentIndex += 1; saveSession(); renderTaking();
    }));
  }
  const answeredCount = Object.keys(session.answers).length;
  controls.append(button(t('exam.submit', answeredCount, session.questions.length), 'primary', () => submitExam()));
  root.append(controls);

  if (session.deadline) {
    const tick = () => {
      const remaining = session.deadline - Date.now();
      timerLabel.textContent = t('exam.timeLeft', formatRemaining(remaining));
      timerLabel.classList.toggle('exam-timer-low', remaining < 60_000);
      if (remaining <= 0) { stopTimer(); submitExam(); }
    };
    tick();
    timerHandle = setInterval(tick, 1000);
  }
}

// --- Завершение и результаты --------------------------------------------------------------------
async function submitExam() {
  stopTimer();
  root.replaceChildren(el('p', 'muted', t('exam.grading')));
  const graded = await Promise.all(session.questions.map(async question => {
    const choice = question.id in session.answers ? session.answers[question.id] : 0;
    try {
      const result = await request('/api/grade', { id: question.id, choice });
      const answered = question.id in session.answers;
      return { question, choice: answered ? choice : null, correct: answered && result.correct,
               correctIndex: result.correctIndex, explanation: result.explanation, sources: result.sources };
    } catch {
      return { question, choice: null, correct: false, correctIndex: null, explanation: '', sources: [] };
    }
  }));
  const topicBreakdown = {};
  for (const item of graded) {
    const bucket = topicBreakdown[item.question.topic] ?? { right: 0, total: 0 };
    bucket.total += 1;
    if (item.correct) bucket.right += 1;
    topicBreakdown[item.question.topic] = bucket;
  }
  const right = graded.filter(item => item.correct).length;
  const total = graded.length;
  const entry = {
    id: `exam-${Date.now()}`, date: Date.now(), score: { right, total },
    passThreshold: session.config.passThreshold, passed: total > 0 && (100 * right / total) >= session.config.passThreshold,
    durationSeconds: Math.round((Date.now() - session.startedAt) / 1000), topicBreakdown, graded,
  };
  saveHistoryEntry(entry);
  clearSession();
  renderResults(entry);
}

function renderResults(entry) {
  stopTimer();
  root.replaceChildren();
  const wrap = el('div', 'exam-results');
  const pct = entry.score.total ? Math.round(100 * entry.score.right / entry.score.total) : 0;
  const badge = el('p', entry.passed ? 'badge badge-streak' : 'badge', entry.passed ? t('exam.passed') : t('exam.failed'));
  wrap.append(el('h2', null, t('exam.resultsTitle')));
  wrap.append(badge);
  wrap.append(el('p', null, t('exam.scoreLine', entry.score.right, entry.score.total, pct, entry.passThreshold)));
  wrap.append(el('p', 'muted', t('setup.timeSpent', entry.durationSeconds)));

  const topicList = el('ul', 'topic-stats');
  for (const [topic, { right, total }] of Object.entries(entry.topicBreakdown).sort((a, b) => a[1].right / a[1].total - b[1].right / b[1].total)) {
    const row = el('li');
    const bar = document.createElement('meter');
    bar.min = 0; bar.max = total; bar.value = right; bar.low = total * 0.6; bar.optimum = total;
    const label = el('span', null, `${topic} · ${right}/${total}`);
    row.append(label, bar);
    topicList.append(row);
  }
  wrap.append(topicList);

  const weakTopics = Object.entries(entry.topicBreakdown)
    .filter(([, value]) => value.right / value.total < 0.8)
    .sort((a, b) => a[1].right / a[1].total - b[1].right / b[1].total)
    .slice(0, 3).map(([topic]) => topic);
  if (weakTopics.length) {
    wrap.append(el('p', 'muted', t('exam.studyTopics', weakTopics)));
    wrap.append(button(t('exam.practiceWeak'), 'secondary', () => setView('practice')));
  }

  const wrongOnly = entry.graded.filter(item => !item.correct);
  if (wrongOnly.length) {
    wrap.append(el('h3', null, t('exam.reviewTitle', wrongOnly.length)));
    const list = el('ol', 'review-list');
    for (const item of wrongOnly) {
      const li = el('li', 'review-item wrong');
      li.append(el('p', 'review-topic', item.question.topic));
      li.append(el('h4', null, item.question.question));
      const optionsList = el('ul', 'review-options');
      item.question.options.forEach((option, index) => {
        const row = el('li', null, option);
        if (index === item.correctIndex) row.classList.add('correct');
        else if (index === item.choice) row.classList.add('incorrect');
        optionsList.append(row);
      });
      li.append(optionsList);
      li.append(el('p', 'review-explanation', item.choice == null ? `${t('answerUnknown')} ${item.explanation}` : item.explanation));
      const sources = el('div');
      renderSources(sources, item.sources ?? []);
      li.append(sources);
      if (item.choice != null) {
        li.append(button(t('action.whyWrong'), 'link-button', () => askAssistant(
          t('action.whyWrongPrompt', item.question.question, item.question.options[item.choice], item.question.options[item.correctIndex]),
        )));
      }
      list.append(li);
    }
    wrap.append(list);
  }

  const actions = el('div', 'finish-actions');
  actions.append(button(t('exam.newExam'), 'primary', () => renderSetup()));
  wrap.append(actions);
  root.append(wrap);
}

// --- Вход -------------------------------------------------------------------------------------
export function renderCurrent() {
  if (session) renderTaking();
  else renderSetup();
}

export function initExam(injectedSetView, injectedAskAssistant) {
  setView = injectedSetView;
  if (injectedAskAssistant) askAssistant = injectedAskAssistant;
  root = document.querySelector('#exam-view');
}
