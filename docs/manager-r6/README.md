# SELLRUM-MGR-001 — partial manager integration, 9 December 2026

## Текущее состояние

P41 на кандидате `7316f41` подтвердил MGR-04. Валидатор принял 15 из 40 критериев, 23 требуют проверки, 2 заблокированы. ТЗ в работе. [Протокол P41](P41-LIVE-QA.md) · [Матрица P41](../acceptance/manager-r6-p41-results.tsv) · [Проверка](p41/gate-full.txt)

Предыдущий прогон P40. Валидатор на `5111fd2` подтвердил 18 из 40 критериев. 19 требуют проверки, 2 заблокированы, конфликт MGR-04 воспроизведён. [Текущая матрица](../acceptance/manager-r6-p40-results.tsv) · [Матрица P39](../acceptance/manager-r6-p39-results.tsv) · [Матрица P38](../acceptance/manager-r6-p38-results.tsv) · [Матрица P37](../acceptance/manager-r6-p37-results.tsv) · [Предыдущая матрица](../acceptance/manager-r6-p32-results.tsv) · [Протокол P40](P40-LIVE-QA.md) · [Протокол P39](P39-LIVE-QA.md) · [Протокол P38](P38-LIVE-QA.md) · [Протокол P37](P37-LIVE-QA.md) · [Протокол живого P36](P36-LIVE-QA.md) · [Протокол живого P35](P35-LIVE-QA.md) · [Протокол живого P34](P34-LIVE-QA.md) · [Протокол живого P33](P33-LIVE-QA.md) · [Протокол P32](P32-LOAD-AND-ACCEPTANCE-QA.md) · [Протокол P31](P31-MANAGER-CONTINUATION-QA.md) · [Протокол P30](P30-CURRENT-ACCEPTANCE-QA.md)

Исходный реестр сохраняет 40 критериев. На кандидате `44763e7a8c253e02eafda85be4d5a3d77789d451` подтверждены 12, заблокированы 3, остаются непроверенными 25. [Матрица](../acceptance/manager-r6-p22-results.tsv) · [Проверка](p22/gate-full.txt)

- [30-минутная нагрузка и состояние соседних стендов](P12-LOAD-QA.md)
- [Права администратора, квоты и отказ источника](P13-ADMIN-OUTAGE-QA.md)
- [Восстановление прерванной попытки и точная регрессия](P14-ATTEMPT-RECOVERY-QA.md)
- [Восстановление при автоматическом запуске изолированной копии](P15-STARTUP-RECOVERY-QA.md)
- [Сверка интерфейса, доступная кнопка темы и повтор приёмки](P18-UI-QA.md)

- [Параллельные гостевые сессии и контроль контактов](P19-GUEST-ISOLATION-QA.md)
- [Регрессия кабинета и закрытого MCP при переключении менеджера](P20-CABINET-REGRESSION-QA.md)
- [Ограниченная роль оператора поддержки и повтор приёмки](P21-SUPPORT-OPERATOR-QA.md)
- [Сравнение с Harness и исправление мобильной админки](P22-REFERENCE-COMPARISON-QA.md)

- [Живой прогон DeepSeek и исправление ответа о статусе](P23-DEEPSEEK-LIVE-QA.md)

- [Гостевые ответы о файлах, отчётах, рекламе и делегировании](P25-GUEST-REGRESSION-QA.md)

- [Повтор анализа продаж Ozon и расходов WB](P26-GUEST-ATTRIBUTION-SPEND-QA.md)

- [Сверка восьми гостевых сценариев и два дефекта ответов](P27-GUEST03-COMPLETE-REVIEW-QA.md)

- [Повтор восьми гостевых сценариев и границы данных FBS](P28-GUEST03-LIVE-QA.md)

- [Приёмка восьми гостевых сценариев GUEST-03](P29-GUEST03-LIVE-QA.md)

## Исходный этап интеграции

Base: d1b3913af19f25aa99df86ad7c3751cf066ab40c. Isolated checkout: /opt/sellrum-manager-core-r6-20261209 (Easyscript). The original 40-criterion register remains unchanged; this is a partial engineering checkpoint, not final acceptance, deployment, or provider authorization.

Implemented: shared public/member panel and isolated provider engine; independent Codex broker adapted from Harness, DeepSeek and OpenRouter adapters; source configuration, sealed credential storage, conversation ownership/adoption, attempt and usage accounting, support tickets, admin view, existing-workspace quota management, typed action proposals with separate confirmation. No customer credentials or merchant API calls are sent to the manager model. The generation flags default to disabled.

Evidence: source-provenance.json, source-sha256.json, partial-receipts.json and broker-receipt.json. Actual HTTP, Django/SQLite, Chromium and Opera in a private loopback test environment. 58/58 core observations (MGR-P2-02..07), 36/36 shell observations (UI-P1-01..03), 3/3 private broker admission/readback observations. Earlier failed attempts and correction of Decimal serialization are retained in /opt/sellrum-manager-core-evidence-01..03. Test DBs and screenshots are private, not committed. Source hashes describe the saved working files, while the original runners recorded the parent commit as baseline. These observations do not substitute for live model receipts.

Open: real source authorization and model responses, model-selected positive actions, token/cost reconciliation, full funnel/retention/export, all required localization and SEO checks, admin roles/plans, service integration under production nonroot identity, load, security/mutation and recovery/regression coverage. API and subscription live-use permissions and budget must be approved separately. Public site and deployment are not enabled by this checkpoint. No live-account changes or paid requests were performed.

Последующее состояние и квитанции: [закрытый контур и сводка отчёта](CONTINUATION-P3.md).
