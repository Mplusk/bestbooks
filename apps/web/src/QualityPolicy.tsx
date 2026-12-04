import { useState } from 'react';
import { scoreExplanation } from './scoreExplanation';

export const criteria = [
  ['narrative', 'Естественность повествования', 12, 85],
  ['style', 'Авторский стиль', 12, 85],
  ['vocabulary', 'Разнообразие лексики', 7, 80],
  ['dialogue', 'Естественность диалогов', 10, 85],
  ['emotion', 'Эмоциональная глубина', 10, 85],
  ['cliches', 'Отсутствие штампов', 8, 85],
  ['plot', 'Целостность сюжета', 16, 95],
  ['characters', 'Характеры персонажей', 12, 90],
  ['originality', 'Оригинальность', 7, 85],
  ['audience', 'Соответствие аудитории', 6, 95],
] as const;

const limits = [
  ['lqe_step_percent', 'Максимум изменённых слов за одну правку, %', 15],
  ['lqe_total_percent', 'Максимум изменённых слов относительно исходника, %', 30],
  ['lqe_uncertainty', 'Зона неопределённости, баллов', 2],
  ['lqe_minimum', 'Минимальная итоговая оценка из 100', 90],
] as const;

export type QualityPolicy = Partial<Record<(typeof limits)[number][0], number>> & {
  lqe_mode?: string;
  lqe_audience?: string;
  lqe_age_rules?: Record<string, string>;
  lqe_cliches?: string;
  lqe_devices?: string;
  lqe_rules?: string;
  lqe_weights?: Record<string, number>;
  lqe_thresholds?: Record<string, number>;
};

export function qualityValues(form: FormData) {
  const scores = (prefix: string) =>
    Object.fromEntries(criteria.map(([key]) => [key, Number(form.get(prefix + key))]));
  const ageRules = Object.fromEntries(Array.from(form.entries())
    .filter(([key]) => key.startsWith('age_'))
    .map(([key, value]) => [key.slice(4), String(value)]));
  return {
    lqe_mode: String(form.get('lqe_mode') || 'standard'),
    lqe_audience: String(form.get('lqe_audience') || 'project'),
    ...(Object.keys(ageRules).length ? {lqe_age_rules: ageRules} : {}),
    lqe_cliches: String(form.get('lqe_cliches') || ''),
    lqe_devices: String(form.get('lqe_devices') || ''),
    lqe_rules: String(form.get('lqe_rules') || ''),
    ...Object.fromEntries(limits.map(([key]) => [key, Number(form.get(key))])),
    lqe_weights: scores('weight_'),
    lqe_thresholds: scores('minimum_'),
  };
}

export function QualityFields({ values }: { values: QualityPolicy }) {
  const [mode, setMode] = useState(values.lqe_mode ?? 'standard');
  const [profiles, setProfiles] = useState<Record<string, Record<string, string>>>(() => ({
    [mode]: {
      total: String(values.lqe_minimum ?? 90),
      ...Object.fromEntries(criteria.map(([key,,,minimum]) => [key, String(values.lqe_thresholds?.[key] ?? minimum)])),
    },
  }));
  const current = profiles[mode];
  function changeMode(next: string) {
    if (!profiles[next]) {
      const delta = next === 'draft' ? -10 : next === 'enhanced' ? 3 : 0;
      const thresholds = Object.fromEntries(criteria.map(([key,,,minimum]) => [
        key, String(Math.min(100, minimum + (['plot', 'characters', 'audience'].includes(key) ? Math.max(0, delta) : delta))),
      ]));
      setProfiles({...profiles, [next]: next === 'custom' ? {...current} : {total: String(90 + delta), ...thresholds}});
    }
    setMode(next);
  }
  function update(key: string, value: string) {
    setProfiles({...profiles, [mode]: {...current, [key]: value}});
  }
  return (
    <fieldset className="quality-policy">
      <legend>Контроль литературного качества</legend>
      <label>
        Профиль проверки
        <select name="lqe_mode" value={mode} onChange={e => changeMode(e.target.value)}>
          <option value="draft">Черновик</option>
          <option value="standard">Стандартная проверка</option>
          <option value="enhanced">Повышенное качество</option>
          <option value="publication">Подготовка к публикации</option>
          <option value="custom">Пользовательский профиль</option>
        </select>
      </label>
      <p className="muted">
        При смене профиля проверьте пороги ниже. Сохраняется только выбранный набор.
        {mode === 'draft' && ' Черновой режим исключает положительное заключение о готовности книги.'}
      </p>
      <label>
        Возраст читателя
        <select name="lqe_audience" defaultValue={values.lqe_audience ?? 'project'}>
          <option value="project">По описанию проекта</option>
          {Object.keys(values.lqe_age_rules ?? {}).map(age => <option key={age} value={age}>{age}</option>)}
        </select>
      </label>
      <details>
        <summary>Требования возрастных групп</summary>
        <p className="muted">Литературные ориентиры. Юридическая возрастная маркировка определяется отдельно.</p>
        {Object.entries(values.lqe_age_rules ?? {}).map(([age, text]) =>
          <label key={age}>{age}<textarea name={'age_' + age} required maxLength={1500} rows={3} defaultValue={text} /></label>
        )}
      </details>
      <details>
        <summary>Штампы, авторские приёмы и особые правила</summary>
        <label>Нежелательные выражения
          <textarea name="lqe_cliches" rows={6} maxLength={8000} defaultValue={values.lqe_cliches} />
        </label>
        <p className="muted">Каждое выражение пишите с новой строки. Совпадение требует оценки контекста.</p>
        <label>Допустимые выражения и намеренные приёмы
          <textarea name="lqe_devices" rows={4} maxLength={8000} defaultValue={values.lqe_devices} />
        </label>
        <label>Дополнительные правила автора
          <textarea name="lqe_rules" rows={4} maxLength={8000} defaultValue={values.lqe_rules} />
        </label>
      </details>
      <p className="muted">
        Сравниваем правку с предыдущей и исходной версиями. Небольшой рост оценки в пределах
        зоны неопределённости сам по себе не подтверждает улучшение.
      </p>
      {limits.map(([name, label, fallback]) => (
        <label key={name}>
          {label}
          <input type="number" required min={0} max={100} name={name}
            {...(name === 'lqe_minimum'
              ? {value: current.total, onChange: (e: React.ChangeEvent<HTMLInputElement>) => update('total', e.target.value)}
              : {defaultValue: values[name] ?? fallback})} />
        </label>
      ))}
      <p className="muted">
        {scoreExplanation} Вес определяет вклад в общую оценку. Для неприменимых критериев вес перераспределяется.
        Минимум задаёт порог по каждому критерию.
      </p>
      <table>
        <thead><tr><th>Критерий</th><th>Вес</th><th>Минимум</th></tr></thead>
        <tbody>
          {criteria.map(([key, label, weight]) => (
            <tr key={key}>
              <th scope="row">{label}</th>
              <td>
                <input type="number" required min={0} max={100} name={'weight_' + key}
                  aria-label={'Вес · ' + label} defaultValue={values.lqe_weights?.[key] ?? weight} />
              </td>
              <td>
                <input type="number" required min={0} max={100} name={'minimum_' + key}
                  aria-label={'Минимум · ' + label} value={current[key]} onChange={e => update(key,e.target.value)} />
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </fieldset>
  );
}
