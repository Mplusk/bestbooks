const kinds: Record<string, string> = {
  character: 'Персонаж', place: 'Место', item: 'Предмет', secret: 'Тайна',
  thread: 'Сюжетная линия', rule: 'Правило мира', organization: 'Организация', other: 'Другое',
};
const predicates: Record<string, string> = {
  status: 'Состояние', health: 'Здоровье', location: 'Местоположение', owner: 'Владелец',
  holder: 'У кого находится', lost: 'Потеря предмета', holds_clue: 'Улика', knows: 'Знает',
  inferred: 'Сделал вывод', revealed: 'Раскрыто читателю', belief: 'Убеждение',
  opened: 'Начало линии', resolved: 'Развязка', exception: 'Исключение', ability: 'Способность',
};
const layers: Record<string, string> = { reality: 'Действительность', dream: 'Сон', memory: 'Воспоминание', plan: 'План' };
export const worldKind = (code: string) => kinds[code] ?? code;
export const worldPredicate = (code: string) => predicates[code] ?? code;
export const worldLayer = (code: string) => layers[code] ?? code;
export const worldCalendar = (code: string) => code === 'story' ? 'Основной календарь' : code;
