import { t, translatePage, setLanguage, lang } from '/i18n.js';

const askForm = document.querySelector('#ask-form');
const sendButton = askForm.querySelector('.send');
const input = askForm.elements.question;
const chatLog = document.querySelector('#chat-log');
const chatStatus = document.querySelector('#chat-status');
const chatTitle = document.querySelector('#chat-title');
const intro = document.querySelector('#intro');
const newChat = document.querySelector('#new-chat');
const chatList = document.querySelector('#chat-list');
const chatsEmpty = document.querySelector('#chats-empty');
const chatsGroup = document.querySelector('#chats-group');
const suggestions = document.querySelector('#suggestions');
const tabs = document.querySelectorAll('.tab');
const themeToggle = document.querySelector('#theme-toggle');
const brand = document.querySelector('#brand');
const chatView = document.querySelector('#chat-view');
const practice = document.querySelector('#practice');
const profileButton = document.querySelector('#profile-button');
const profileMenu = document.querySelector('#profile-menu');
const statAccuracy = document.querySelector('#stat-accuracy');
const statSolved = document.querySelector('#stat-solved');
const statMistakes = document.querySelector('#stat-mistakes');
const progress = document.querySelector('#progress');
const quiz = document.querySelector('#quiz');
const feedback = document.querySelector('#feedback');
const quizSources = document.querySelector('#quiz-sources');
const next = document.querySelector('#next');
const topicStats = document.querySelector('#topic-stats');
const resetProgress = document.querySelector('#reset-progress');
const progressBar = document.querySelector('#progress-bar');
const roundLabel = document.querySelector('#round-label');
const storageKey = 'pdd-study-progress-v1';
const journalKey = 'pdd-study-journal-v1';
const chatsKey = 'pdd-chats-v1';
const chatTtl = 30 * 24 * 60 * 60 * 1000;

function load(key) {
  try { return JSON.parse(localStorage.getItem(key)) ?? {}; }
  catch { return {}; }
}

function save() {
  try {
    localStorage.setItem(storageKey, JSON.stringify(history));
    localStorage.setItem(journalKey, JSON.stringify(journal));
  } catch { /* Прогресс остаётся в памяти вкладки. */ }
}

const history = load(storageKey);
const storedJournal = load(journalKey);
// mistakes: задания, где ученик ошибся и ещё не исправился; answered: все решённые задания.
const journal = {
  mistakes: Array.isArray(storedJournal.mistakes) ? storedJournal.mistakes.slice(-20) : [],
  answered: Array.isArray(storedJournal.answered) ? storedJournal.answered.slice(-50) : [],
};
let current;
let grading = false;

async function request(url, data) {
  const options = { signal: AbortSignal.timeout(120_000) };
  if (data) Object.assign(options, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(data) });
  const response = await fetch(url, options);
  const value = await response.json();
  if (!response.ok) throw new Error(value.error || t('requestFailed'));
  return value;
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

// Модель отвечает в Markdown: **жирный** превращается в <strong>, маркеры списков — в «•». Только текстовые узлы, без innerHTML.
function appendFormatted(container, text) {
  const plain = text.replace(/^\s*[*-]\s+/gm, '• ').replace(/(^|[\s(])\*(?!\s)([^*\n]+?)\*(?=[\s.,:;)]|$)/g, '$1$2');
  for (const part of plain.split(/(\*\*[^*\n]+\*\*)/g)) {
    if (/^\*\*[^*\n]+\*\*$/.test(part)) {
      const strong = document.createElement('strong');
      strong.textContent = part.slice(2, -2);
      container.append(strong);
    } else if (part) {
      container.append(document.createTextNode(part.replaceAll('**', '')));
    }
  }
}

function addMessage(role, text, image) {
  const message = document.createElement('article');
  message.classList.add('chat-message', role);
  message.setAttribute('aria-label', role === 'user' ? t('you') : t('assistant'));
  if (image) {
    const photo = document.createElement('img');
    photo.className = 'photo';
    photo.src = image;
    photo.alt = t('photoInMessage');
    message.append(photo);
  }
  const paragraph = document.createElement('p');
  if (role === 'assistant') appendFormatted(paragraph, text);
  else paragraph.textContent = text;
  message.append(paragraph);
  chatLog.append(message);
  return message;
}

