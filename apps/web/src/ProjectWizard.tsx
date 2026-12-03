import { useState } from 'react';
import * as Dialog from '@radix-ui/react-dialog';
import { TextSuggestions } from './TextSuggestions';
export type WizardResult = {
  title: string;
  description: string;
  wizard_config: {
    genre: string;
    subgenre: string;
    audience: string;
    structure: string;
    pov: string;
    mode: string;
  };
};
export function ProjectWizard({ create }: { create: (value: WizardResult) => Promise<void> }) {
  const [step, setStep] = useState(0);
  const [title, setTitle] = useState('');
  const [idea, setIdea] = useState('');
  const [genre, setGenre] = useState('');
  const [subgenre, setSubgenre] = useState('');
  const [audience, setAudience] = useState('');
  const [limits, setLimits] = useState('');
  const [series, setSeries] = useState(true);
  const [books, setBooks] = useState('3');
  const [words, setWords] = useState('60000');
  const [chapters, setChapters] = useState('20');
  const [scenes, setScenes] = useState('2–3');
  const [pov, setPov] = useState('Третье лицо, ограниченная точка зрения');
  const [tense, setTense] = useState('Прошедшее');
  const [mode, setMode] = useState('Сопровождаемый');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const sections = ['Идея', 'Жанр', 'Масштаб', 'Повествование', 'Проверка'];
  async function finish() {
    setError('');
    setBusy(true);
    try {
      const description = [idea, limits ? `Ограничения: ${limits}.` : ''].filter(Boolean).join('\n\n');
      const structure = `${series ? `Серия, план ${books} книг` : 'Отдельная книга'}; ориентир ${words} слов на книгу, ${chapters} глав, ${scenes} сцены на главу.`;
      await create({
        title,
        description,
        wizard_config: {
          genre,
          subgenre,
          audience,
          structure,
          pov: `${pov}; ${tense.toLowerCase()} время`,
          mode,
        },
      });
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Не удалось создать проект');
    } finally {
      setBusy(false);
    }
  }
  return (
    <div>
      <Dialog.Description className="muted">
        Настройте основу истории. Генерация начинается только отдельной командой.
      </Dialog.Description>
      <p className="wizard-progress">
        {sections.map((s, i) => (
          <span className={i === step ? 'current' : ''} key={s}>
            {s}
          </span>
        ))}
      </p>
      {step === 0 && (
        <div>
          <label>
            Название
            <input
              autoFocus
              required
              value={title}
              onChange={(e) => setTitle(e.target.value)}
              placeholder="Название вашей истории"
            />
          </label>
          <TextSuggestions field="Название проекта" value={title} onSelect={setTitle} context={idea} maxLength={300} />
          <label>
            Идея или мир
            <textarea
              rows={4}
              value={idea}
              onChange={(e) => setIdea(e.target.value)}
              placeholder="О чём эта история и где она происходит?"
            />
          </label>
          <TextSuggestions field="Идея или мир" value={idea} onSelect={setIdea} context={title} />
        </div>
      )}
      {step === 1 && (
        <div>
          <label>
            Жанр
            <input
              value={genre}
              onChange={(e) => setGenre(e.target.value)}
              placeholder="Например, семейная сага"
            />
          </label>
          <TextSuggestions field="Жанр" value={genre} onSelect={setGenre} context={idea} maxLength={200} />
          <label>
            Поджанр
            <input
              value={subgenre}
              onChange={(e) => setSubgenre(e.target.value)}
              placeholder="Например, историческая проза"
            />
          </label>
          <TextSuggestions field="Поджанр" value={subgenre} onSelect={setSubgenre} context={[idea, genre].filter(Boolean).join('\n')} maxLength={200} />
          <label>
            Аудитория
            <input
              value={audience}
              onChange={(e) => setAudience(e.target.value)}
              placeholder="Для кого эта история"
            />
          </label>
          <TextSuggestions field="Аудитория" value={audience} onSelect={setAudience} context={[idea, genre].filter(Boolean).join('\n')} maxLength={200} />
          <label>
            Ограничения и темы
            <textarea
              rows={3}
              value={limits}
              onChange={(e) => setLimits(e.target.value)}
              placeholder="Что важно учитывать"
            />
          </label>
          <TextSuggestions field="Ограничения и темы" value={limits} onSelect={setLimits} context={[idea, genre, audience].filter(Boolean).join('\n')} />
        </div>
      )}
      {step === 2 && (
        <div>
          <label>
            Формат
            <select
              value={series ? 'series' : 'book'}
              onChange={(e) => setSeries(e.target.value === 'series')}
            >
              <option value="series">Серия</option>
              <option value="book">Отдельная книга</option>
            </select>
          </label>
          {series && (
            <label>
              Планируемых книг
              <input
                type="number"
                min="1"
                max="100"
                value={books}
                onChange={(e) => setBooks(e.target.value)}
              />
            </label>
          )}
          <label>
            Слов на книгу
            <input type="number" min="1" value={words} onChange={(e) => setWords(e.target.value)} />
          </label>
          <label>
            Глав на книгу
            <input type="number" min="1" value={chapters} onChange={(e) => setChapters(e.target.value)} />
          </label>
          <label>
            Сцен на главу
            <input value={scenes} onChange={(e) => setScenes(e.target.value)} />
          </label>
          <p className="muted">Это ориентиры. Книги и главы автоматически не создаются.</p>
        </div>
      )}
      {step === 3 && (
        <div>
          <label>
            Точка зрения
            <select value={pov} onChange={(e) => setPov(e.target.value)}>
              <option>Третье лицо, ограниченная точка зрения</option>
              <option>Первое лицо</option>
              <option>Третье лицо, всеведущий рассказчик</option>
            </select>
          </label>
          <label>
            Время повествования
            <select value={tense} onChange={(e) => setTense(e.target.value)}>
              <option>Прошедшее</option>
              <option>Настоящее</option>
            </select>
          </label>
          <label>
            Желаемый режим работы
            <select value={mode} onChange={(e) => setMode(e.target.value)}>
              <option>Сопровождаемый</option>
              <option>Ручной</option>
              <option>Автопилот</option>
            </select>
          </label>
          <p className="muted">
            Режим сохраняется как пожелание. Автоматическое принятие в этом интерфейсе пока не включено.
          </p>
        </div>
      )}
      {step === 4 && (
        <div>
          <h3>{title}</h3>
          <p className="muted">{idea || 'Идея не указана'}</p>
          <p className="muted">
            {genre || 'Жанр не указан'} · {series ? `Серия, ${books} книг` : 'Одна книга'} · {words} слов на
            книгу
          </p>
          <p className="muted">
            {pov}, {tense.toLowerCase()} время · {mode}
          </p>
        </div>
      )}
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      <div className="wizard-actions">
        {step > 0 && (
          <button type="button" className="button" onClick={() => setStep(step - 1)}>
            Назад
          </button>
        )}
        {step < 4 ? (
          <button
            type="button"
            className="button primary"
            disabled={step === 0 && !title.trim()}
            onClick={() => setStep(step + 1)}
          >
            Далее
          </button>
        ) : (
          <button type="button" className="button primary" disabled={busy} onClick={() => void finish()}>
            {busy ? 'Создание…' : 'Создать проект'}
          </button>
        )}
      </div>
    </div>
  );
}
