// Лёгкие SVG-графики без сторонних библиотек (проект сознательно без сборки и зависимостей
// фронтенда). Бар-чарт — для сравнения величины (точность по теме, число вопросов в день):
// последовательный/статусный цвет по значению, а не один цвет на категорию — тем бывает до 26,
// категориальная палитра такого размера нечитаема. Подсказки — через нативный SVG <title>,
// без своей JS-логики наведения.
const NS = 'http://www.w3.org/2000/svg';

function svgEl(tag, attrs = {}) {
  const node = document.createElementNS(NS, tag);
  for (const [key, value] of Object.entries(attrs)) node.setAttribute(key, String(value));
  return node;
}

function withTitle(node, text) {
  const title = svgEl('title');
  title.textContent = text;
  node.append(title);
  return node;
}

export function cssVar(name) {
  return getComputedStyle(document.documentElement).getPropertyValue(name).trim();
}

// Статусный цвет по значению 0–1: ≥0.8 — хорошо, ≥0.5 — предупреждение, иначе — плохо.
// Используется только там, где porog осмысленен (точность), не как украшение.
export function statusColor(ratio) {
  if (ratio >= 0.8) return cssVar('--good-line');
  if (ratio >= 0.5) return cssVar('--warn-line');
  return cssVar('--bad-line');
}

// Горизонтальный бар-чарт: одна мера на подпись. colorOf(item) определяет цвет каждого бара
// (последовательный хвост или статусный — не категориальный), valueText(item) — текст у края бара.
export function horizontalBarChart({ items, width = 600, barHeight = 20, gap = 10, labelWidth = 170,
                                     colorOf, valueText, max }) {
  const trackWidth = Math.max(40, width - labelWidth - 56);
  const domainMax = max ?? Math.max(1, ...items.map(item => item.value));
  const height = items.length * (barHeight + gap) + gap;
  const svg = svgEl('svg', { viewBox: `0 0 ${width} ${height}`, width: '100%', height, role: 'img',
                             'aria-label': items.map(item => `${item.label}: ${valueText ? valueText(item) : item.value}`).join('; ') });
  items.forEach((item, index) => {
    const y = gap + index * (barHeight + gap);
    const label = svgEl('text', { x: labelWidth - 10, y: y + barHeight / 2, 'text-anchor': 'end',
                                  'dominant-baseline': 'middle', class: 'chart-label' });
    label.textContent = item.label;
    const track = svgEl('rect', { x: labelWidth, y, width: trackWidth, height: barHeight, rx: 4, class: 'chart-track' });
    const ratio = Math.max(0, Math.min(1, item.value / domainMax));
    const barWidth = Math.max(item.value > 0 ? 6 : 0, ratio * trackWidth);
    const bar = svgEl('rect', { x: labelWidth, y, width: barWidth, height: barHeight, rx: 4, fill: colorOf(item) });
    const text = valueText ? valueText(item) : String(item.value);
    withTitle(bar, `${item.label}: ${text}`);
    const value = svgEl('text', { x: labelWidth + barWidth + 8, y: y + barHeight / 2,
                                  'dominant-baseline': 'middle', class: 'chart-value' });
    value.textContent = text;
    svg.append(label, track, bar, value);
  });
  return svg;
}

// Линия тренда (одна серия — точность/активность по неделям): без категориальной палитры,
// легенда не нужна (заголовок секции уже называет, что показано), подписаны только точки.
export function trendLine({ points, width = 600, height = 160, valueText, max }) {
  const padding = { top: 16, right: 16, bottom: 24, left: 16 };
  const plotWidth = width - padding.left - padding.right;
  const plotHeight = height - padding.top - padding.bottom;
  const domainMax = max ?? Math.max(1, ...points.map(point => point.value));
  const stepX = points.length > 1 ? plotWidth / (points.length - 1) : 0;
  const color = cssVar('--accent');
  const coords = points.map((point, index) => ({
    x: padding.left + index * stepX,
    y: padding.top + plotHeight - (Math.max(0, Math.min(1, point.value / domainMax)) * plotHeight),
    point,
  }));
  const svg = svgEl('svg', { viewBox: `0 0 ${width} ${height}`, width: '100%', height, role: 'img',
                             'aria-label': points.map(point => `${point.label}: ${valueText ? valueText(point) : point.value}`).join('; ') });
  const baseline = svgEl('line', { x1: padding.left, x2: width - padding.right, y1: padding.top + plotHeight,
                                   y2: padding.top + plotHeight, class: 'chart-axis' });
  svg.append(baseline);
  if (coords.length > 1) {
    const path = svgEl('path', { d: coords.map((coord, index) => `${index ? 'L' : 'M'}${coord.x},${coord.y}`).join(' '),
                                 fill: 'none', stroke: color, 'stroke-width': 2, 'stroke-linecap': 'round', 'stroke-linejoin': 'round' });
    svg.append(path);
  }
  coords.forEach(({ x, y, point }, index) => {
    const dot = svgEl('circle', { cx: x, cy: y, r: 5, fill: color, stroke: cssVar('--surface'), 'stroke-width': 2 });
    withTitle(dot, `${point.label}: ${valueText ? valueText(point) : point.value}`);
    svg.append(dot);
    const text = svgEl('text', { x, y: height - 4, 'text-anchor': index === 0 ? 'start' : index === coords.length - 1 ? 'end' : 'middle',
                                 class: 'chart-label' });
    text.textContent = point.label;
    svg.append(text);
    if (index === coords.length - 1) {
      const endLabel = svgEl('text', { x, y: y - 10, 'text-anchor': 'end', class: 'chart-value' });
      endLabel.textContent = valueText ? valueText(point) : String(point.value);
      svg.append(endLabel);
    }
  });
  return svg;
}