function showReply(result) {
  const message = addMessage('assistant', result.text);
  if (result.notice) {
    const notice = document.createElement('p');
    notice.className = 'muted tool-note';
    notice.textContent = result.notice;
    message.prepend(notice);
  }
  if (result.sources.length) {
    const sources = document.createElement('div');
    sources.className = 'sources';
    showSources(sources, result.sources);
    message.append(sources);
  }
  if (result.photo) {
    const seen = document.createElement('details');
    seen.className = 'seen';
    const title = document.createElement('summary');
    title.textContent = t('botSaw');
    const text = document.createElement('p');
    text.textContent = result.photo;
    seen.append(title, text);
    message.append(seen);
  }
  const copy = document.createElement('button');
  copy.type = 'button';
  copy.className = 'copy';
  copy.textContent = t('copy');
  copy.addEventListener('click', async () => {
    try { await navigator.clipboard.writeText(result.text); copy.textContent = t('copied'); }
    catch { copy.textContent = t('copyFailed'); }
    setTimeout(() => { copy.textContent = t('copy'); }, 1600);
  });
  message.append(copy);
  if (result.tools.length) {
    const note = document.createElement('p');
    note.className = 'muted tool-note';
    note.textContent = `${result.mode === 'llm' ? t('modelAnswer') : t('localAnswer')} · ${result.tools.join(' · ')}`;
    message.append(note);
  }
  if (result.practice) {
    const open = document.createElement('button');
    open.type = 'button';
    open.className = 'chip';
    open.textContent = t('goToTask');
    open.addEventListener('click', () => {
      if (grading) return;
      const target = baseQuestions.find(question => question.id === result.practice.id);
      if (target) { setView('trainer'); showQuiz(target)?.focus(); }
    });
    message.append(open);
  }
  chatLog.scrollTop = chatLog.scrollHeight;
}


// Чаты: [{ id, title, updated, messages: [{ role, text, result? }] }], самые свежие первыми.
let chats = (() => {
  try {
    const stored = JSON.parse(localStorage.getItem(chatsKey));
    return Array.isArray(stored) ? stored.filter(chat => Date.now() - chat.updated < chatTtl) : [];
  } catch { return []; }
})();
let activeChat = (() => {
  try { return chats.find(chat => chat.id === localStorage.getItem('pdd-active-chat')) ?? null; }
  catch { return null; }
})();
let busy = false;

function saveChats() {
  try {
    localStorage.setItem(chatsKey, JSON.stringify(chats.slice(0, 30)));
    localStorage.setItem('pdd-active-chat', activeChat?.id ?? '');
  }
  catch { /* История чатов остаётся в памяти вкладки. */ }
}

function renderChatList() {
  chatList.replaceChildren();
  for (const chat of chats) {
    const item = document.createElement('li');
    item.classList.toggle('active', chat.id === activeChat?.id);
    const open = document.createElement('button');
    open.type = 'button';
    open.className = 'open-chat';
    open.textContent = chat.title;
    open.title = chat.title;
    open.addEventListener('click', () => openChat(chat.id));
    const remove = document.createElement('button');
    remove.type = 'button';
    remove.className = 'delete-chat';
    remove.textContent = '×';
    remove.setAttribute('aria-label', t('deleteChat', chat.title));
    remove.addEventListener('click', () => deleteChat(chat.id));
    item.append(open, remove);
    chatList.append(item);
  }
  chatsEmpty.hidden = chats.length > 0;
  chatsGroup.hidden = chats.length === 0;
}

function renderChat() {
  chatLog.replaceChildren();
  chatStatus.textContent = '';
  updateTitle();
  intro.hidden = Boolean(activeChat?.messages.length);
  for (const message of activeChat?.messages ?? []) {
    if (message.role === 'user') addMessage('user', message.text, message.image);
    else showReply(message.result);
  }
  renderChatList();
}

function openChat(id) {
  if (busy) return;
  setView('chat');
  activeChat = chats.find(chat => chat.id === id) ?? null;
  saveChats();
  renderChat();
  input.focus();
}

function deleteChat(id) {
  if (busy) return;
  chats = chats.filter(chat => chat.id !== id);
  if (activeChat?.id === id) activeChat = null;
  saveChats();
  renderChat();
}

