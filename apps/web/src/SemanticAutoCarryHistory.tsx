import {useQuery} from '@tanstack/react-query';
import {api} from './api';

type Attempt={id:string;book_id:string|null;chapter_title:string|null;scene_title:string|null;
  attempts:number;status:string;reason:string|null};
type Response={items:Attempt[];truncated:boolean;current_proof_checked:false;can_reuse_checks:false};
const reasons:Record<string,string>={
  source_busy:'Исходные данные или настройки были заняты. Проверьте и повторите проверку главы.',
  route_changed:'Настройки выбранных моделей или свидетельства изменились. Нужна новая проверка главы.',
  semantic_unconfirmed:'Независимое сравнение изменений не подтвердило отсутствие изменений фактов.',
  review_stale:'Проверки сцены устарели. Нужна новая проверка.',
  source_changed:'Принятая версия сцены или канон изменились. Нужна новая проверка главы.',
  facts_unconfirmed:'Не удалось подтвердить связь фактов с принятой версией. Нужна проверка фактов.',
  proof_unconfirmed:'Не удалось подтвердить все необходимые доказательства; точная причина не установлена. Нужна новая проверка главы.',
  attempt_limit:'Все три попытки были заняты или прерваны. Нужна новая проверка главы.',
};
const statuses:Record<string,string>={checking:'Проверяем',waiting:'Проверка не подтверждена',
  verified:'Проверка сохранена',blocked:'Автоматический перенос остановлен'};

export function SemanticAutoCarryHistory({projectId,bookId}:{projectId:string;bookId:string}) {
  const query=useQuery({queryKey:['semantic-auto-carry',projectId],enabled:false,retry:false,
    queryFn:()=>api<Response>(`/projects/${encodeURIComponent(projectId)}/semantic-auto-carry-attempts`)});
  const items=query.data?.items.filter(item=>item.book_id===bookId || !item.book_id) ?? [];
  return <section aria-label="Автоматические проверки соседних глав">
    <button className="button" type="button" disabled={query.isFetching} onClick={()=>void query.refetch()}>
      {query.isFetching?'Загружаем проверки…':'Показать остановки автоматических проверок'}
    </button>
    {query.error && <p role="alert">Не удалось загрузить историю. Актуальность проверок неизвестна.</p>}
    {query.data && !query.error && <>
      <p>Это история попыток; актуальность проверок здесь не подтверждается.</p>
      {!items.length && <p>Записей для этой книги нет.</p>}
      {items.map(item=><article key={item.id}>
        <strong>{item.chapter_title || 'Глава не определена'}</strong>
        {item.scene_title && <span> · изменение в сцене «{item.scene_title}»</span>}
        <p>{statuses[item.status] || 'Состояние неизвестно'} · попыток: {item.attempts} из 3</p>
        {item.reason && <p>{reasons[item.reason] || 'Точная причина не установлена. Нужна новая проверка главы.'}</p>}
      </article>)}
      {query.data.truncated && <p>Показана только часть истории проекта.</p>}
    </>}
  </section>;
}
