import { t, lang } from '../i18n.js';
import { request } from './api.js';
import { readJSON, writeJSON, readRaw, writeRaw } from './storage.js';
import { baseQuestions, showQuiz, grading } from './trainer.js';
import { history, journal } from './state.js';

const CHATS_KEY = 'pdd-chats-v1';
const ACTIVE_CHAT_KEY = 'pdd-active-chat';
const CHAT_TTL = 30 * 24 * 60 * 60 * 1000;

let askForm, sendButton, input, chatLog, chatStatus, chatTitle, intro, newChatButton, chatList,
  chatsEmpty, chatsGroup, suggestions, tabs, attachmentBox, attachmentPreview, photoInput;
let setView = () => {}; // передаётся из nav.js при инициализации, чтобы избежать циклического импорта

// Чаты: [{ id, title, updated, messages: [{ role, text, result? }] }], самые свежие первыми.
let chats = (() => {
  const stored = readJSON(CHATS_KEY, []);
  return Array.isArray(stored) ? stored.filter(chat => Date.now() - chat.updated < CHAT_TTL) : [];
})();
let activeChat = chats.find(chat => chat.id === readRaw(ACTIVE_CHAT_KEY)) ?? null;
let busy = false;
let attachment = null;

function saveChats() {
  writeJSON(CHATS_KEY, chats.slice(0, 30));
  writeRaw(ACTIVE_CHAT_KEY, activeChat?.id ?? '');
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
      if (target) { setView('practice'); showQuiz(target)?.focus(); }
    });
    message.append(open);
  }
  chatLog.scrollTop = chatLog.scrollHeight;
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

function updateTitle() {
  chatTitle.textContent = activeChat?.title ?? t('newChat');
}

// Заголовок #chat-title общий для всех разделов; остальные разделы задают его сами при переключении
// (nav.js), а при возврате в «Помощник» его нужно вернуть к названию активного чата явно.
export function refreshTitle() {
  updateTitle();
}

export function renderChat() {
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
  setView('assistant');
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

export async function sendQuestion(typed) {
  const photo = attachment;
  const question = typed || (photo ? t('photoQuestion') : '');
  if (!question || question.length > 500 || busy) return;
  busy = true;
  setView('assistant');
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

export function reviewMistakesPrompt() {
  if (busy) return;
  activeChat = null;
  sendQuestion(t('reviewPrompt'));
}

export function startNewChat() {
  if (busy) return;
  setView('assistant');
  activeChat = null;
  saveChats();
  renderChat();
  input.focus();
}

export function focusInput() {
  input.focus();
}

export function openPhotoPicker() {
  photoInput.click();
}

function updateSend() {
  sendButton.disabled = busy || !(input.value.trim() || attachment);
}

// --- Фото -----------------------------------------------------------------------------------
// Фото сжимается в браузере: до 1600 px для модели и маленькая копия для истории чата.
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

export function rerenderOnLanguageChange() {
  if (!busy) renderChat(); else updateTitle();
}

export function initChat(injectedSetView) {
  setView = injectedSetView;
  askForm = document.querySelector('#ask-form');
  sendButton = askForm.querySelector('.send');
  input = askForm.elements.question;
  chatLog = document.querySelector('#chat-log');
  chatStatus = document.querySelector('#chat-status');
  chatTitle = document.querySelector('#chat-title');
  intro = document.querySelector('#intro');
  newChatButton = document.querySelector('#new-chat');
  chatList = document.querySelector('#chat-list');
  chatsEmpty = document.querySelector('#chats-empty');
  chatsGroup = document.querySelector('#chats-group');
  suggestions = document.querySelector('#suggestions');
  tabs = document.querySelectorAll('.tab');
  attachmentBox = document.querySelector('#attachment');
  attachmentPreview = document.querySelector('#attachment-preview');
  photoInput = document.querySelector('#photo-input');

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
  newChatButton.addEventListener('click', startNewChat);

  renderChat();
}
