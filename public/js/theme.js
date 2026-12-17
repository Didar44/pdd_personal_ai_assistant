import { t } from '../i18n.js';
import { KEYS } from './state.js';
import { readRaw, writeRaw } from './storage.js';

let themeToggle;

export function applyTheme(dark) {
  document.documentElement.dataset.theme = dark ? 'dark' : 'light';
  themeToggle.setAttribute('aria-pressed', String(dark));
  themeToggle.setAttribute('aria-label', dark ? t('themeLight') : t('themeDark'));
}

export function initTheme(toggleElement) {
  themeToggle = toggleElement;
  applyTheme(document.documentElement.dataset.theme === 'dark');
  matchMedia('(prefers-color-scheme: dark)').addEventListener('change', event => {
    if (!readRaw(KEYS.theme)) applyTheme(event.matches);
  });
  themeToggle.addEventListener('click', () => {
    const dark = document.documentElement.dataset.theme !== 'dark';
    applyTheme(dark);
    writeRaw(KEYS.theme, dark ? 'dark' : 'light');
  });
}
