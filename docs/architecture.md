# Задание №1. Архитектура и структура данных

## 1. Архитектура

Подходящая основа для поэтапного развития — **модульный монолит** с единой реляционной БД (PostgreSQL в production, SQLite в прототипе) и фоновым контуром интеграций через очередь. Микросервисы на старте дадут лишнюю сложность с распределёнными транзакциями и расхождением цифр между отчётами.

```mermaid
flowchart TB
    subgraph EXT["Внешние источники"]
        OZ["Ozon Seller / Performance API"]
        WB["Wildberries Statistics / Ads API"]
        SUP["Поставки / 1С / Excel"]
    end

    subgraph ING["Слой интеграций"]
        CON["Адаптеры OzonAdapter / WbAdapter"]
        RAW["raw_marketplace_events (JSONB staging)"]
        NORM["Нормализация ID и дедупликация"]
    end

    subgraph CORE["Доменное ядро (единая БД, 3NF)"]
        MDM["products, marketplaces, marketplace_listings"]
        INV["receipts, returns"]
        SLS["sales"]
        FIFO["fifo_allocations (sale -> receipt)"]
        LED["financial_operations (единый ledger)"]
        OUT["outbox_events"]
    end

    subgraph READ["Отчётность и UI"]
        VIEW["v_sales_pnl / daily_product_metrics"]
        API["REST API"]
        UI["Веб-интерфейс собственника"]
    end

    subgraph NEXT["Следующие модули"]
        BOT["ИИ-ассистенты (read-only API / MCP)"]
        AUTO["Автозакупка и алерты"]
        FIN["Налоги, ДДС, ОПиУ"]
    end

    OZ --> CON
    WB --> CON
    SUP --> INV
    CON --> RAW --> NORM
    NORM --> MDM
    NORM --> SLS
    NORM --> LED
    INV --> FIFO
    SLS --> FIFO
    FIFO --> LED
    CORE --> OUT
    OUT --> AUTO
    OUT --> BOT
    LED --> VIEW
    FIFO --> VIEW
    VIEW --> API --> UI
    LED --> FIN
```

## 2. Сущности и ER-диаграмма

```mermaid
erDiagram
    products ||--o{ marketplace_listings : "карточки на МП"
    marketplaces ||--o{ marketplace_listings : "площадка"
    products ||--o{ receipts : "партии закупок"
    products ||--o{ sales : "продажи"
    marketplaces ||--o{ sales : "канал"
    sales ||--o{ fifo_allocations : "списано партиями"
    receipts ||--o{ fifo_allocations : "источник FIFO"
    sales ||--o{ returns : "возвраты"
    sales ||--o{ financial_operations : "выручка / COGS / расходы"
    receipts ||--o{ financial_operations : "закупка"

    products {
        bigint id PK
        text sku UK
        text name
        text category
    }
    marketplaces {
        bigint id PK
        text code UK "ozon | wb"
        text name
    }
    marketplace_listings {
        bigint id PK
        bigint marketplace_id FK
        bigint product_id FK
        text external_product_id
        text external_offer_id
        text barcode
    }
    receipts {
        bigint id PK
        date receipt_date
        bigint product_id FK
        int quantity
        numeric unit_cost
        text supplier_name
        text source
        text external_id
    }
    sales {
        bigint id PK
        date sale_date
        bigint marketplace_id FK
        bigint product_id FK
        int quantity
        numeric unit_price
        text status
        text source
        text external_id
        int revision
    }
    fifo_allocations {
        bigint id PK
        bigint sale_id FK
        bigint receipt_id FK
        int quantity
        numeric unit_cost
        numeric total_cost "generated"
    }
    financial_operations {
        bigint id PK
        date operation_date
        text op_type "purchase|revenue|cogs|commission|logistics|ads|storage|penalty|refund"
        numeric amount
        bigint sale_id FK
        bigint receipt_id FK
        bigint marketplace_id FK
        bigint product_id FK
        int revision
    }
    returns {
        bigint id PK
        date return_date
        bigint sale_id FK
        bigint marketplace_id FK
        bigint product_id FK
        int quantity
        numeric refund_amount
        bool restockable
    }
```

Файлы схемы:
- Прототип (SQLite): [sql/schema.sql](../sql/schema.sql)
- Production (PostgreSQL 15+): [docs/schema_postgres.sql](./schema_postgres.sql)

## 3. Нормализация и связь сущностей

Схема приведена к 3NF, без дублирования расчётных и расходных полей:

