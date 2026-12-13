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
const bell = document.querySelector('#mistakes-bell');
const bellCount = document.querySelector('#mistakes-count');
const avatar = document.querySelector('#avatar');
const progress = document.querySelector('#progress');
const quiz = document.querySelector('#quiz');
const feedback = document.querySelector('#feedback');
const quizSources = document.querySelector('#quiz-sources');
const next = document.querySelector('#next');
const topicStats = document.querySelector('#topic-stats');
const resetProgress = document.querySelector('#reset-progress');
const progressBar = document.querySelector('#progress-bar');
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
const seen = new Set();
let questions = [];
let current;
let grading = false;

async function request(url, data) {
  const options = { signal: AbortSignal.timeout(120_000) };
  if (data) Object.assign(options, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(data) });
  const response = await fetch(url, options);
  const value = await response.json();
  if (!response.ok) throw new Error(value.error || 'Запрос завершился ошибкой.');
  return value;
}

function showSources(container, rules) {
  container.replaceChildren();
  for (const rule of rules) {
    const item = document.createElement('details');
    const title = document.createElement('summary');
    const label = rule.label ? rule.label[0].toUpperCase() + rule.label.slice(1) : `Пункт ${rule.rule_number}`;
    const name = rule.name && rule.name !== 'Общие положения' ? ` «${rule.name}»` : '';
    title.textContent = rule.title || `${label}${name} · ${rule.chapter}`;
    const text = document.createElement('p');
    text.textContent = rule.passage || rule.text;
    const link = document.createElement('a');
    link.href = rule.source_url;
    link.target = '_blank';
    link.rel = 'noopener noreferrer';
    link.textContent = rule.title ? 'Открыть памятку eGov' : 'Открыть в «Әділет»';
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
  message.setAttribute('aria-label', role === 'user' ? 'Вы' : 'Помощник');
  if (image) {
    const photo = document.createElement('img');
    photo.className = 'photo';
    photo.src = image;
    photo.alt = 'Фото, приложенное к вопросу';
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
    title.textContent = 'Что бот увидел на фото';
    const text = document.createElement('p');
    text.textContent = result.photo;
    seen.append(title, text);
    message.append(seen);
  }
  const copy = document.createElement('button');
  copy.type = 'button';
  copy.className = 'copy';
  copy.textContent = 'Копировать';
  copy.addEventListener('click', async () => {
    try { await navigator.clipboard.writeText(result.text); copy.textContent = 'Скопировано'; }
    catch { copy.textContent = 'Не удалось скопировать'; }
    setTimeout(() => { copy.textContent = 'Копировать'; }, 1600);
  });
  message.append(copy);
  if (result.tools.length) {
    const note = document.createElement('p');
    note.className = 'muted tool-note';
    note.textContent = `${result.mode === 'llm' ? 'Ответ модели' : 'Локальный ответ'} · ${result.tools.join(' · ')}`;
    message.append(note);
  }
  if (result.practice) {
    const open = document.createElement('button');
    open.type = 'button';
    open.className = 'chip';
    open.textContent = 'Перейти к задаче';
    open.addEventListener('click', () => {
      if (grading) return;
      const target = questions.find(question => question.id === result.practice.id);
      if (target) { showQuiz(target)?.focus(); document.querySelector('#practice').scrollIntoView({ behavior: 'smooth', block: 'start' }); }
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
    remove.setAttribute('aria-label', `Удалить чат «${chat.title}»`);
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
  chatTitle.textContent = activeChat?.title ?? 'Новый чат';
  intro.hidden = Boolean(activeChat?.messages.length);
  for (const message of activeChat?.messages ?? []) {
    if (message.role === 'user') addMessage('user', message.text, message.image);
    else showReply(message.result);
  }
  renderChatList();
}

function openChat(id) {
  if (busy) return;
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
  const question = typed || (photo ? 'Что на фото и что об этом говорят ПДД?' : '');
  if (!question || question.length > 500 || busy) return;
  busy = true;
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
  chatStatus.textContent = photo ? 'Помощник рассматривает фото и ищет в ПДД' : 'Помощник ищет в ПДД и готовит ответ';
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
      ? 'Чат не получил ответ от сервера. Повторите отправку.' : error.message;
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
    chatStatus.textContent = 'Поддерживаются фото в форматах JPEG, PNG и WebP.';
    return;
  }
  if (file.size > 20 * 1024 * 1024) {
    chatStatus.textContent = 'Фото слишком большое: выберите файл до 20 МБ.';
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
    chatStatus.textContent = 'Не удалось открыть это изображение. Попробуйте другой файл.';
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
  activeChat = null;
  saveChats();
  renderChat();
  input.focus();
});
bell.addEventListener('click', () => {
  if (busy) return;
  activeChat = null;
  sendQuestion('Разбери мои ошибки');
});
function applyTheme(dark) {
  document.documentElement.dataset.theme = dark ? 'dark' : 'light';
  themeToggle.setAttribute('aria-pressed', String(dark));
  themeToggle.setAttribute('aria-label', dark ? 'Светлая тема' : 'Тёмная тема');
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

function showProgress() {
  const totals = Object.values(history).reduce((result, entry) => ({
    right: result.right + entry.right, total: result.total + entry.total,
  }), { right: 0, total: 0 });
  const solved = journal.answered.filter(id => questions.some(question => question.id === id)).length;
  progressBar.style.width = questions.length ? `${100 * solved / questions.length}%` : '0';
  progress.textContent = totals.total
    ? `Решено задач: ${solved} из ${questions.length}. Верных ответов: ${totals.right} из ${totals.total}. На повторе: ${journal.mistakes.length}`
    : `Задач в тренажёре: ${questions.length}. Решите первую — помощник начнёт подбирать задачи под ваши слабые темы.`;
  resetProgress.hidden = !totals.total;
  avatar.textContent = totals.total ? `${Math.round(100 * totals.right / totals.total)}%` : '—';
  avatar.title = totals.total ? `Верных ответов: ${totals.right} из ${totals.total}` : 'Вы ещё не решали задачи';
  bellCount.hidden = !journal.mistakes.length;
  bellCount.textContent = journal.mistakes.length;
  bell.setAttribute('aria-label', journal.mistakes.length ? `Разобрать мои ошибки: ${journal.mistakes.length}` : 'Разобрать мои ошибки');
  topicStats.replaceChildren();
  const topics = [...new Set(questions.map(question => question.topic))];
  for (const topic of topics.filter(name => stats(name).total).sort((a, b) => errorRate(b) - errorRate(a))) {
    const { right, total } = stats(topic);
    const row = document.createElement('li');
    const bar = document.createElement('meter');
    bar.min = 0; bar.max = total; bar.value = right; bar.low = total * 0.6; bar.optimum = total;
    bar.setAttribute('aria-label', `${topic}: ${right} из ${total}`);
    const label = document.createElement('span');
    label.textContent = `${topic} · ${right}/${total}`;
    row.append(label, bar);
    topicStats.append(row);
  }
}

function showQuiz(selected) {
  if (seen.size === questions.length) seen.clear();
  // Сначала задания с прошлыми ошибками, затем слабые темы, затем ещё не решённые задания.
  const mistaken = question => journal.mistakes.includes(question.id);
  const fresh = question => !journal.answered.includes(question.id);
  current = selected ?? questions.filter(question => !seen.has(question.id)).sort((a, b) =>
    mistaken(b) - mistaken(a) || errorRate(b.topic) - errorRate(a.topic) || fresh(b) - fresh(a)
    || stats(a.topic).total - stats(b.topic).total
  )[0];
  if (!current) return;
  feedback.textContent = '';
  quizSources.replaceChildren();
  next.hidden = true;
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

async function submitChoice(choice, buttons) {
  grading = true;
  buttons.forEach(button => { button.disabled = true; });
  try {
    const result = await request('/api/grade', { id: current.id, choice });
    const previous = stats(current.topic);
    history[current.topic] = { right: previous.right + Number(result.correct), total: previous.total + 1 };
    journal.mistakes = journal.mistakes.filter(id => id !== current.id);
    if (!result.correct) journal.mistakes = [...journal.mistakes, current.id].slice(-20);
    journal.answered = [...journal.answered.filter(id => id !== current.id), current.id].slice(-50);
    save();
    seen.add(current.id);
    showProgress();
    feedback.textContent = `${result.correct ? 'Верно.' : 'Ошибка.'} ${result.explanation}`;
    buttons[result.correctIndex].classList.add('correct');
    if (!result.correct) buttons[choice].classList.add('incorrect');
    showSources(quizSources, result.sources);
    next.hidden = false;
    next.focus();
  } catch (error) {
    feedback.textContent = error.message;
    buttons.forEach(button => { button.disabled = false; });
  } finally { grading = false; }
}

next.addEventListener('click', () => showQuiz()?.focus());
resetProgress.addEventListener('click', () => {
  if (!confirm('Сбросить статистику и список ошибок?')) return;
  for (const key of Object.keys(history)) delete history[key];
  journal.mistakes = [];
  journal.answered = [];
  save();
  showProgress();
});
renderChat();
try {
  questions = await request('/api/practice');
  showProgress();
  showQuiz();
} catch (error) { feedback.textContent = error.message; }
