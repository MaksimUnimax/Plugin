# Как устроено хранение файлов Sellrum

Состояние кода на 13 декабря 2026 года. [Что требуется пользователю](TZ-PLUGIN-MVP-001.md).

| Где | Что уже есть |
|---|---|
| [Основная ветка](https://github.com/MaksimUnimax/Plugin/blob/bc30cb1b7ba1d56f04505ce5d7d03e9a3c07e443/seller_plugin/hub_stage.py) | Файловые операции зарегистрированы в испытательном хабе. В [прямом MCP](https://github.com/MaksimUnimax/Plugin/blob/bc30cb1b7ba1d56f04505ce5d7d03e9a3c07e443/seller_plugin/direct_mcp.py) их нет. |
| [Рабочая ветка](https://github.com/MaksimUnimax/Plugin/blob/bad1e2e7fcbeb264499deae67b55fe3d647199c6/sellrum_core/server.py) | Прямой MCP подключает [операции с файлами](https://github.com/MaksimUnimax/Plugin/blob/bad1e2e7fcbeb264499deae67b55fe3d647199c6/seller_plugin/workspace_mcp.py) и сообщает занятый и доступный объём. Этот сервер также предлагает другие команды. |
| [Хранение](https://github.com/MaksimUnimax/Plugin/blob/bad1e2e7fcbeb264499deae67b55fe3d647199c6/sellrum_core/storage.py) | Сервер связывает каждый файл с владельцем. При записи в одной транзакции проверяет расход места и отменяет изменение при превышении квоты. |
| [Настройка объёма](https://github.com/MaksimUnimax/Plugin/blob/bad1e2e7fcbeb264499deae67b55fe3d647199c6/seller_plugin/management/commands/set_workspace_quota.py) | Администратор может задать индивидуальный лимит в байтах. Для остальных аккаунтов остаётся общее значение по умолчанию. |

В проверенной версии файлы и их содержимое хранятся в базе данных. У клиента есть список именованных файлов. Смонтированного каталога операционной системы и вложенных папок в этой реализации нет.

В расход входят текущая и предыдущая версии файла, а также другие сохранённые данные аккаунта. У проверенной сборки есть отдельные ограничения на размер файла и одной передачи. Квота аккаунта не показывает максимальный размер одной загрузки.

[Проверенные операции и их результаты](acceptance/disk-mcp-2026-12-13.md)
