// Точка входа: подключает модули и один раз связывает их друг с другом (тему, язык, чат,
// тренажёр и разделы бокового меню). Логика каждого экрана находится в соответствующем модуле — см. /js.
import { translatePage } from '/i18n.js';
import { initTheme } from './js/theme.js';
import { initChat, focusInput } from './js/chat.js';
import { initTrainer } from './js/trainer.js';
import { initDashboard } from './js/dashboard.js';
import { initExam } from './js/exam.js';
import { initMistakes } from './js/mistakes.js';
import { initNav, setView, onSectionChange } from './js/nav.js';

translatePage();
initTheme(document.querySelector('#theme-toggle'));
initChat(setView);
initDashboard(setView);
initExam(setView);
initMistakes(setView);

// Список чатов имеет смысл только в разделе «Помощник» — скрываем его в остальных разделах.
const chatSidebar = document.querySelector('#chat-sidebar');
onSectionChange(section => { chatSidebar.hidden = section !== 'assistant'; });

// Тренажёр загружает список готовых задач с сервера — ждём этого до первого показа раздела,
// иначе «Продолжить обучение» и рекомендации на дашборде могут на миг оказаться пустыми.
await initTrainer();

initNav({
  sideNavEl: document.querySelector('#side-nav'),
  drawerOverlayEl: document.querySelector('#drawer-overlay'),
  menuToggleEl: document.querySelector('#menu-toggle'),
  brandEl: document.querySelector('#brand'),
  backToChatEl: document.querySelector('#back-to-chat'),
  focusChatInput: focusInput,
});
