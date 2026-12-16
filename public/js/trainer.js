import { t, lang } from '../i18n.js';
import { request, fetchTopics } from './api.js';
import { history, journal, saveProgress, stats, errorRate, logActivity, weakestTopic } from './state.js';
import { readJSON, writeJSON } from './storage.js';

const ROUND_KEY = 'pdd-round-v1';
const USED_RULES_KEY = 'pdd-used-rules-v1';

let progress, quiz, feedback, quizSources, next, topicStats, resetProgressButton, progressBar, roundLabel,
  statAccuracy, statSolved, statMistakes;
let setupToggle, setupPanel, setupCount, setupTopic, setupDifficulty, setupStart, setupError;
let selectedCount = 10, selectedDifficulty = 'any';

export let baseQuestions = [];
let round = loadRound();
let current;
export let grading = false;
let screen = 'quiz';
let reviewFilter = 'all';

function loadRound() {
  const stored = readJSON(ROUND_KEY, {});
  const results = stored.results && typeof stored.results === 'object' ? stored.results : {};
  const startedAt = typeof stored.startedAt === 'number' ? stored.startedAt : Date.now();
  if (stored.kind === 'generated' && Array.isArray(stored.questions) && stored.questions.length) {
    return { kind: 'generated', number: stored.number || 1, questions: stored.questions, results, startedAt };
  }
  return { kind: 'base', number: stored.number || 0, results, startedAt };
}

function saveRound() {
  writeJSON(ROUND_KEY, round);
}

function roundQuestions() {
  return round.kind === 'base' ? baseQuestions : round.questions;
}

function isAnswered(question) {
  return Boolean(round.results[question.id]) || (round.kind === 'base' && journal.answered.includes(question.id));
}

function isWrong(question) {
  const result = round.results[question.id];
  return result ? !result.correct : journal.mistakes.includes(question.id);
}

// Сначала задачи со слабых тем и с прошлыми ошибками, затем остальные ещё не решённые в этом наборе.
// Используется и внутри тренажёра (showQuiz), и дашбордом («Рекомендуем продолжить» — та же логика,
// без дублирования).
function pickNextQuestion() {
  const mistaken = question => journal.mistakes.includes(question.id);
  return roundQuestions().filter(question => !isAnswered(question)).sort((a, b) =>
    mistaken(b) - mistaken(a) || errorRate(b.topic) - errorRate(a.topic) || stats(a.topic).total - stats(b.topic).total
  )[0];
}

export function nextRecommendedQuestion() {
  return pickNextQuestion();
}

export function roundStatus() {
  const questions = roundQuestions();
  return { kind: round.kind, number: round.number, total: questions.length,
          solved: questions.filter(isAnswered).length };
}

// Сложность не размечена в источнике — это оценка по двум реальным сигналам: сколько пунктов ПДД
// связаны с вопросом (несколько — сложнее) и текущая точность ученика по теме вопроса.
export function tierOf(question) {
  if ((question.rule_ids?.length ?? 1) > 1) return 'advanced';
  const { total, right } = stats(question.topic);
  if (!total) return 'beginner';
  const accuracy = right / total;
  if (accuracy < 0.5) return 'advanced';
  if (accuracy < 0.8) return 'intermediate';
  return 'beginner';
}

function shuffled(list) {
  const copy = [...list];
  for (let index = copy.length - 1; index > 0; index -= 1) {
    const swap = Math.floor(Math.random() * (index + 1));
    [copy[index], copy[swap]] = [copy[swap], copy[index]];
  }
  return copy;
}

