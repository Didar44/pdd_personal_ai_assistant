// Центр визуального распознавания: оболочка над уже существующим фото-пайплайном чата
// (Фото → описание моделью зрения → гибридный поиск → ответ со ссылками, см. chat.js/model.py) —
// без него не обойтись: он единственный источник реального понимания фото в проекте. Эта панель
// просто подсказывает, что сфотографировать, и подставляет подходящий вопрос в чат. Плюс текстовые
// флеш-карточки по знакам: в проекте нет картинок знаков (см. collect.py), только 31 описание
// внешнего вида, составленное авторами проекта, — карточки прямо помечены как не текст Правил.
import { t } from '../i18n.js';
import { request } from './api.js';

let overlay, panel, closeButton, triggerButton, tabAsk, tabCards, askPanel, cardsPanel, flashcardBox;
let setQuestionText, openPhotoPicker, focusInput;
let cards = null;
let cardIndex = 0;
let seenCount = 0;

const PROMPT_KEY = {
  sign: 'vision.signPrompt', marking: 'vision.markingPrompt',
  intersection: 'vision.intersectionPrompt', ticket: 'vision.ticketPrompt',
};

function open() {
  overlay.hidden = false;
  closeButton.focus();
}

function close() {
  overlay.hidden = true;
}

function selectTab(name) {
  const isAsk = name === 'ask';
  tabAsk.setAttribute('aria-selected', String(isAsk));
  tabCards.setAttribute('aria-selected', String(!isAsk));
  askPanel.hidden = !isAsk;
  cardsPanel.hidden = isAsk;
  if (!isAsk) loadFlashcards();
}

async function loadFlashcards() {
  if (cards) return renderFlashcard();
  flashcardBox.replaceChildren(document.createTextNode(t('setup.starting')));
  try {
    cards = await request('/api/signs/flashcards');
    cardIndex = 0;
    renderFlashcard();
  } catch {
    flashcardBox.replaceChildren(Object.assign(document.createElement('p'), { className: 'muted', textContent: t('vision.cardsError') }));
  }
}

function renderFlashcard() {
  if (!cards?.length) return;
  const card = cards[cardIndex % cards.length];
  flashcardBox.replaceChildren();
  const counter = document.createElement('p');
  counter.className = 'muted';
  counter.textContent = t('vision.cardCounter', (cardIndex % cards.length) + 1, cards.length);
  const description = document.createElement('p');
  description.className = 'vision-flashcard-description';
  description.textContent = card.appearance;
  flashcardBox.append(counter, description);
  const reveal = document.createElement('button');
  reveal.type = 'button';
  reveal.className = 'primary';
  reveal.textContent = t('vision.reveal');
  reveal.addEventListener('click', () => {
    const answer = document.createElement('p');
    answer.className = 'vision-flashcard-answer';
    answer.textContent = `${card.numbers.join(', ')} · ${card.name}`;
    reveal.replaceWith(answer, nextButton());
  });
  flashcardBox.append(reveal);
}

function nextButton() {
  const next = document.createElement('button');
  next.type = 'button';
  next.className = 'secondary';
  next.textContent = t('vision.nextCard');
  next.addEventListener('click', () => { cardIndex += 1; seenCount += 1; renderFlashcard(); });
  return next;
}

export function initVision() {
  overlay = document.querySelector('#vision-overlay');
  panel = document.querySelector('.vision-panel');
  closeButton = document.querySelector('#vision-close');
  triggerButton = document.querySelector('#vision-center-button');
  tabAsk = document.querySelector('#vision-tab-ask');
  tabCards = document.querySelector('#vision-tab-cards');
  askPanel = document.querySelector('#vision-ask-panel');
  cardsPanel = document.querySelector('#vision-cards-panel');
  flashcardBox = document.querySelector('#vision-flashcard');

  triggerButton.addEventListener('click', open);
  closeButton.addEventListener('click', close);
  overlay.addEventListener('click', event => { if (event.target === overlay) close(); });
  document.addEventListener('keydown', event => { if (event.key === 'Escape' && !overlay.hidden) close(); });
  tabAsk.addEventListener('click', () => selectTab('ask'));
  tabCards.addEventListener('click', () => selectTab('cards'));

  for (const button of document.querySelectorAll('[data-vision-prompt]')) {
    button.addEventListener('click', () => {
      setQuestionText(t(PROMPT_KEY[button.dataset.visionPrompt]));
      close();
      openPhotoPicker();
      focusInput();
    });
  }
}

export function connectChat(chat) {
  ({ setQuestionText, openPhotoPicker, focusInput } = chat);
}
