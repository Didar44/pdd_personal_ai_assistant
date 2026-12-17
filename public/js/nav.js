// Разделы приложения: регистрация блоков контента и переключение между ними (боковое меню, мобильная
// панель, адресная строка). Чат и Тренажёр — существующие, самостоятельные экраны; остальные разделы
// (Дашборд, Экзамен, Ошибки, Аналитика) появятся в следующих фазах — сейчас это промежуточная заглушка.
import { t, setLanguage, lang } from '../i18n.js';
import { applyTheme } from './theme.js';
import { reviewMistakesPrompt, rerenderOnLanguageChange, refreshTitle } from './chat.js';
import { baseQuestions, rerenderTrainer } from './trainer.js';
import { renderDashboard } from './dashboard.js';
import { renderCurrent as renderExam } from './exam.js';
import { renderMistakes } from './mistakes.js';
import { renderAnalytics } from './analytics.js';

const HASH_BY_SECTION = { assistant: '', practice: '#practice', dashboard: '#dashboard',
                          exam: '#exam', mistakes: '#mistakes', analytics: '#analytics' };
// Заголовок над контентом для разделов без собственного заголовка (у чата его ведёт сам chat.js:
// показывает название активного диалога, а не статичный текст).
const TITLE_KEY_BY_SECTION = { practice: 'trainer', dashboard: 'nav.dashboard', exam: 'nav.exam',
                               mistakes: 'nav.mistakes', analytics: 'nav.analytics' };
const sections = new Map(); // id -> { root, navButton }
let view = 'assistant';
let listeners = [];

export function registerSection(id, root, navButton) {
  sections.set(id, { root, navButton });
}

export function getView() {
  return view;
}

export function onSectionChange(callback) {
  listeners.push(callback);
}

export function setView(next) {
  if (!sections.has(next)) next = 'assistant';
  view = next;
  for (const [id, section] of sections) {
    section.root.hidden = id !== next;
    section.navButton?.setAttribute('aria-current', String(id === next));
  }
  const hash = HASH_BY_SECTION[next] ?? '';
  if (location.hash !== hash) window.history.replaceState(null, '', hash || location.pathname + location.search);
  if (TITLE_KEY_BY_SECTION[next]) document.querySelector('#chat-title').textContent = t(TITLE_KEY_BY_SECTION[next]);
  else if (next === 'assistant') refreshTitle();
  if (next === 'dashboard') renderDashboard();
  if (next === 'exam') renderExam();
  if (next === 'mistakes') renderMistakes();
  if (next === 'analytics') renderAnalytics();
  closeDrawer();
  for (const listener of listeners) listener(next);
}

function sectionFromHash() {
  const hash = location.hash;
  return Object.keys(HASH_BY_SECTION).find(id => HASH_BY_SECTION[id] === hash) ?? 'assistant';
}

// --- Мобильная выезжающая панель с разделами -----------------------------------------------
let sideNav, drawerOverlay, menuToggle;

function openDrawer() {
  sideNav.classList.add('open');
  drawerOverlay.hidden = false;
  menuToggle?.setAttribute('aria-expanded', 'true');
}

function closeDrawer() {
  sideNav?.classList.remove('open');
  if (drawerOverlay) drawerOverlay.hidden = true;
  menuToggle?.setAttribute('aria-expanded', 'false');
}

// --- Профиль: раскрывающееся меню в шапке --------------------------------------------------
let profileButton, profileMenu;

function closeProfile() {
  profileMenu.hidden = true;
  profileButton.setAttribute('aria-expanded', 'false');
}

function initProfileMenu() {
  profileButton = document.querySelector('#profile-button');
  profileMenu = document.querySelector('#profile-menu');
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
  // Любое действие из меню (тренажёр, разбор ошибок, сброс прогресса) закрывает сам выпадающий список.
  profileMenu.addEventListener('click', event => { if (event.target.closest('button')) closeProfile(); });
  document.querySelector('#profile-trainer').addEventListener('click', () => setView('practice'));
  document.querySelector('#profile-review').addEventListener('click', reviewMistakesPrompt);
}

function initLanguageSwitch() {
  for (const button of document.querySelectorAll('[data-lang]')) {
    button.addEventListener('click', () => {
      setLanguage(button.dataset.lang);
      applyTheme(document.documentElement.dataset.theme === 'dark');
      rerenderOnLanguageChange();
      if (baseQuestions.length) rerenderTrainer();
      if (TITLE_KEY_BY_SECTION[view]) document.querySelector('#chat-title').textContent = t(TITLE_KEY_BY_SECTION[view]);
      if (view === 'dashboard') renderDashboard();
      if (view === 'exam') renderExam();
      if (view === 'mistakes') renderMistakes();
      if (view === 'analytics') renderAnalytics();
    });
  }
}

export function initNav({ sideNavEl, drawerOverlayEl, menuToggleEl, brandEl, backToChatEl, focusChatInput }) {
  sideNav = sideNavEl;
  drawerOverlay = drawerOverlayEl;
  menuToggle = menuToggleEl;
  for (const button of sideNav.querySelectorAll('[data-section]')) {
    const id = button.dataset.section;
    registerSection(id, document.querySelector(button.dataset.target), button);
    button.addEventListener('click', () => setView(id));
  }
  menuToggle?.addEventListener('click', () => (sideNav.classList.contains('open') ? closeDrawer() : openDrawer()));
  drawerOverlay?.addEventListener('click', closeDrawer);
  document.addEventListener('keydown', event => { if (event.key === 'Escape') closeDrawer(); });
  addEventListener('hashchange', () => setView(sectionFromHash()));

  brandEl.addEventListener('click', event => { event.preventDefault(); closeProfile(); setView('assistant'); focusChatInput(); });
  backToChatEl.addEventListener('click', () => { setView('assistant'); focusChatInput(); });

  initProfileMenu();
  initLanguageSwitch();
  setView(sectionFromHash());
}