// Строит набор под выбранные тему/сложность: сперва из готовых задач (curated), затем добирает
// недостающее у генератора. Используется и Быстрой тренировкой, и Тренировкой по темам — это один
// и тот же механизм, различается только то, что было выбрано в панели настройки.
async function buildConfiguredQuestions({ count, topic, difficulty }) {
  let candidates = baseQuestions.filter(question => !topic || question.topic === topic);
  if (difficulty && difficulty !== 'any') candidates = candidates.filter(question => tierOf(question) === difficulty);
  candidates = shuffled(candidates.filter(question => !journal.answered.includes(question.id)))
    .concat(shuffled(candidates.filter(question => journal.answered.includes(question.id))))
    .slice(0, count);
  if (candidates.length < count) {
    const used = readJSON(USED_RULES_KEY, []);
    const usedList = Array.isArray(used) ? used : [];
    const extra = await request('/api/practice/new', {
      exclude: usedList.slice(-400), lang, count: [5, 10, 20].find(value => value >= count - candidates.length) ?? 20,
      ...(topic ? { topic } : {}),
    });
    writeJSON(USED_RULES_KEY, [...usedList, ...extra.flatMap(question => question.rule_ids)].slice(-400));
    candidates = candidates.concat(extra).slice(0, Math.max(count, candidates.length));
  }
  return candidates;
}

export async function startConfiguredRound({ count, topic, difficulty }, trigger, onError) {
  if (grading) return;
  grading = true;
  trigger.disabled = true;
  trigger.textContent = t('setup.starting');
  if (onError) onError('');
  try {
    const questions = await buildConfiguredQuestions({ count, topic, difficulty });
    round = { kind: 'generated', number: (round.number || 0) + 1, questions, results: {}, startedAt: Date.now() };
    saveRound();
    showProgress();
    showQuiz()?.focus();
  } catch (error) {
    const message = error.name === 'TimeoutError' || error instanceof TypeError ? t('noResponse') : error.message;
    if (onError) onError(message); else feedback.textContent = message;
  } finally {
    grading = false;
    trigger.disabled = false;
    trigger.textContent = t('setup.start');
  }
}

export function showProgress() {
  const totals = Object.values(history).reduce((result, entry) => ({
    right: result.right + entry.right, total: result.total + entry.total,
  }), { right: 0, total: 0 });
  const questions = roundQuestions();
  const solved = questions.filter(isAnswered).length;
  roundLabel.textContent = round.kind === 'base' ? t('roundBase', questions.length) : t('roundNew', round.number, questions.length);
  progressBar.style.width = questions.length ? `${100 * solved / questions.length}%` : '0';
  progress.textContent = totals.total
    ? t('progressText', solved, questions.length, totals.right, totals.total, journal.mistakes.length)
    : t('progressEmpty', questions.length);
  resetProgressButton.hidden = !totals.total;
  statAccuracy.textContent = totals.total ? `${Math.round(100 * totals.right / totals.total)}%` : '—';
  statAccuracy.title = totals.total ? t('accuracyTitle', totals.right, totals.total) : t('notSolvedYet');
  statSolved.textContent = `${solved}/${questions.length}`;
  statMistakes.textContent = journal.mistakes.length;
  topicStats.replaceChildren();
  for (const topic of Object.keys(history).filter(name => stats(name).total).sort((a, b) => errorRate(b) - errorRate(a))) {
    const { right, total } = stats(topic);
    const row = document.createElement('li');
    const bar = document.createElement('meter');
    bar.min = 0; bar.max = total; bar.value = right; bar.low = total * 0.6; bar.optimum = total;
    bar.setAttribute('aria-label', t('topicAria', topic, right, total));
    const label = document.createElement('span');
    label.textContent = `${topic} · ${right}/${total}`;
    row.append(label, bar);
    topicStats.append(row);
  }
}

function clearQuizExtras() {
  feedback.textContent = '';
  quizSources.replaceChildren();
  next.hidden = true;
}

function showSources(container, rules) {
  container.replaceChildren();
  for (const rule of rules) {
    const item = document.createElement('details');
    const title = document.createElement('summary');
    const label = rule.label ? rule.label[0].toUpperCase() + rule.label.slice(1) : t('ruleN', rule.rule_number);
    const name = rule.name && rule.name !== 'Общие положения' ? ` «${rule.name}»` : '';
    title.textContent = rule.title || `${label}${name} · ${rule.chapter}`;
    const text = document.createElement('p');
    text.textContent = rule.passage || rule.text;
    const link = document.createElement('a');
    link.href = rule.source_url;
    link.target = '_blank';
    link.rel = 'noopener noreferrer';
    link.textContent = rule.title ? t('openEgov') : t('openAdilet');
    item.append(title, text, link);
    container.append(item);
  }
}

