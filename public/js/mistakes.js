// Ошибки и обучение: более полная картина, чем journal.mistakes (только 30 готовых задач) — здесь
// любой когда-либо неверно отвеченный вопрос, включая сгенерированные тренажёром, сгруппированный
// по теме/пункту/сложности, с числом попыток и статусом освоения. journal.mistakes и review_mistakes
// (чат, agent.py) не меняются — это отдельный, более узкий механизм, которым чат уже пользуется.
import { t } from '../i18n.js';
import { mistakeSummaries } from './state.js';
import { baseQuestions, showQuiz, startConfiguredRound, tierOf } from './trainer.js';

let root, setView;
let groupBy = 'topic';
let repeatedOnly = false;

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

function ruleLabels(ruleIds) {
  return ruleIds.map(id => {
    const match = /^pdd-ru-(.+)$/.exec(id);
    return match ? t('ruleN', match[1]) : id;
  });
}

function groupKey(item) {
  if (groupBy === 'rule') return item.ruleIds.length ? ruleLabels(item.ruleIds).join(', ') : t('mistakes.noRule');
  if (groupBy === 'difficulty') return t(`setup.${tierOf({ topic: item.topic, rule_ids: item.ruleIds })}`);
  return item.topic;
}

function masteryBadge(mastery) {
  const key = { new: 'mistakes.statusNew', struggling: 'mistakes.statusStruggling', reinforcing: 'mistakes.statusReinforcing' }[mastery];
  const className = mastery === 'struggling' ? 'badge' : 'badge badge-streak';
  return el('span', className, t(key));
}

function renderItem(item) {
  const card = el('div', item.failCount > 1 ? 'mistake-card repeated' : 'mistake-card');
  const head = el('div', 'mistake-head');
  head.append(el('span', 'muted', item.topic));
  if (item.failCount > 1) head.append(el('span', 'badge', t('mistakes.repeatedBadge', item.failCount)));
  head.append(masteryBadge(item.mastery));
  card.append(head);
  card.append(el('p', 'muted', t('mistakes.attemptsLine', item.totalAttempts, item.failCount, new Date(item.lastAttempt).toLocaleDateString())));
  if (item.ruleIds.length) card.append(el('p', 'muted', ruleLabels(item.ruleIds).join(', ')));

  const curated = baseQuestions.find(question => question.id === item.questionId);
  const actions = el('div', 'finish-actions');
  if (curated) {
    actions.append(button(t('mistakes.retryQuestion'), 'secondary', () => { setView('practice'); showQuiz(curated)?.focus(); }));
  } else {
    actions.append(button(t('mistakes.retryTopic'), 'secondary', event => {
      setView('practice');
      const trigger = document.querySelector('#setup-start');
      const errorLine = document.querySelector('#setup-error');
      startConfiguredRound({ count: 5, topic: item.topic, difficulty: 'any' }, trigger ?? event.currentTarget,
        message => { if (errorLine) errorLine.textContent = message; });
    }));
  }
  card.append(actions);
  return card;
}

export function renderMistakes() {
  root.replaceChildren();
  const wrap = el('div', 'mistakes-wrap');
  wrap.append(el('h2', null, t('mistakes.title')));
  wrap.append(el('p', 'muted', t('mistakes.masteryExplainer')));

  const controls = el('div', 'setup-row');
  controls.append(el('span', 'setup-label', t('mistakes.groupBy')));
  const groupOptions = el('div', 'setup-options');
  for (const [key, labelKey] of [['topic', 'mistakes.byTopic'], ['rule', 'mistakes.byRule'], ['difficulty', 'mistakes.byDifficulty']]) {
    const optionButton = button(t(labelKey), null, () => { groupBy = key; renderMistakes(); });
    optionButton.setAttribute('aria-pressed', String(key === groupBy));
    groupOptions.append(optionButton);
  }
  controls.append(groupOptions);
  wrap.append(controls);

  const toggleRow = el('div', 'setup-row');
  const toggleLabel = el('label', 'setup-label');
  const checkbox = document.createElement('input');
  checkbox.type = 'checkbox';
  checkbox.checked = repeatedOnly;
  checkbox.addEventListener('change', () => { repeatedOnly = checkbox.checked; renderMistakes(); });
  toggleLabel.append(checkbox, document.createTextNode(` ${t('mistakes.repeatedOnly')}`));
  toggleRow.append(toggleLabel);
  wrap.append(toggleRow);

  let items = mistakeSummaries();
  if (repeatedOnly) items = items.filter(item => item.failCount > 1);

  if (!items.length) {
    wrap.append(el('p', 'muted', t(repeatedOnly ? 'mistakes.emptyRepeated' : 'mistakes.empty')));
    root.append(wrap);
    return;
  }

  const groups = new Map();
  for (const item of items) {
    const key = groupKey(item);
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(item);
  }
  for (const [key, groupItems] of [...groups.entries()].sort((a, b) => b[1].length - a[1].length)) {
    const section = el('section', 'dash-section');
    section.append(el('h3', null, `${key} (${groupItems.length})`));
    const list = el('div', 'mistake-list');
    for (const item of groupItems) list.append(renderItem(item));
    section.append(list);
    wrap.append(section);
  }
  root.append(wrap);
}

export function initMistakes(injectedSetView) {
  setView = injectedSetView;
  root = document.querySelector('#mistakes-view');
}
