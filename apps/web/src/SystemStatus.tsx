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
    timestamp?: string;
  };
  restore_drill: {
    status?: string;
    timestamp?: string;
    tables?: number;
    projects?: number;
    revisions?: number;
  };
};
function display(value?: string) {
  return value ?? 'нет сведений';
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
              <h2>Хранилище</h2>
              <p>
                Свободно {(q.data.disk_free / 1024 ** 3).toFixed(1)} ГиБ из{' '}
                {(q.data.disk_total / 1024 ** 3).toFixed(1)} ГиБ
              </p>
              <p className="muted">Данные получены с сервера.</p>
            </section>
            <section className="panel">
              <h2>Резервное копирование</h2>
              <p>Локальная копия: {display(q.data.backup.local_status ?? q.data.backup.status)}</p>
              <p>Копия в Restic: {display(q.data.backup.offsite_status)}</p>
              <p>Очистка локальных копий сервера: {display(q.data.backup.retention_status)}</p>
              <p>Время последней записи: {display(q.data.backup.timestamp)}</p>
              <h3 className="form-title">Проверка восстановления</h3>
              <p>Состояние: {display(q.data.restore_drill.status)}</p>
              <p>Время: {display(q.data.restore_drill.timestamp)}</p>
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