export function showQuiz(selected) {
  current = selected ?? pickNextQuestion();
  if (!current) return showFinish();
  screen = 'quiz';
  clearQuizExtras();
  const topic = document.createElement('p');
  topic.className = 'muted';
  topic.textContent = current.topic;
  const title = document.createElement('h3');
  title.textContent = current.question;
  title.tabIndex = -1;
  const buttons = current.options.map((option, index) => {
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'option';
    button.textContent = option;
    button.addEventListener('click', () => submitChoice(index, buttons));
    return button;
  });
  quiz.replaceChildren(topic, title, ...buttons);
  return title;
}

function button(label, className, onClick) {
  const element = document.createElement('button');
  element.type = 'button';
  element.className = className;
  element.textContent = label;
  element.addEventListener('click', onClick);
  return element;
}

function newTrainerButton(className = 'secondary') {
  const element = button(t('newTrainer'), className, () => startNewRound(element));
  return element;
}

// Итог набора: две кнопки — разобрать ответы или начать новый тренажёр с другими вопросами.
function showFinish() {
  screen = 'finish';
  clearQuizExtras();
  const questions = roundQuestions();
  const wrong = questions.filter(isWrong).length;
  const card = document.createElement('div');
  card.className = 'finish';
  const icon = document.createElement('div');
  icon.className = 'finish-icon';
  icon.setAttribute('aria-hidden', 'true');
  icon.innerHTML = '<svg viewBox="0 0 32 32"><rect x="9" y="2" width="14" height="28" rx="5"/><circle cx="16" cy="9" r="3" fill="#5b2a2a"/><circle cx="16" cy="16" r="3" fill="#5b4a1c"/><circle cx="16" cy="23" r="3.4" fill="#2fbf71"/></svg>';
  const title = document.createElement('h3');
  title.textContent = t('finishTitle');
  title.tabIndex = -1;
  const text = document.createElement('p');
  text.className = 'muted';
  text.textContent = t('finishText', questions.length - wrong, questions.length);
  const meta = document.createElement('p');
  meta.className = 'muted finish-meta';
  const seconds = Math.max(0, Math.round((Date.now() - (round.startedAt ?? Date.now())) / 1000));
  const topicsCovered = [...new Set(questions.map(question => question.topic))];
  meta.textContent = `${t('setup.timeSpent', seconds)} · ${t('setup.topicsCovered', topicsCovered)}`;
  const actions = document.createElement('div');
  actions.className = 'finish-actions';
  actions.append(button(t('reviewAnswers'), 'primary', () => showReview(wrong ? 'wrong' : 'all')), newTrainerButton());
  card.append(icon, title, text, meta);
  const weakest = weakestTopic();
  if (weakest) {
    const recommendation = document.createElement('p');
    recommendation.className = 'muted';
    recommendation.textContent = t('setup.recommendedNext', weakest);
    card.append(recommendation);
  }
  card.append(actions);
  quiz.replaceChildren(card);
  return title;
}

