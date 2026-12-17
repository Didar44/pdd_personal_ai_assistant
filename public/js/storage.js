// Общий доступ к localStorage: один обработчик ошибок вместо try/catch в каждом месте, где раньше
// хранилище читалось или писалось напрямую (прогресс, чаты, набор тренажёра, тема, язык и т. д.).

export function readJSON(key, fallback) {
  try {
    const value = JSON.parse(localStorage.getItem(key));
    return value ?? fallback;
  } catch {
    return fallback;
  }
}

export function writeJSON(key, value) {
  try {
    localStorage.setItem(key, JSON.stringify(value));
    return true;
  } catch {
    return false; // Данные остаются в памяти вкладки, но не переживут перезагрузку страницы.
  }
}

export function readRaw(key, fallback = null) {
  try {
    return localStorage.getItem(key) ?? fallback;
  } catch {
    return fallback;
  }
}

export function writeRaw(key, value) {
  try {
    localStorage.setItem(key, value);
    return true;
  } catch {
    return false;
  }
}
