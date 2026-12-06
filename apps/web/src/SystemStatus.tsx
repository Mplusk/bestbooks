import { useQuery } from '@tanstack/react-query';
import { api } from './api';
type Status = {
  disk_free: number;
  disk_total: number;
  backup: {
    status?: string;
    local_status?: string;
    offsite_status?: string;
    retention_status?: string;
    metadata_status?: string;
    timestamp?: string;
  };
  backup_success?: { timestamp?: string; size_bytes?: number };
  restore_drill: {
    status?: string;
    timestamp?: string;
    tables?: number;
    projects?: number;
    revisions?: number;
    public_table_contents_verified?: boolean;
  };
};
function display(value?: string) {
  const statuses: Record<string, string> = {
    completed: 'успешно', failed: 'ошибка', pending: 'ожидается', running: 'выполняется',
    not_configured: 'не настроено', not_recorded: 'нет сведений', not_run: 'ещё не запускалась',
  };
  return value ? statuses[value] ?? 'неизвестное состояние' : 'нет сведений';
}
function displayTime(value?: string) {
  if (!value) return 'нет сведений';
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? 'некорректная дата' : date.toLocaleString('ru-RU');
}
export function SystemStatus() {
  const q = useQuery({
    queryKey: ['system-status'],
    queryFn: () => api<Status>('/system/status'),
    refetchInterval: 30000,
  });
  return (
    <div className="page">
      <div className="page-heading">
        <div>
          <div className="crumb">Мастерская / Настройки</div>
          <h1>Состояние системы</h1>
          <p>Диск и последние зарегистрированные операции с резервными копиями.</p>
        </div>
      </div>
      {q.isLoading ? (
        <p>Загрузка…</p>
      ) : q.error ? (
        <p role="alert" className="error">
          Не удалось получить состояние системы.
        </p>
      ) : (
        q.data && (
          <div className="settings-layout">
            <section className="panel">
              <h2>Хранилище контейнера</h2>
              <p>
                Свободно {(q.data.disk_free / 1024 ** 3).toFixed(1)} ГиБ из{' '}
                {(q.data.disk_total / 1024 ** 3).toFixed(1)} ГиБ
              </p>
              <p className="muted">Показана файловая система контейнера; место для резервных копий может находиться на другом диске.</p>
            </section>
            <section className="panel">
              <h2>Резервное копирование</h2>
              <p>Локальная копия: {display(q.data.backup.local_status ?? q.data.backup.status)}</p>
              <p>Копия в Restic: {display(q.data.backup.offsite_status)}</p>
              <p>Очистка локальных копий сервера: {display(q.data.backup.retention_status)}</p>
              <p>Время последнего записанного результата: {displayTime(q.data.backup.timestamp)}</p>
              <p>Последняя успешно проверенная локальная копия: {displayTime(q.data.backup_success?.timestamp)}</p>
              <p>Размер локального снимка: {typeof q.data.backup_success?.size_bytes === 'number' && q.data.backup_success.size_bytes >= 0 ? `${(q.data.backup_success.size_bytes / 1024 ** 2).toFixed(1)} МиБ` : 'нет сведений'}</p>
              {q.data.backup.metadata_status === 'failed' && <p role="alert">Дату и размер последней копии не удалось записать: сведения выше могут относиться к более старому снимку.</p>}
              <p className="muted">Данные об успешной копии записываются начиная с установки этого обновления.</p>
              <h3 className="form-title">Проверка восстановления</h3>
              <p>Состояние: {display(q.data.restore_drill.status)}</p>
              <p>Время последнего записанного результата: {displayTime(q.data.restore_drill.timestamp)}</p>
              <p>Проверено содержимое таблиц: {q.data.restore_drill.public_table_contents_verified === true ? 'да' : q.data.restore_drill.public_table_contents_verified === false ? 'нет' : 'нет сведений'}</p>
              <p className="muted">История попыток и дата предыдущего успешного восстановления не записываются.</p>
              <p className="muted">
                Задача Windows получает зашифрованные копии отдельно, когда компьютер включён и пользователь
                вошёл в систему.
              </p>
            </section>
          </div>
        )
      )}
    </div>
  );
}