// Разбор: каждый вопрос набора с ответом ученика, правильным вариантом, пояснением и пунктом ПДД.
async function showReview(filter = reviewFilter) {
  screen = 'review';
  reviewFilter = filter;
  clearQuizExtras();
  const questions = roundQuestions();
  // Для задач, решённых до появления разбора, ответ не сохранился: правильный вариант и пояснение берутся с сервера.
  const missing = questions.filter(question => !round.results[question.id]?.explanation);
  if (missing.length) {
    feedback.textContent = t('loadingReview');
    try {
      await Promise.all(missing.map(async question => {
        const result = await request('/api/grade', { id: question.id, choice: 0 });
        const known = round.results[question.id];
        round.results[question.id] = {
          choice: known?.choice ?? null, correct: known ? known.correct : !journal.mistakes.includes(question.id),
          correctIndex: result.correctIndex, explanation: result.explanation, sources: result.sources,
        };
      }));
      saveRound();
      feedback.textContent = '';
    } catch (error) { feedback.textContent = error.message; return; }
  }
  if (screen !== 'review') return;
  const wrong = questions.filter(isWrong);
  const head = document.createElement('div');
  head.className = 'review-head';
  const title = document.createElement('h3');
  title.textContent = t('reviewTitle');
  title.tabIndex = -1;
  const tabsBox = document.createElement('div');
  tabsBox.className = 'tabs';
  tabsBox.setAttribute('role', 'tablist');
  for (const [key, label] of [['all', t('filterAll', questions.length)], ['wrong', t('filterWrong', wrong.length)]]) {
    const tab = button(label, 'tab', () => showReview(key));
    tab.setAttribute('role', 'tab');
    tab.setAttribute('aria-selected', String(filter === key));
    tabsBox.append(tab);
  }
  head.append(title, tabsBox);
  const list = document.createElement('ol');
  list.className = 'review-list';
  const shown = filter === 'wrong' ? wrong : questions;
  for (const question of shown) {
    const result = round.results[question.id];
    const item = document.createElement('li');
    item.className = `review-item ${result.correct ? 'right' : 'wrong'}`;
    const topic = document.createElement('p');
    topic.className = 'review-topic';
    topic.textContent = `${questions.indexOf(question) + 1} · ${question.topic}`;
    const text = document.createElement('h4');
    text.textContent = question.question;
    const options = document.createElement('ul');
    options.className = 'review-options';
    question.options.forEach((option, index) => {
      const row = document.createElement('li');
      row.textContent = option;
      if (index === result.correctIndex) {
        row.className = 'correct';
        row.append(Object.assign(document.createElement('small'), { textContent: t('correctAnswer') }));
      } else if (index === result.choice) {
        row.className = 'incorrect';
        row.append(Object.assign(document.createElement('small'), { textContent: t('yourAnswer') }));
      }
      options.append(row);
    });
    const explanation = document.createElement('p');
    explanation.className = 'review-explanation';
    explanation.textContent = result.choice == null && !result.correct ? `${t('answerUnknown')} ${result.explanation}` : result.explanation;
    const sources = document.createElement('div');
    showSources(sources, result.sources ?? []);
    item.append(topic, text, options, explanation, sources);
    list.append(item);
  }
  if (!shown.length) {
    const empty = document.createElement('p');
    empty.className = 'muted';
    empty.textContent = t('noMistakes');
    list.append(empty);
  }
  const actions = document.createElement('div');
  actions.className = 'finish-actions';
  actions.append(newTrainerButton('primary'), button(t('backToResults'), 'secondary', () => showFinish()?.focus()));
  quiz.replaceChildren(head, list, actions);
  return title;
}

export async function startNewRound(trigger) {
  if (grading) return;
  grading = true;
  for (const element of quiz.querySelectorAll('button')) element.disabled = true;
  trigger.textContent = t('generating');
  trigger.classList.add('loading');
  feedback.textContent = '';
  const used = readJSON(USED_RULES_KEY, []);
  const usedList = Array.isArray(used) ? used : [];
  try {
    const questions = await request('/api/practice/new', { exclude: usedList.slice(-400), lang });
    writeJSON(USED_RULES_KEY, [...usedList, ...questions.flatMap(question => question.rule_ids)].slice(-400));
    round = { kind: 'generated', number: (round.number || 0) + 1, questions, results: {}, startedAt: Date.now() };
    saveRound();
    grading = false;
    showProgress();
    showQuiz()?.focus();
  } catch (error) {
    grading = false;
    for (const element of quiz.querySelectorAll('button')) element.disabled = false;
    trigger.textContent = t('newTrainer');
    trigger.classList.remove('loading');
    feedback.textContent = error.name === 'TimeoutError' || error instanceof TypeError ? t('noResponse') : error.message;
  }
}