function conversationOf(chat) {
  return (chat?.messages ?? []).map(message => ({
    // Описание фото попадает в историю, чтобы модель понимала уточняющие вопросы («а здесь можно повернуть?»).
    role: message.role,
    content: (message.role === 'user' ? (message.photo ? `${message.text}\n[Фото: ${message.photo}]` : message.text)
      : message.result.text).slice(0, 500),
  }));
}

async function sendQuestion(typed) {
  const photo = attachment;
  const question = typed || (photo ? t('photoQuestion') : '');
  if (!question || question.length > 500 || busy) return;
  busy = true;
  setView('chat');
  input.value = '';
  setAttachment(null);
  updateSend();
  if (!activeChat) {
    activeChat = { id: crypto.randomUUID?.() ?? String(Date.now()), title: question.slice(0, 60), updated: Date.now(), messages: [] };
    chats.unshift(activeChat);
  }
  const chat = activeChat;
  const previousTurns = conversationOf(chat).slice(-8);
  const userMessage = { role: 'user', text: question, image: photo?.thumb };
  chat.messages.push(userMessage);
  chat.updated = Date.now();
  chats = [chat, ...chats.filter(item => item !== chat)];
  saveChats();
  renderChat();
  chatLog.scrollTop = chatLog.scrollHeight;
  chatStatus.textContent = photo ? t('thinkingPhoto') : t('thinking');
  chatStatus.classList.add('thinking');
  try {
    const result = await request('/api/chat', {
      question, history: previousTurns, progress: history, mistakes: journal.mistakes, answered: journal.answered,
      image: photo?.dataUrl,
    });
    if (result.photo) userMessage.photo = result.photo;
    chat.messages.push({ role: 'assistant', result });
    chat.updated = Date.now();
    saveChats();
    if (activeChat === chat) { showReply(result); chatStatus.textContent = ''; }
  } catch (error) {
    chat.messages.pop();
    if (!chat.messages.length) { chats = chats.filter(item => item !== chat); if (activeChat === chat) activeChat = null; }
    saveChats();
    renderChat();
    chatStatus.textContent = error.name === 'TimeoutError' || error instanceof TypeError
      ? t('noResponse') : error.message;
    if (!input.value) input.value = typed;
    if (photo && !attachment) setAttachment(photo);
  } finally {
    busy = false;
    chatStatus.classList.remove('thinking');
    updateSend();
  }
}

function updateSend() {
  sendButton.disabled = busy || !(input.value.trim() || attachment);
}

// --- Фото -----------------------------------------------------------------------------------
// Фото сжимается в браузере: до 1600 px для модели и маленькая копия для истории чата.
let attachment = null;
const attachmentBox = document.querySelector('#attachment');
const attachmentPreview = document.querySelector('#attachment-preview');
const photoInput = document.querySelector('#photo-input');

function setAttachment(value) {
  attachment = value;
  attachmentBox.hidden = !value;
  attachmentPreview.src = value?.thumb ?? '';
  updateSend();
}

function shrink(image, maxSide, quality) {
  const scale = Math.min(1, maxSide / Math.max(image.naturalWidth, image.naturalHeight));
  const canvas = document.createElement('canvas');
  canvas.width = Math.round(image.naturalWidth * scale);
  canvas.height = Math.round(image.naturalHeight * scale);
  const context = canvas.getContext('2d');
  context.fillStyle = '#fff';
  context.fillRect(0, 0, canvas.width, canvas.height);
  context.drawImage(image, 0, 0, canvas.width, canvas.height);
  return canvas.toDataURL('image/jpeg', quality);
}

async function attachFile(file) {
  if (!file) return;
  if (!/^image\/(jpeg|png|webp)$/.test(file.type)) {
    chatStatus.textContent = t('photoFormat');
    return;
  }
  if (file.size > 20 * 1024 * 1024) {
    chatStatus.textContent = t('photoTooBig');
    return;
  }
  const url = URL.createObjectURL(file);
  try {
    const image = new Image();
    image.src = url;
    await image.decode();
    setAttachment({ dataUrl: shrink(image, 1600, 0.85), thumb: shrink(image, 360, 0.7) });
    chatStatus.textContent = '';
    input.focus();
  } catch {
    chatStatus.textContent = t('photoBroken');
  } finally {
    URL.revokeObjectURL(url);
  }
}