1. **Единый товар и разные ID площадок.** `products` хранит внутренний SKU; `marketplace_listings` связывает его с внешними `external_product_id`, `external_offer_id` и штрихкодом на Ozon и Wildberries (`UNIQUE (marketplace_id, external_product_id)`). В `app/sync.py` входящие события сначала резолвятся через эту таблицу.
2. **Расходы только в `financial_operations`.** В таблице `sales` нет колонок `commission_amount`, `logistics_amount`, `ads_amount` — иначе появились бы два источника правды. Все начисления и удержания (`purchase`, `revenue`, `cogs`, `commission`, `logistics`, `ads`, `storage`, `penalty`, `refund`) живут в одном реестре. Новую статью расходов можно добавить без `ALTER TABLE` на `sales`.
3. **FIFO без избыточности.** Таблица `fifo_allocations` хранит только `(sale_id, receipt_id, quantity, unit_cost)` и вычисляемое поле `total_cost` (`GENERATED ALWAYS AS (quantity * unit_cost) STORED`). Поле `product_id` не дублируется, а совпадение товара в продаже и партии проверяет триггер `trg_fifo_same_product`.
4. **Глобальный хронологический пересчёт.** `recalculate_fifo()` пересобирает только `fifo_allocations` и системные строки `op_type = 'cogs'`, не затрагивая первичные записи `purchase`, `revenue` и расходы МП. При фильтрации по периоду (`06–07.12`) себестоимость берётся из глобальных аллокаций, поэтому продажа `06.12` списывается из партии `03.12` (1 000 ₽), а не из уже закрытой партии `01.12` (800 ₽).
5. **Единый слой отчётности.** Представление `v_sales_pnl` объединяет `sales`, `fifo_allocations` и свёрнутые расходы из `financial_operations`. Все запросы в `sql/reports.sql` читают из него без копипасты CTE.

Контрольный инвариант, проверяемый в отчётах и тестах:
`Входящий остаток + Закупки периода − COGS периода = Исходящий остаток`.

## 4. Интеграция с API Ozon и Wildberries

1. **Адаптеры и staging.** Отдельные `OzonAdapter` и `WbAdapter` отвечают за авторизацию, пагинацию, лимиты запросов и сохранение исходных ответов в `raw_marketplace_events` (`JSONB` + `payload_hash`).
2. **Дедупликация.** `UNIQUE (source, external_id)` на `sales`/`receipts` и `UNIQUE (source, external_id, op_type)` (в prod с `revision`) на `financial_operations` защищают от повторной загрузки.
3. **Обновления задним числом.** Воркер перечитывает скользящее окно (7–14 дней + еженедельные финансовые отчёты). При изменении суммы или состава строки в открытом периоде обновляется запись с инкрементом `revision`, в закрытом периоде добавляется сторнирующая проводка (`supersedes_id`).
4. **Контроль полноты.** Сравнение итогов (количество операций, сумма продаж, сумма удержаний) с финотчётом кабинета МП + контроль пропусков по датам и алерт при расхождении.

## 5. Подключение новых модулей без переработки ядра

| Модуль | Точка подключения |
|---|---|
| Закупки и автозаказ | Читает остатки из `receipts`/`fifo_allocations` и скорость продаж из `sales`; при приёмке пишет в `receipts` и `financial_operations`. |
| Возвраты, брак, хранение, штрафы | Таблица `returns` уже в схеме; удержания без привязки к продаже пишутся в `financial_operations` с нужным `op_type`. |
| Налоги, ДДС, ОПиУ | Новые `op_type` (`tax`, `opex`) в `financial_operations` + справочник статей и разделение `accrual_date` / `cash_date`. |
| Автоматизации и уведомления | Подписка на `outbox_events` (`sale.imported`, `stock.low`, `margin.dropped`, `sync.failed`). |
| ИИ-ассистенты | Read-only доступ к `v_sales_pnl` и витринам `daily_product_metrics` через API/MCP без записи в первичные таблицы. |

## 6. Обоснование стека прототипа

- **Python stdlib + SQLite + чистый HTML/CSS/SVG.** Прототип запускается одной командой (`python3 server.py`) без `pip install`, `npm install` и внешних CDN.
- **SQLite сейчас → PostgreSQL в production.** Запросы написаны на стандартном SQL (CTE, `GROUP BY`, `GENERATED` столбцы, `UNIQUE`, `CHECK`). При миграции меняются типы (`NUMERIC(14,2)`, `BIGSERIAL`, `JSONB`) и драйвер.
- **Атомарная защита остатков.** Продажа с нехваткой товара или удаление партии, на которой завязаны продажи, откатывает транзакцию целиком.
