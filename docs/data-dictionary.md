# Данные редакции

| Группа | Содержимое |
| --- | --- |
| literature_projects / books / scenes | Проектные настройки, порядок книг и сцен, идентификаторы текущих текстов |
| literature_revisions / protected_passages | Неизменяемый текст, форматирование, происхождение и защищённые цитаты |
| literature_branches / branch_heads / canon_commits | Выбранные ревизии в ветке и история приёмки |
| literature_facts / validations / canon_change_requests | Утверждения, источники, отчёты и решения владельца |
| world_entities / events / scene_scopes | Персонажи и объекты, события в мире и рамки сцены |
| editorial_runs / events | Исходный снимок, этапы задания, срок аренды исполнителя и ход исполнения |
| provider_connections / model_catalog / routing_revisions | Зашифрованные настройки подключения, каталог и назначения моделей |
| retrieval_builds / chunks / vectors | Отдельный индекс с точными ревизиями и моделью |
| login_credentials / login_limits | Хеши одноразовых ссылок и сеансов, счётчики запросов |

Справочником точных имён столбцов, индексов и связей служат последовательные миграции в apps/api/alembic/versions.