document.querySelector('#attach').addEventListener('click', () => photoInput.click());
photoInput.addEventListener('change', () => { attachFile(photoInput.files[0]); photoInput.value = ''; });
document.querySelector('#remove-photo').addEventListener('click', () => { setAttachment(null); input.focus(); });
input.addEventListener('paste', event => {
  const file = [...event.clipboardData.files].find(item => item.type.startsWith('image/'));
  if (file) { event.preventDefault(); attachFile(file); }
});
askForm.addEventListener('dragover', event => { event.preventDefault(); askForm.classList.add('dragging'); });
askForm.addEventListener('dragleave', () => askForm.classList.remove('dragging'));
askForm.addEventListener('drop', event => {
  event.preventDefault();
  askForm.classList.remove('dragging');
  attachFile(event.dataTransfer.files[0]);
});

askForm.addEventListener('submit', event => {
  event.preventDefault();
  sendQuestion(input.value.trim());
});
input.addEventListener('input', () => {
  updateSend();
  input.style.height = 'auto';
  input.style.height = `${Math.min(input.scrollHeight + 2, 200)}px`;
});
input.addEventListener('keydown', event => {
  if (event.key === 'Enter' && !event.shiftKey && !event.isComposing) {
    event.preventDefault();
    askForm.requestSubmit();
  }
});
suggestions.addEventListener('click', event => {
  if (event.target.closest('button')?.dataset.action === 'photo') return photoInput.click();
  const prompt = event.target.closest('button')?.dataset.prompt;
  if (prompt) sendQuestion(prompt);
});
for (const tab of tabs) {
  tab.addEventListener('click', () => {
    for (const other of tabs) other.setAttribute('aria-selected', String(other === tab));
    for (const chip of suggestions.children) chip.hidden = tab.dataset.filter !== 'all' && chip.dataset.cat !== tab.dataset.filter;
  });
}
newChat.addEventListener('click', () => {
  if (busy) return;
  setView('chat');
  activeChat = null;
  saveChats();
  renderChat();
  input.focus();
});

// --- Вид: чат или тренажёр в центральной колонке. Светофор в шапке переключает их. ---------------
let view = 'chat';

function updateTitle() {
  chatTitle.textContent = view === 'trainer' ? t('trainer') : activeChat?.title ?? t('newChat');
}

function setView(next) {
  view = next;
  const trainer = view === 'trainer';
  chatView.hidden = trainer;
  practice.hidden = !trainer;
  brand.setAttribute('aria-pressed', String(trainer));
  updateTitle();
  const hash = trainer ? '#practice' : '';
  if (location.hash !== hash) window.history.replaceState(null, '', hash || location.pathname + location.search);
}

brand.addEventListener('click', event => {
  event.preventDefault();
  closeProfile();
  setView(view === 'trainer' ? 'chat' : 'trainer');
  if (view === 'chat') input.focus();
});
document.querySelector('#back-to-chat').addEventListener('click', () => { setView('chat'); input.focus(); });
addEventListener('hashchange', () => setView(location.hash === '#practice' ? 'trainer' : 'chat'));

// --- Профиль ----------------------------------------------------------------------------------
function closeProfile() {
  profileMenu.hidden = true;
  profileButton.setAttribute('aria-expanded', 'false');
}
profileButton.addEventListener('click', () => {
  const open = profileMenu.hidden;
  profileMenu.hidden = !open;
  profileButton.setAttribute('aria-expanded', String(open));
});
document.addEventListener('click', event => {
  if (!profileMenu.hidden && !event.target.closest('.profile')) closeProfile();
});
document.addEventListener('keydown', event => {
  if (event.key === 'Escape' && !profileMenu.hidden) { closeProfile(); profileButton.focus(); }
});
document.querySelector('#profile-trainer').addEventListener('click', () => { closeProfile(); setView('trainer'); });
document.querySelector('#profile-review').addEventListener('click', () => {
  closeProfile();
  if (busy) return;
  activeChat = null;
  sendQuestion(t('reviewPrompt'));
});

