// Рендер карточек источников (пункты ПДД, знаки, разметка) под ответом — общий для чата, тренажёра
// и экзамена, чтобы ссылка на «Әділет»/eGov выглядела и вела себя одинаково везде.
import { t } from '../i18n.js';

export function renderSources(container, rules) {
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