async function submitChoice(choice, buttons) {
  grading = true;
  buttons.forEach(button => { button.disabled = true; });
  try {
    const result = await request('/api/grade', { id: current.id, choice });
    const previous = stats(current.topic);
    history[current.topic] = { right: previous.right + Number(result.correct), total: previous.total + 1 };
    // Журнал ошибок нужен чату («Разбери мои ошибки»), а чат знает только готовые задачи.
    if (baseQuestions.some(question => question.id === current.id)) {
      journal.mistakes = journal.mistakes.filter(id => id !== current.id);
      if (!result.correct) journal.mistakes = [...journal.mistakes, current.id].slice(-20);
      journal.answered = [...journal.answered.filter(id => id !== current.id), current.id].slice(-50);
    }
    round.results[current.id] = { choice, correct: result.correct, correctIndex: result.correctIndex,
                                  explanation: result.explanation, sources: result.sources };
    logActivity({ topic: current.topic, questionId: current.id, correct: result.correct });
    saveProgress();
    saveRound();
    showProgress();
    feedback.textContent = `${result.correct ? t('correct') : t('wrong')} ${result.explanation}`;
    buttons[result.correctIndex].classList.add('correct');
    if (!result.correct) buttons[choice].classList.add('incorrect');
    showSources(quizSources, result.sources);
    const finished = roundQuestions().every(isAnswered);
    next.textContent = finished ? t('showResults') : t('nextTask');
    next.hidden = false;
    next.focus();
  } catch (error) {
    feedback.textContent = error.message;
    buttons.forEach(button => { button.disabled = false; });
  } finally { grading = false; }
}

export function rerenderTrainer() {
  showProgress();
  if (screen === 'finish') showFinish();
  else if (screen === 'review') showReview();
}

function selectSingle(group, button) {
  for (const sibling of group.children) sibling.setAttribute('aria-pressed', String(sibling === button));
}

async function populateTopicSelect() {
  setupTopic.replaceChildren(new Option(t('setup.topicAny'), ''));
  try {
    const topics = await fetchTopics();
    for (const topic of topics) {
      const { total, right } = stats(topic);
      const label = total ? t('setup.topicAccuracy', topic, Math.round(100 * right / total)) : t('setup.topicNew', topic);
      setupTopic.append(new Option(label, topic));
    }
  } catch { /* тема по умолчанию «Любая» остаётся единственным вариантом */ }
}

function initSetupPanel() {
  setupToggle = document.querySelector('#setup-toggle');
  setupPanel = document.querySelector('#setup-panel');
  setupCount = document.querySelector('#setup-count');
  setupTopic = document.querySelector('#setup-topic');
  setupDifficulty = document.querySelector('#setup-difficulty');
  setupStart = document.querySelector('#setup-start');
  setupError = document.querySelector('#setup-error');

  setupToggle.addEventListener('click', () => {
    const open = setupPanel.hidden;
    setupPanel.hidden = !open;
    setupToggle.setAttribute('aria-expanded', String(open));
    if (open) populateTopicSelect();
  });
  for (const button of setupCount.children) {
    button.addEventListener('click', () => { selectSingle(setupCount, button); selectedCount = Number(button.dataset.count); });
  }
  for (const button of setupDifficulty.children) {
    button.addEventListener('click', () => { selectSingle(setupDifficulty, button); selectedDifficulty = button.dataset.difficulty; });
  }
  setupStart.addEventListener('click', () => startConfiguredRound(
    { count: selectedCount, topic: setupTopic.value, difficulty: selectedDifficulty },
    setupStart,
    message => { setupError.textContent = message; },
  ));
}

export async function initTrainer() {
  progress = document.querySelector('#progress');
  quiz = document.querySelector('#quiz');
  feedback = document.querySelector('#feedback');
  quizSources = document.querySelector('#quiz-sources');
  next = document.querySelector('#next');
  topicStats = document.querySelector('#topic-stats');
  resetProgressButton = document.querySelector('#reset-progress');
  progressBar = document.querySelector('#progress-bar');
  roundLabel = document.querySelector('#round-label');
  statAccuracy = document.querySelector('#stat-accuracy');
  statSolved = document.querySelector('#stat-solved');
  statMistakes = document.querySelector('#stat-mistakes');

  next.addEventListener('click', () => showQuiz()?.focus());
  resetProgressButton.addEventListener('click', () => {
    if (!confirm(t('resetConfirm'))) return;
    for (const key of Object.keys(history)) delete history[key];
    journal.mistakes = [];
    journal.answered = [];
    round.results = {};
    saveProgress();
    saveRound();
    showProgress();
    showQuiz();
  });
  initSetupPanel();

  try {
    baseQuestions = await request('/api/practice');
    showProgress();
    showQuiz();
  } catch (error) { feedback.textContent = error.message; }
}