// --- Язык интерфейса --------------------------------------------------------------------------
for (const button of document.querySelectorAll('[data-lang]')) {
  button.addEventListener('click', () => {
    setLanguage(button.dataset.lang);
    applyTheme(document.documentElement.dataset.theme === 'dark');
    if (!busy) renderChat(); else updateTitle();
    if (baseQuestions.length) rerenderTrainer();
  });
}
function applyTheme(dark) {
  document.documentElement.dataset.theme = dark ? 'dark' : 'light';
  themeToggle.setAttribute('aria-pressed', String(dark));
  themeToggle.setAttribute('aria-label', dark ? t('themeLight') : t('themeDark'));
}
applyTheme(document.documentElement.dataset.theme === 'dark');
matchMedia('(prefers-color-scheme: dark)').addEventListener('change', event => {
  try { if (!localStorage.getItem('pdd-theme')) applyTheme(event.matches); } catch { applyTheme(event.matches); }
});
themeToggle.addEventListener('click', () => {
  const dark = document.documentElement.dataset.theme !== 'dark';
  applyTheme(dark);
  try { localStorage.setItem('pdd-theme', dark ? 'dark' : 'light'); } catch { /* без сохранения */ }
});

function stats(topic) {
  return history[topic] ?? { right: 0, total: 0 };
}

function errorRate(topic) {
  const { right, total } = stats(topic);
  return total ? (total - right) / total : 0;
}

// --- Наборы задач -------------------------------------------------------------------------------
// Базовый набор — 30 готовых задач. «Новый тренажёр» просит сервер составить свежие вопросы по пунктам ПДД,
// которые ещё не попадались (их id копятся в usedRulesKey), поэтому каждый новый набор другой.
const roundKey = 'pdd-round-v1';
const usedRulesKey = 'pdd-used-rules-v1';
let baseQuestions = [];
let round = (() => {
  const stored = load(roundKey);
  const results = stored.results && typeof stored.results === 'object' ? stored.results : {};
  if (stored.kind === 'generated' && Array.isArray(stored.questions) && stored.questions.length) {
    return { kind: 'generated', number: stored.number || 1, questions: stored.questions, results };
  }
  return { kind: 'base', number: stored.number || 0, results };
})();
let screen = 'quiz';
let reviewFilter = 'all';

function saveRound() {
  try { localStorage.setItem(roundKey, JSON.stringify(round)); } catch { /* набор остаётся в памяти вкладки */ }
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

function showProgress() {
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
  resetProgress.hidden = !totals.total;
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

function showQuiz(selected) {
  // Сначала задачи со слабых тем и с прошлыми ошибками, затем остальные ещё не решённые в этом наборе.
  const mistaken = question => journal.mistakes.includes(question.id);
  current = selected ?? roundQuestions().filter(question => !isAnswered(question)).sort((a, b) =>
    mistaken(b) - mistaken(a) || errorRate(b.topic) - errorRate(a.topic) || stats(a.topic).total - stats(b.topic).total
  )[0];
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
  const actions = document.createElement('div');
  actions.className = 'finish-actions';
  actions.append(button(t('reviewAnswers'), 'primary', () => showReview(wrong ? 'wrong' : 'all')), newTrainerButton());
  card.append(icon, title, text, actions);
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

async function startNewRound(trigger) {
  if (grading) return;
  grading = true;
  for (const element of quiz.querySelectorAll('button')) element.disabled = true;
  trigger.textContent = t('generating');
  trigger.classList.add('loading');
  feedback.textContent = '';
  let used = [];
  try { used = JSON.parse(localStorage.getItem(usedRulesKey)) ?? []; } catch { /* без истории */ }
  if (!Array.isArray(used)) used = [];
  try {
    const questions = await request('/api/practice/new', { exclude: used.slice(-400), lang });
    used = [...used, ...questions.flatMap(question => question.rule_ids)].slice(-400);
    try { localStorage.setItem(usedRulesKey, JSON.stringify(used)); } catch { /* без сохранения */ }
    round = { kind: 'generated', number: (round.number || 0) + 1, questions, results: {} };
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
    save();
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

function rerenderTrainer() {
  showProgress();
  if (screen === 'finish') showFinish();
  else if (screen === 'review') showReview();
}

next.addEventListener('click', () => showQuiz()?.focus());
resetProgress.addEventListener('click', () => {
  closeProfile();
  if (!confirm(t('resetConfirm'))) return;
  for (const key of Object.keys(history)) delete history[key];
  journal.mistakes = [];
  journal.answered = [];
  round.results = {};
  save();
  saveRound();
  showProgress();
  showQuiz();
});
translatePage();
applyTheme(document.documentElement.dataset.theme === 'dark');
if (location.hash === '#practice') setView('trainer');
renderChat();
try {
  baseQuestions = await request('/api/practice');
  showProgress();
  showQuiz();
} catch (error) { feedback.textContent = error.message; }
