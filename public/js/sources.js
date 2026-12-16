// Рендер карточек источников (пункты ПДД, знаки, разметка) под ответом — общий для чата, тренажёра
// и экзамена, чтобы ссылка на «Әділет»/eGov выглядела и вела себя одинаково везде. Плюс модальное
// окно с полной карточкой пункта — то, что открывается по клику на ссылку прямо внутри текста ответа
// (см. chat.js): номер пункта, глава, дата снимка корпуса (как «версия документа»), найденный
// фрагмент и, если он короче всего пункта, сам пункт целиком.
import { t } from '../i18n.js';

function titleOf(rule) {
  const label = rule.label ? rule.label[0].toUpperCase() + rule.label.slice(1) : t('ruleN', rule.rule_number);
  const name = rule.name && rule.name !== 'Общие положения' ? ` «${rule.name}»` : '';
  return rule.title || `${label}${name} · ${rule.chapter}`;
}

export function renderSources(container, rules) {
  container.replaceChildren();
  for (const rule of rules) {
    const item = document.createElement('details');
    const title = document.createElement('summary');
    title.textContent = titleOf(rule);
    const text = document.createElement('p');
    text.textContent = rule.passage || rule.text;
    item.append(title, text);
    if (rule.snapshot_date) item.append(el('p', 'muted source-version', t('sourceVersion', rule.snapshot_date)));
    if (rule.passage && rule.text && rule.passage !== rule.text) {
      const fullText = document.createElement('details');
      const fullSummary = document.createElement('summary');
      fullSummary.textContent = t('sourceShowFull');
      const fullBody = document.createElement('p');
      fullBody.textContent = rule.text;
      fullText.append(fullSummary, fullBody);
      item.append(fullText);
    }
    const link = document.createElement('a');
    link.href = rule.source_url;
    link.target = '_blank';
    link.rel = 'noopener noreferrer';
    link.textContent = rule.title ? t('openEgov') : t('openAdilet');
    item.append(link);
    container.append(item);
  }
}

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text != null) node.textContent = text;
  return node;
}

let overlay, panel;

function ensureModal() {
  if (overlay) return;
  overlay = el('div', 'source-modal-overlay');
  overlay.hidden = true;
  panel = el('div', 'source-modal');
  panel.setAttribute('role', 'dialog');
  panel.setAttribute('aria-modal', 'true');
  overlay.append(panel);
  overlay.addEventListener('click', event => { if (event.target === overlay) closeSourceModal(); });
  document.addEventListener('keydown', event => { if (event.key === 'Escape' && !overlay.hidden) closeSourceModal(); });
  document.body.append(overlay);
}

export function closeSourceModal() {
  if (overlay) overlay.hidden = true;
}

// Открывается по клику на ссылку пункта прямо в тексте ответа. Показывает только то, что реально
// найдено и подтверждено сервером (agent.py не даёт модели сослаться на непроверенный пункт) — никогда
// не придумывает содержимое, которого нет в объекте rule.
export function openSourceModal(rule) {
  ensureModal();
  panel.replaceChildren();
  const closeButton = el('button', 'icon-button source-modal-close', '×');
  closeButton.type = 'button';
  closeButton.setAttribute('aria-label', t('sourceModalClose'));
  closeButton.addEventListener('click', closeSourceModal);
  panel.append(closeButton);
  panel.append(el('h3', null, titleOf(rule)));
  const meta = el('dl', 'source-modal-meta');
  const addRow = (labelKey, value) => {
    if (!value) return;
    meta.append(el('dt', null, t(labelKey)), el('dd', null, value));
  };
  addRow('sourceRuleNumber', rule.rule_number ? t('ruleN', rule.rule_number) : null);
  addRow('sourceDocument', rule.chapter ?? null);
  addRow('sourceVersionLabel', rule.snapshot_date ?? null);
  panel.append(meta);
  panel.append(el('h4', null, t('sourceFragment')));
  panel.append(el('p', null, rule.passage || rule.text));
  if (rule.passage && rule.text && rule.passage !== rule.text) {
    const fullText = document.createElement('details');
    fullText.append(el('summary', null, t('sourceShowFull')), el('p', null, rule.text));
    panel.append(fullText);
  }
  const link = el('a', null, rule.title ? t('openEgov') : t('openAdilet'));
  link.href = rule.source_url;
  link.target = '_blank';
  link.rel = 'noopener noreferrer';
  panel.append(link);
  overlay.hidden = false;
  closeButton.focus();
}
