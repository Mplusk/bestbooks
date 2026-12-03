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
  lqe_weights?: Record<string, number>;
  lqe_thresholds?: Record<string, number>;
};

export function qualityValues(form: FormData) {
  const scores = (prefix: string) =>
    Object.fromEntries(criteria.map(([key]) => [key, Number(form.get(prefix + key))]));
  return {
    ...Object.fromEntries(limits.map(([key]) => [key, Number(form.get(key))])),
    lqe_weights: scores('weight_'),
    lqe_thresholds: scores('minimum_'),
  };
}

export function QualityFields({ values }: { values: QualityPolicy }) {
  return (
    <fieldset className="quality-policy">
      <legend>Контроль литературного качества</legend>
      <p className="muted">
        Сравниваем правку с предыдущей и исходной версиями. Небольшой рост оценки в пределах
        зоны неопределённости сам по себе не подтверждает улучшение.
      </p>
      {limits.map(([name, label, fallback]) => (
        <label key={name}>
          {label}
          <input type="number" required min={0} max={100} name={name}
            defaultValue={values[name] ?? fallback} />
        </label>
      ))}
      <p className="muted">
        Вес определяет вклад в общую оценку. Для неприменимых критериев вес перераспределяется.
        Минимум задаёт порог по каждому критерию.
      </p>
      <table>
        <thead><tr><th>Критерий</th><th>Вес</th><th>Минимум</th></tr></thead>
        <tbody>
          {criteria.map(([key, label, weight, minimum]) => (
            <tr key={key}>
              <th scope="row">{label}</th>
              <td>
                <input type="number" required min={0} max={100} name={'weight_' + key}
                  aria-label={'Вес · ' + label} defaultValue={values.lqe_weights?.[key] ?? weight} />
              </td>
              <td>
                <input type="number" required min={0} max={100} name={'minimum_' + key}
                  aria-label={'Минимум · ' + label} defaultValue={values.lqe_thresholds?.[key] ?? minimum} />
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </fieldset>
  );
}
