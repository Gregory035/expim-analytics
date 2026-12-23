(() => {
  "use strict";

  const state = {
    meta: null,
    dashboard: null,
    operations: null,
    sqlPayload: null,
    docsCache: {},
    activeTab: "overview",
    chartMode: "product",
    dateFrom: "2026-12-01",
    dateTo: "2026-12-07",
    ledgerVisible: false,
  };

  // --- Helpers ---
  const fmtMoney = (n) => `${Math.round(Number(n) || 0).toLocaleString("ru-RU")}\u00A0₽`;
  const fmtPct = (n) => `${(Number(n) || 0).toFixed(1).replace(".", ",")}%`;
  const fmtDate = (iso) => {
    if (!iso || iso.length < 10) return iso || "";
    const [, m, d] = iso.slice(0, 10).split("-");
    return `${d}.${m}`;
  };
  const fmtTimestamp = (ts) => {
    if (!ts || ts.length < 19) return ts || "";
    const [, m, d] = ts.slice(0, 10).split("-");
    return `${d}.${m} ${ts.slice(11, 19)}`;
  };
  const pluralRu = (n, forms) => {
    const abs = Math.abs(Math.trunc(n)) % 100;
    const n1 = abs % 10;
    if (abs > 10 && abs < 20) return forms[2];
    if (n1 > 1 && n1 < 5) return forms[1];
    if (n1 === 1) return forms[0];
    return forms[2];
  };
  const escapeHtml = (str) =>
    String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");

  function toast(message, type = "info") {
    const container = document.getElementById("toast-container");
    const el = document.createElement("div");
    el.className = `toast ${type}`;
    el.textContent = message;
    container.appendChild(el);
    setTimeout(() => el.remove(), 3600);
  }

  async function api(url, options = {}) {
    const res = await fetch(url, {
      headers: { "Content-Type": "application/json", ...(options.headers || {}) },
      ...options,
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      throw new Error(data.error || `Ошибка сервера (${res.status})`);
    }
    return data;
  }

  function mpBadge(code, name) {
    const cls = code === "ozon" ? "badge-ozon" : code === "wb" ? "badge-wb" : "badge-slate";
    return `<span class="badge ${cls}">${escapeHtml(name)}</span>`;
  }

  function sourceBadge(source) {
    if (source === "ozon_api") return `<span class="badge badge-ozon">Ozon API</span>`;
    if (source === "wb_api") return `<span class="badge badge-wb">WB API</span>`;
    if (source === "seed") return `<span class="badge badge-slate">Тест</span>`;
    return `<span class="badge badge-blue">Вручную</span>`;
  }

  const opTypeLabels = {
    purchase: ["Закупка", "badge-slate"],
    revenue: ["Выручка", "badge-blue"],
    cogs: ["Себестоимость FIFO", "badge-slate"],
    commission: ["Комиссия МП", "badge-amber"],
    logistics: ["Логистика", "badge-blue"],
    ads: ["Реклама", "badge-violet"],
    refund: ["Возврат", "badge-red"],
  };

  // --- Data loading ---
  async function loadMeta() {
    state.meta = await api("/api/meta");
    populateSelects();
  }

  function populateSelects() {
    const { products, marketplaces } = state.meta;
    const prodOpts = products.map((p) => `<option value="${p.id}">${escapeHtml(p.name)} (${escapeHtml(p.sku)})</option>`).join("");
    document.getElementById("receipt-product-select").innerHTML = prodOpts;
    document.getElementById("sale-product-select").innerHTML = prodOpts;
    document.getElementById("sale-marketplace-select").innerHTML = marketplaces
      .map((m) => `<option value="${m.id}">${escapeHtml(m.name)}</option>`)
      .join("");
  }

  async function refreshAll(adjustDatesToBounds = false) {
    await loadMeta();
    if (adjustDatesToBounds && state.meta?.date_bounds) {
      state.dateFrom = state.meta.date_bounds.min_date;
      state.dateTo = state.meta.date_bounds.max_date;
      syncDateInputs();
    }
    const qs = `from=${encodeURIComponent(state.dateFrom)}&to=${encodeURIComponent(state.dateTo)}`;
    const [dashboard, operations, syncLogs] = await Promise.all([
      api(`/api/dashboard?${qs}`),
      api(`/api/operations?${qs}`),
      api("/api/sync/logs"),
    ]);
    state.dashboard = dashboard;
    state.operations = operations;
    renderAll(syncLogs.logs || []);
    if (state.activeTab === "sql") {
      await loadSqlTab();
    }
  }

  function syncDateInputs() {
    document.getElementById("date-from").value = state.dateFrom;
    document.getElementById("date-to").value = state.dateTo;
    const bounds = state.meta?.date_bounds;
    document.querySelectorAll("#preset-chips .chip").forEach((chip) => {
      const p = chip.dataset.preset;
      const isMatch =
        (p === "all" && bounds && state.dateFrom === bounds.min_date && state.dateTo === bounds.max_date) ||
        (p === "05-06" && state.dateFrom === "2026-12-05" && state.dateTo === "2026-12-06") ||
        (p === "06-07" && state.dateFrom === "2026-12-06" && state.dateTo === "2026-12-07") ||
        (p === "07" && state.dateFrom === "2026-12-07" && state.dateTo === "2026-12-07");
      chip.classList.toggle("active", Boolean(isMatch));
    });
  }

  // --- Rendering ---
  function renderAll(syncLogs = []) {
    renderBalancePill();
    renderOverview();
    renderOperations();
    renderInventory();
    renderSyncLogs(syncLogs);
  }

  function renderBalancePill() {
    const b = state.dashboard.balance_check;
    const pill = document.getElementById("balance-pill");
    const text = document.getElementById("balance-pill-text");
    const ok = b.period_is_balanced && b.cumulative_is_balanced;
    pill.className = `balance-pill ${ok ? "ok" : "warn"}`;
    text.textContent = ok
      ? `Баланс сходится: ${Math.round(b.total_purchases_to_date).toLocaleString("ru-RU")} = ${Math.round(b.total_cogs_to_date).toLocaleString("ru-RU")} + ${Math.round(b.closing_stock_value).toLocaleString("ru-RU")} ₽`
      : "Расхождение в балансе партий!";
    pill.title = ok
      ? `Закупки ${fmtMoney(b.total_purchases_to_date)} = COGS FIFO ${fmtMoney(b.total_cogs_to_date)} + Остатки ${fmtMoney(b.closing_stock_value)}. Нажмите для деталей.`
      : "Проверьте партионные остатки FIFO";
  }

  function renderOverview() {
    const d = state.dashboard;
    const s = d.summary;
    const h = d.highlights;

    // Morning executive brief
    const briefParts = [
      `За <strong>${fmtDate(d.period.from)}–${fmtDate(d.period.to)}</strong> компания заработала <strong>${fmtMoney(s.net_profit)}</strong> (маржа <strong>${fmtPct(s.margin_pct)}</strong>).`,
    ];
    if (h.best_product) {
      briefParts.push(`Лидер прибыли — <strong>${escapeHtml(h.best_product)}</strong> (${fmtMoney(h.best_product_profit)}, маржа ${fmtPct(h.best_product_margin)}).`);
    }
    if (h.top_expense_label) {
      briefParts.push(`Самый высокий расход — <strong>${escapeHtml(h.top_expense_label)}</strong> (${fmtMoney(h.top_expense_amount)}, ${fmtPct(h.top_expense_share_pct)}).`);
    }
    briefParts.push(`В товарных остатках: <strong>${fmtMoney(s.stock_value)}</strong> (${s.stock_qty} шт.).`);
    document.getElementById("brief-text").innerHTML = briefParts.join(" ");

    // 5 KPI cards
    const kpis = [
      {
        metric: "revenue",
        label: "Выручка",
        value: fmtMoney(s.revenue),
        meta: `${s.sales_count} ${pluralRu(s.sales_count, ["продажа", "продажи", "продаж"])} · ${s.units_sold} шт.`,
        accent: "#027bf3",
        valClass: "",
      },
      {
        metric: "net_profit",
        label: "Чистая прибыль",
        value: fmtMoney(s.net_profit),
        meta: `Маржа ${fmtPct(s.margin_pct)} · вал. ${fmtMoney(s.gross_profit)}`,
        accent: s.net_profit >= 0 ? "#1d9a51" : "#d9382e",
        valClass: s.net_profit >= 0 ? "profit" : "negative",
      },
      {
        metric: "cogs",
        label: "Себестоимость FIFO",
        value: fmtMoney(s.cogs),
        meta: `${fmtPct(s.cogs_share_pct)} от выручки`,
        accent: "#7b8494",
        valClass: "",
      },
      {
        metric: "expenses",
        label: "Расходы МП",
        value: fmtMoney(s.total_expenses),
        meta: `${fmtPct(s.expenses_share_pct)} от выручки`,
        accent: "#e68a00",
        valClass: "",
      },
      {
        metric: "stock",
        label: "В товарных остатках",
        value: fmtMoney(s.stock_value),
        meta: `${s.stock_qty} шт. на ${fmtDate(d.period.to)}`,
        accent: "#6d4aff",
        valClass: "",
      },
    ];

    document.getElementById("kpi-grid").innerHTML = kpis
      .map(
        (k) => `
      <button class="kpi-card" data-metric="${k.metric}" style="--kpi-accent:${k.accent}">
        <div class="kpi-top">
          <span class="kpi-label">${escapeHtml(k.label)}</span>
          <span class="kpi-arrow">→</span>
        </div>
        <div class="kpi-value ${k.valClass}">${k.value}</div>
        <div class="kpi-meta">${escapeHtml(k.meta)}</div>
      </button>
    `
      )
      .join("");

    document.querySelectorAll("#kpi-grid .kpi-card").forEach((btn) => {
      btn.addEventListener("click", () => openDrilldown({ metric: btn.dataset.metric }));
    });

    renderBarChart();
    renderExpenseDonut();
    renderProductsTable();
    renderMarketplacesTable();
    renderMatrixTable();
  }

  function renderBarChart() {
    const container = document.getElementById("main-bar-chart");
    const d = state.dashboard;
    const rows =
      state.chartMode === "product"
        ? d.by_product
            .filter((p) => p.revenue > 0 || p.net_profit !== 0)
            .map((p) => ({
              label: p.name,
              revenue: p.revenue,
              cogs: p.cogs,
              expenses: p.total_expenses,
              profit: p.net_profit,
              productId: p.product_id,
            }))
        : d.daily_series.map((x) => ({
            label: fmtDate(x.date),
            revenue: x.revenue,
            cogs: x.cogs,
            expenses: x.total_expenses,
            profit: x.net_profit,
          }));

    if (!rows.length) {
      container.innerHTML = `<div class="empty-cell">За выбранный период продаж нет.</div>`;
      return;
    }

    const width = 560;
    const height = 220;
    const pad = { top: 24, right: 16, bottom: 32, left: 48 };
    const plotW = width - pad.left - pad.right;
    const plotH = height - pad.top - pad.bottom;

    const maxVal = Math.max(
      100,
      ...rows.flatMap((r) => [r.revenue, r.cogs, r.expenses, Math.max(0, r.profit)])
    );
    const niceMax = Math.ceil(maxVal / 1000) * 1000;
    const yScale = (v) => pad.top + plotH - (Math.max(0, v) / niceMax) * plotH;

    const series = [
      { key: "revenue", label: "Выручка", color: "#027bf3" },
      { key: "cogs", label: "COGS FIFO", color: "#8c93a0" },
      { key: "expenses", label: "Расходы МП", color: "#f59e0b" },
      { key: "profit", label: "Прибыль", color: "#1d9a51" },
    ];

    const ticks = 4;
    let gridLines = "";
    for (let i = 0; i <= ticks; i++) {
      const val = (niceMax / ticks) * i;
      const y = yScale(val);
      gridLines += `
        <line x1="${pad.left}" y1="${y}" x2="${width - pad.right}" y2="${y}" stroke="#e2e8f0" stroke-dasharray="${i === 0 ? "0" : "3,3"}" />
        <text x="${pad.left - 8}" y="${y + 4}" text-anchor="end" fill="#64748b" font-size="11">${Math.round(val).toLocaleString("ru-RU")}</text>
      `;
    }

    const groupW = plotW / rows.length;
    const barW = Math.min(28, (groupW - 28) / series.length);
    const innerGroupW = barW * series.length + (series.length - 1) * 5;

    let bars = "";
    rows.forEach((row, gi) => {
      const startX = pad.left + gi * groupW + (groupW - innerGroupW) / 2;
      series.forEach((s, si) => {
        const val = row[s.key];
        const x = startX + si * (barW + 5);
        const y = yScale(val);
        const h = Math.max(2, pad.top + plotH - y);
        const title = `${row.label} — ${s.label}: ${fmtMoney(val)}`;
        bars += `
          <g>
            <title>${escapeHtml(title)}</title>
            <rect x="${x}" y="${y}" width="${barW}" height="${h}" rx="4" fill="${s.color}" opacity="0.92"></rect>
            ${
              val > 0
                ? `<text x="${x + barW / 2}" y="${y - 5}" text-anchor="middle" fill="#334155" font-size="10" font-weight="600">${Math.round(val).toLocaleString("ru-RU")}</text>`
                : ""
            }
          </g>
        `;
      });
      const labelX = pad.left + gi * groupW + groupW / 2;
      bars += `<text x="${labelX}" y="${height - 10}" text-anchor="middle" fill="#0f172a" font-size="12" font-weight="600">${escapeHtml(row.label)}</text>`;
    });

    const legendHtml = series
      .map(
        (s) => `
      <span class="legend-item"><span class="legend-swatch" style="background:${s.color}"></span>${s.label}</span>
    `
      )
      .join("");

    container.innerHTML = `
      <svg viewBox="0 0 ${width} ${height}" width="100%" style="display:block;max-height:240px;">
        ${gridLines}
        ${bars}
      </svg>
      <div class="chart-legend">${legendHtml}</div>
    `;
  }

  function renderExpenseDonut() {
    const container = document.getElementById("expense-donut-chart");
    const items = state.dashboard.expenses_breakdown;
    const total = state.dashboard.summary.total_expenses;
    const colors = { commission: "#f59e0b", ads: "#6d4aff", logistics: "#027bf3" };

    if (!total) {
      container.innerHTML = `<div class="empty-cell" style="width:100%">За выбранный период расходов нет.</div>`;
      return;
    }

    const r = 68;
    const cx = 90;
    const cy = 90;
    const circ = 2 * Math.PI * r;
    let offset = 0;

    const segments = items
      .filter((it) => it.amount > 0)
      .map((it) => {
        const dash = (it.amount / total) * circ;
        const seg = `
          <circle
            cx="${cx}" cy="${cy}" r="${r}"
            fill="none"
            stroke="${colors[it.key]}"
            stroke-width="22"
            stroke-dasharray="${dash} ${circ - dash}"
            stroke-dashoffset="${-offset}"
            transform="rotate(-90 ${cx} ${cy})"
          >
            <title>${escapeHtml(it.label)}: ${fmtMoney(it.amount)} (${fmtPct(it.share_pct)})</title>
          </circle>
        `;
        offset += dash;
        return seg;
      })
      .join("");

    const legend = items
      .map(
        (it) => `
      <button class="donut-row" data-metric="${it.key}">
        <div class="donut-row-left">
          <span class="legend-swatch" style="background:${colors[it.key]};width:11px;height:11px;border-radius:3px;"></span>
          <div>
            <div class="donut-row-title">${escapeHtml(it.label)}</div>
            <div class="donut-row-sub">${fmtPct(it.share_pct)} от всех расходов</div>
          </div>
        </div>
        <div class="donut-row-amount">${fmtMoney(it.amount)}</div>
      </button>
    `
      )
      .join("");

    container.innerHTML = `
      <svg viewBox="0 0 180 180" width="180" height="180" style="flex-shrink:0">
        <circle cx="${cx}" cy="${cy}" r="${r}" fill="none" stroke="#f1f5f9" stroke-width="22" />
        ${segments}
        <text x="${cx}" y="${cy - 4}" text-anchor="middle" fill="#64748b" font-size="11" font-weight="600">ИТОГО</text>
        <text x="${cx}" y="${cy + 16}" text-anchor="middle" fill="#0f172a" font-size="18" font-weight="700">${fmtMoney(total)}</text>
      </svg>
      <div class="donut-list">${legend}</div>
    `;

    container.querySelectorAll(".donut-row").forEach((btn) => {
      btn.addEventListener("click", () => openDrilldown({ metric: btn.dataset.metric }));
    });
  }

  function renderProductsTable() {
    const tbody = document.querySelector("#table-products tbody");
    const rows = state.dashboard.by_product;
    if (!rows.length) {
      tbody.innerHTML = `<tr><td colspan="8" class="empty-cell">Нет товаров</td></tr>`;
      return;
    }
    tbody.innerHTML = rows
      .map(
        (p) => `
      <tr class="clickable-row" data-product-id="${p.product_id}">
        <td><strong>${escapeHtml(p.name)}</strong><div style="font-size:11px;color:#64748b">${escapeHtml(p.sku)}</div></td>
        <td class="num">${p.units_sold}</td>
        <td class="num">${fmtMoney(p.revenue)}</td>
        <td class="num">${fmtMoney(p.cogs)}</td>
        <td class="num">${fmtMoney(p.total_expenses)}</td>
        <td class="num ${p.net_profit >= 0 ? "val-profit" : "val-neg"}">${fmtMoney(p.net_profit)}</td>
        <td class="num">${fmtPct(p.margin_pct)}</td>
        <td class="num">${fmtMoney(p.stock_value)}<div style="font-size:11px;color:#64748b">${p.stock_qty} шт.</div></td>
      </tr>
    `
      )
      .join("");

    tbody.querySelectorAll("tr[data-product-id]").forEach((tr) => {
      tr.addEventListener("click", () =>
        openDrilldown({ metric: "product", product_id: tr.dataset.productId })
      );
    });
  }

  function renderMarketplacesTable() {
    const tbody = document.querySelector("#table-marketplaces tbody");
    const rows = state.dashboard.by_marketplace;
    tbody.innerHTML = rows
      .map(
        (m) => `
      <tr class="clickable-row" data-mp-id="${m.marketplace_id}">
        <td>${mpBadge(m.code, m.name)}</td>
        <td class="num">${m.units_sold}</td>
        <td class="num">${fmtMoney(m.revenue)}</td>
        <td class="num">${fmtMoney(m.cogs)}</td>
        <td class="num">${fmtMoney(m.total_expenses)}</td>
        <td class="num ${m.net_profit >= 0 ? "val-profit" : "val-neg"}">${fmtMoney(m.net_profit)}</td>
        <td class="num">${fmtPct(m.margin_pct)}</td>
      </tr>
    `
      )
      .join("");

    tbody.querySelectorAll("tr[data-mp-id]").forEach((tr) => {
      tr.addEventListener("click", () =>
        openDrilldown({ metric: "marketplace", marketplace_id: tr.dataset.mpId })
      );
    });
  }

  function renderMatrixTable() {
    const tbody = document.querySelector("#table-matrix tbody");
    const rows = state.dashboard.matrix;
    if (!rows.length) {
      tbody.innerHTML = `<tr><td colspan="6" class="empty-cell">За период нет продаж</td></tr>`;
      return;
    }
    tbody.innerHTML = rows
      .map(
        (r) => `
      <tr class="clickable-row" data-product-id="${r.product_id}" data-mp-id="${r.marketplace_id}">
        <td><strong>${escapeHtml(r.product_name)}</strong></td>
        <td>${mpBadge(r.marketplace_code, r.marketplace_name)}</td>
        <td class="num">${r.units_sold}</td>
        <td class="num">${fmtMoney(r.revenue)}</td>
        <td class="num ${r.net_profit >= 0 ? "val-profit" : "val-neg"}">${fmtMoney(r.net_profit)}</td>
        <td class="num">${fmtPct(r.margin_pct)}</td>
      </tr>
    `
      )
      .join("");

    tbody.querySelectorAll("tr[data-product-id]").forEach((tr) => {
      tr.addEventListener("click", () =>
        openDrilldown({
          metric: "net_profit",
          product_id: tr.dataset.productId,
          marketplace_id: tr.dataset.mpId,
        })
      );
    });
  }

  function renderOperations() {
    const ops = state.operations;

    // Sales table
    const salesBody = document.querySelector("#table-sales tbody");
    if (!ops.sales.length) {
      salesBody.innerHTML = `<tr><td colspan="12" class="empty-cell">За выбранный период продаж нет.</td></tr>`;
    } else {
      salesBody.innerHTML = ops.sales
        .map((s) => {
          const lots = (s.allocations || [])
            .map((a) => `<span class="lot-pill">${a.quantity}×${fmtMoney(a.unit_cost)} (${fmtDate(a.receipt_date)})</span>`)
            .join("");
          const revTag = s.revision > 1 ? ` <span class="badge badge-amber">rev ${s.revision}</span>` : "";
          return `
          <tr class="clickable-row" data-sale-id="${s.id}">
            <td>${fmtDate(s.sale_date)}</td>
            <td>${mpBadge(s.marketplace_code, s.marketplace_name)}</td>
            <td><strong>${escapeHtml(s.product_name)}</strong></td>
            <td class="num">${s.quantity}</td>
            <td class="num">${fmtMoney(s.unit_price)}</td>
            <td class="num">${fmtMoney(s.revenue)}</td>
            <td><div class="lot-pills">${lots}</div></td>
            <td class="num">${fmtMoney(s.cogs)}</td>
            <td class="num" title="Комиссия ${s.commission_amount} / Логистика ${s.logistics_amount} / Реклама ${s.ads_amount}">${fmtMoney(s.total_expenses)}</td>
            <td class="num ${s.net_profit >= 0 ? "val-profit" : "val-neg"}">${fmtMoney(s.net_profit)}</td>
            <td>${sourceBadge(s.source)}${revTag}</td>
            <td><button class="btn-danger-icon" data-delete-sale="${s.id}" title="Удалить продажу">✕</button></td>
          </tr>
        `;
        })
        .join("");

      salesBody.querySelectorAll("tr[data-sale-id]").forEach((tr) => {
        tr.addEventListener("click", (e) => {
          if (e.target.closest("[data-delete-sale]")) return;
          openDrilldown({ metric: "sale", sale_id: tr.dataset.saleId });
        });
      });
      salesBody.querySelectorAll("[data-delete-sale]").forEach((btn) => {
        btn.addEventListener("click", async (e) => {
          e.stopPropagation();
          if (!confirm("Удалить продажу и пересчитать FIFO?")) return;
          try {
            await api(`/api/sales/${btn.dataset.deleteSale}`, { method: "DELETE" });
            toast("Продажа удалена, FIFO пересчитан", "success");
            await refreshAll(false);
          } catch (err) {
            toast(err.message, "error");
          }
        });
      });
    }

    // Receipts table
    const recBody = document.querySelector("#table-receipts tbody");
    if (!ops.receipts.length) {
      recBody.innerHTML = `<tr><td colspan="10" class="empty-cell">За выбранный период поступлений нет.</td></tr>`;
    } else {
      recBody.innerHTML = ops.receipts
        .map(
          (r) => `
        <tr>
          <td>${fmtDate(r.receipt_date)}</td>
          <td><strong>${escapeHtml(r.product_name)}</strong></td>
          <td class="num">${r.quantity} шт.</td>
          <td class="num">${r.allocated_qty} шт.</td>
          <td class="num"><strong>${r.remaining_qty} шт.</strong></td>
          <td class="num">${fmtMoney(r.unit_cost)}</td>
          <td class="num">${fmtMoney(r.total_cost)}</td>
          <td>${escapeHtml(r.supplier_name)}</td>
          <td>${sourceBadge(r.source)}</td>
          <td><button class="btn-danger-icon" data-delete-receipt="${r.id}" title="Удалить поступление">✕</button></td>
        </tr>
      `
        )
        .join("");

      recBody.querySelectorAll("[data-delete-receipt]").forEach((btn) => {
        btn.addEventListener("click", async () => {
          if (!confirm("Удалить поступление? Если его не хватит на продажи, операция будет отклонена.")) return;
          try {
            await api(`/api/receipts/${btn.dataset.deleteReceipt}`, { method: "DELETE" });
            toast("Поступление удалено, FIFO пересчитан", "success");
            await refreshAll(false);
          } catch (err) {
            toast(err.message, "error");
          }
        });
      });
    }

    // Financial operations ledger
    const ledgerBody = document.querySelector("#table-ledger tbody");
    const ledgerRows = ops.financial_operations || [];
    ledgerBody.innerHTML = ledgerRows.length
      ? ledgerRows
          .map((f) => {
            const [label, cls] = opTypeLabels[f.op_type] || [f.op_type, "badge-slate"];
            return `
          <tr>
            <td>${fmtDate(f.operation_date)}</td>
            <td><span class="badge ${cls}">${escapeHtml(label)}</span></td>
            <td>${escapeHtml(f.description)}</td>
            <td>${f.marketplace_name ? escapeHtml(f.marketplace_name) : "—"}</td>
            <td class="num ${f.amount >= 0 ? "val-profit" : ""}">${f.amount >= 0 ? "+" : ""}${fmtMoney(f.amount)}</td>
            <td>${sourceBadge(f.source)}</td>
          </tr>
        `;
          })
          .join("")
      : `<tr><td colspan="6" class="empty-cell">Операций нет</td></tr>`;
  }

  function renderInventory() {
    const b = state.dashboard.balance_check;
    const lots = state.dashboard.inventory_lots;
    const ok = b.period_is_balanced && b.cumulative_is_balanced;

    document.getElementById("reconcile-card").innerHTML = `
      <div class="reconcile-equation">
        <div class="eq-box"><div class="eq-label">Входящий ост.</div><div class="eq-val">${fmtMoney(b.opening_stock_value)}</div></div>
        <span class="eq-op">+</span>
        <div class="eq-box"><div class="eq-label">Закупки периода</div><div class="eq-val">${fmtMoney(b.period_purchases_value)}</div></div>
        <span class="eq-op">−</span>
        <div class="eq-box"><div class="eq-label">COGS периода</div><div class="eq-val">${fmtMoney(b.period_cogs_value)}</div></div>
        <span class="eq-op">=</span>
        <div class="eq-box" style="background:${ok ? "#e8f6ee" : "#ffebe8"}">
          <div class="eq-label">Исходящий ост.</div>
          <div class="eq-val" style="color:${ok ? "#169c4d" : "#cc2929"}">${fmtMoney(b.closing_stock_value)}</div>
        </div>
      </div>
      <div>
        <span class="badge ${ok ? "badge-green" : "badge-red"}" style="font-size:12.5px;padding:6px 12px;">
          ${ok ? "✓ Контроль баланса пройден" : "⚠ Ошибка баланса"}
        </span>
      </div>
    `;

    const lotBody = document.querySelector("#table-inventory-lots tbody");
    lotBody.innerHTML = lots.length
      ? lots
          .map((l) => {
            const pct = l.received_qty > 0 ? Math.round((100 * l.sold_qty) / l.received_qty) : 0;
            return `
          <tr>
            <td><code>#${l.receipt_id}</code></td>
            <td>${fmtDate(l.receipt_date)}</td>
            <td><strong>${escapeHtml(l.product_name)}</strong></td>
            <td class="num">${fmtMoney(l.unit_cost)}</td>
            <td class="num">${l.received_qty} шт.</td>
            <td class="num">${l.sold_qty} шт.</td>
            <td class="num"><strong>${l.remaining_qty} шт.</strong></td>
            <td>
              <div class="progress-track"><div class="progress-fill" style="width:${pct}%;background:${pct === 100 ? "#b8bcc4" : "#0077ff"}"></div></div>
              <div class="progress-meta"><span>списано ${pct}%</span><span>${l.remaining_qty ? "в остатке" : "закрыта"}</span></div>
            </td>
            <td class="num"><strong>${fmtMoney(l.remaining_value)}</strong></td>
          </tr>
        `;
          })
          .join("")
      : `<tr><td colspan="9" class="empty-cell">Партий на эту дату нет</td></tr>`;

    const listBody = document.querySelector("#table-listings tbody");
    listBody.innerHTML = (state.meta?.listings || [])
      .map(
        (item) => `
      <tr>
        <td><code>${escapeHtml(item.sku)}</code></td>
        <td><strong>${escapeHtml(item.product_name)}</strong></td>
        <td>${mpBadge(item.marketplace_code, item.marketplace_name)}</td>
        <td><code>${escapeHtml(item.external_product_id)}</code></td>
        <td><code>${escapeHtml(item.external_offer_id)}</code></td>
        <td><code>${escapeHtml(item.barcode)}</code></td>
      </tr>
    `
      )
      .join("");
  }

  function renderSyncLogs(logs) {
    const tbody = document.querySelector("#table-sync-logs tbody");
    if (!logs.length) {
      tbody.innerHTML = `<tr><td colspan="7" class="empty-cell">Синхронизации ещё не запускались.</td></tr>`;
      return;
    }
    tbody.innerHTML = logs
      .map(
        (l) => `
      <tr>
        <td>${escapeHtml(fmtTimestamp(l.started_at))}</td>
        <td>${escapeHtml(l.marketplace)}</td>
        <td class="num">${l.received_count}</td>
        <td class="num val-profit">${l.inserted_count}</td>
        <td class="num" style="color:#e68a00;font-weight:500">${l.updated_count}</td>
        <td class="num">${l.skipped_count}</td>
        <td><span class="badge badge-green">OK</span></td>
      </tr>
    `
      )
      .join("");
  }

  // --- SQL & Docs Tab ---
  async function loadSqlTab() {
    if (!state.sqlPayload) {
      state.sqlPayload = await api("/api/sql");
      const selector = document.getElementById("sql-selector");
      const queryOpts = state.sqlPayload.queries
        .map((q) => `<option value="q:${escapeHtml(q.name)}">SQL-отчёт: ${escapeHtml(q.name)}</option>`)
        .join("");
      selector.innerHTML = `
        <optgroup label="Рабочие SQL-запросы отчётности (sql/reports.sql)">${queryOpts}</optgroup>
        <optgroup label="Схема БД">
          <option value="schema_sqlite">SQLite DDL (sql/schema.sql)</option>
          <option value="doc:schema_postgres.sql">PostgreSQL целевая схема (docs/schema_postgres.sql)</option>
        </optgroup>
        <optgroup label="Документация заданий №1 и №3">
          <option value="doc:architecture.md">Задание №1: Архитектура (docs/architecture.md)</option>
          <option value="doc:task3_operations.md">Задание №3: Эксплуатация и ИИ (docs/task3_operations.md)</option>
        </optgroup>
      `;
      selector.addEventListener("change", () => renderSelectedSqlDoc(selector.value));
    } else {
      state.sqlPayload = await api("/api/sql");
    }

    const countsEl = document.getElementById("table-counts");
    countsEl.innerHTML = Object.entries(state.sqlPayload.table_counts)
      .map(([tbl, cnt]) => `<span class="count-chip"><code>${escapeHtml(tbl)}</code>: <strong>${cnt}</strong></span>`)
      .join("");

    await renderSelectedSqlDoc(document.getElementById("sql-selector").value);
  }

  async function renderSelectedSqlDoc(val) {
    const viewer = document.getElementById("sql-viewer");
    if (val.startsWith("q:")) {
      const name = val.slice(2);
      const found = state.sqlPayload.queries.find((q) => q.name === name);
      viewer.textContent = found ? found.sql : "";
    } else if (val === "schema_sqlite") {
      viewer.textContent = state.sqlPayload.schema_sqlite;
    } else if (val.startsWith("doc:")) {
      const name = val.slice(4);
      try {
        if (!state.docsCache[name]) {
          const res = await api(`/api/docs/${encodeURIComponent(name)}`);
          state.docsCache[name] = res.content;
        }
        viewer.textContent = state.docsCache[name];
      } catch (err) {
        viewer.textContent = `Не удалось загрузить документ: ${err.message}`;
      }
    }
  }

  // --- Drill-down Drawer ---
  async function openDrilldown(params) {
    const qs = new URLSearchParams({
      from: state.dateFrom,
      to: state.dateTo,
      metric: params.metric || "net_profit",
    });
    if (params.product_id) qs.set("product_id", params.product_id);
    if (params.marketplace_id) qs.set("marketplace_id", params.marketplace_id);
    if (params.sale_id) qs.set("sale_id", params.sale_id);

    let data;
    try {
      data = await api(`/api/drilldown?${qs.toString()}`);
    } catch (err) {
      toast(err.message, "error");
      return;
    }
    document.getElementById("drawer-title").textContent = data.title;
    document.getElementById("drawer-subtitle").textContent = data.subtitle;

    const parts = [];
    parts.push(`
      <div class="drawer-summary-box">
        <div class="drawer-total">${fmtMoney(data.total)}${data.metric === "stock" ? ` <span style="font-size:15px;font-weight:600;color:#64748b">(${data.total_qty} шт.)</span>` : ""}</div>
        <div class="drawer-formula">${escapeHtml(data.formula)}</div>
      </div>
    `);

    if (data.sales && data.sales.length) {
      parts.push(`<div class="sub-section-title">Операции продаж (${data.sales.length})</div>`);
      for (const s of data.sales) {
        const allocLines = (s.allocations || [])
          .map(
            (a) =>
              `<div>Партия #${a.receipt_id} от ${fmtDate(a.receipt_date)}: <strong>${a.quantity} шт. × ${fmtMoney(a.unit_cost)} = ${fmtMoney(a.total_cost)}</strong></div>`
          )
          .join("");
        parts.push(`
          <div class="drill-sale-card">
            <div class="drill-sale-head">
              <div>
                <strong>${escapeHtml(s.product_name)}</strong> · ${fmtDate(s.sale_date)}
                ${s.revision > 1 ? `<span class="badge badge-amber">rev ${s.revision}</span>` : ""}
              </div>
              <div>${mpBadge(s.marketplace_code, s.marketplace_name)} ${sourceBadge(s.source)}</div>
            </div>
            <div class="drill-math">
              <div><span>Выручка (${s.quantity}×${s.unit_price})</span><strong>${fmtMoney(s.revenue)}</strong></div>
              <div><span>COGS FIFO</span><strong>−${fmtMoney(s.cogs)}</strong></div>
              <div><span>Расходы МП</span><strong>−${fmtMoney(s.total_expenses)}</strong></div>
              <div><span>Прибыль (${fmtPct(s.margin_pct)})</span><strong style="color:${s.net_profit >= 0 ? "#169c4d" : "#cc2929"}">${fmtMoney(s.net_profit)}</strong></div>
            </div>
            <div style="font-size:12px;color:#475569">
              Расходы: комиссия <strong>${fmtMoney(s.commission_amount)}</strong> · логистика <strong>${fmtMoney(s.logistics_amount)}</strong> · реклама <strong>${fmtMoney(s.ads_amount)}</strong>
            </div>
            <div class="alloc-list">
              <div style="font-weight:600;color:#334155">Списание партий FIFO:</div>
              ${allocLines || "<div>Нет списаний</div>"}
            </div>
          </div>
        `);
      }
    }

    if (data.lots && data.lots.length) {
      parts.push(`<div class="sub-section-title" style="margin-top:6px">Партионные остатки FIFO на ${fmtDate(state.dateTo)}</div>`);
      for (const l of data.lots) {
        parts.push(`
          <div class="drill-sale-card">
            <div class="drill-sale-head">
              <div><strong>Партия #${l.receipt_id} · ${escapeHtml(l.product_name)}</strong> от ${fmtDate(l.receipt_date)}</div>
              <span class="badge ${l.remaining_qty > 0 ? "badge-blue" : "badge-slate"}">
                ${l.remaining_qty > 0 ? `Остаток: ${l.remaining_qty} шт.` : "Полностью списана"}
              </span>
            </div>
            <div style="font-size:12.5px;color:#475569;font-variant-numeric:tabular-nums">
              Получено <strong>${l.received_qty} шт.</strong> × ${fmtMoney(l.unit_cost)} · Списано <strong>${l.sold_qty} шт.</strong> · В остатке: <strong>${fmtMoney(l.remaining_value)}</strong>
            </div>
          </div>
        `);
      }
    }

    if ((!data.sales || !data.sales.length) && (!data.lots || !data.lots.length)) {
      parts.push(`<div class="empty-cell">Нет операций за выбранный период.</div>`);
    }

    document.getElementById("drawer-body").innerHTML = parts.join("");
    document.getElementById("drawer-backdrop").classList.remove("hidden");
    document.getElementById("drilldown-drawer").classList.remove("hidden");
  }

  function closeDrawer() {
    document.getElementById("drawer-backdrop").classList.add("hidden");
    document.getElementById("drilldown-drawer").classList.add("hidden");
  }

  // --- Modals ---
  function openModal(id) {
    const form = document.getElementById(id === "modal-receipt" ? "form-receipt" : "form-sale");
    const errEl = document.getElementById(id === "modal-receipt" ? "receipt-error" : "sale-error");
    errEl.classList.add("hidden");
    if (id === "modal-receipt") {
      form.receipt_date.value = state.dateFrom;
      updateReceiptPreview();
    } else {
      const bounds = state.meta?.date_bounds;
      form.sale_date.value = bounds ? bounds.max_date : state.dateTo;
      updateSalePreview();
    }
    document.getElementById(id).classList.remove("hidden");
  }

  function closeModal(id) {
    document.getElementById(id).classList.add("hidden");
  }

  function updateReceiptPreview() {
    const form = document.getElementById("form-receipt");
    const qty = Number(form.quantity.value) || 0;
    const cost = Number(form.unit_cost.value) || 0;
    document.getElementById("receipt-preview").textContent = `Сумма партии: ${fmtMoney(qty * cost)} (${qty} шт. × ${fmtMoney(cost)})`;
  }

  function updateSalePreview() {
    const form = document.getElementById("form-sale");
    const qty = Number(form.quantity.value) || 0;
    const price = Number(form.unit_price.value) || 0;
    const exp =
      (Number(form.commission_amount.value) || 0) +
      (Number(form.logistics_amount.value) || 0) +
      (Number(form.ads_amount.value) || 0);
    document.getElementById("sale-preview").textContent = `Выручка: ${fmtMoney(qty * price)} · Расходы МП: ${fmtMoney(exp)} · До списания FIFO: ${fmtMoney(qty * price - exp)}`;
  }

  // --- Events ---
  function bindEvents() {
    const pageMeta = {
      overview: ["Обзор", "Управленческая сводка по продажам, расходам и остаткам"],
      operations: ["Операции", "Продажи, поступления и реестр финансовых проводок"],
      inventory: ["Остатки FIFO", "Сверка баланса партий и маппинг внешних идентификаторов"],
      sync: ["Синхронизация", "Идемпотентный импорт Ozon / Wildberries и правки задним числом"],
      sql: ["SQL и модель", "Запросы отчётности, DDL-схема и документация"],
    };

    // Tabs
    document.querySelectorAll(".nav-tab").forEach((tab) => {
      tab.addEventListener("click", async () => {
        state.activeTab = tab.dataset.tab;
        const [title, sub] = pageMeta[state.activeTab] || ["EXPIM", ""];
        document.getElementById("page-title").textContent = title;
        document.getElementById("page-sub").textContent = sub;
        document.querySelectorAll(".nav-tab").forEach((t) => {
          const active = t === tab;
          t.classList.toggle("active", active);
          t.setAttribute("aria-selected", active ? "true" : "false");
        });
        document.querySelectorAll(".tab-panel").forEach((p) => {
          p.classList.toggle("active", p.id === `tab-${state.activeTab}`);
        });
        if (state.activeTab === "sql") {
          await loadSqlTab();
        }
      });
    });

    // Date inputs
    const onDateChange = async () => {
      const df = document.getElementById("date-from").value;
      const dt = document.getElementById("date-to").value;
      if (!df || !dt) return;
      if (df > dt) {
        toast("Дата начала периода не может быть позже даты окончания", "error");
        syncDateInputs();
        return;
      }
      state.dateFrom = df;
      state.dateTo = dt;
      document.querySelectorAll("#preset-chips .chip").forEach((c) => c.classList.remove("active"));
      await refreshAll(false);
    };
    document.getElementById("date-from").addEventListener("change", onDateChange);
    document.getElementById("date-to").addEventListener("change", onDateChange);

    // Preset chips
    document.querySelectorAll("#preset-chips .chip").forEach((chip) => {
      chip.addEventListener("click", async () => {
        document.querySelectorAll("#preset-chips .chip").forEach((c) => c.classList.remove("active"));
        chip.classList.add("active");
        const p = chip.dataset.preset;
        if (p === "all") {
          state.dateFrom = state.meta.date_bounds.min_date;
          state.dateTo = state.meta.date_bounds.max_date;
        } else if (p === "05-06") {
          state.dateFrom = "2026-12-05";
          state.dateTo = "2026-12-06";
        } else if (p === "06-07") {
          state.dateFrom = "2026-12-06";
          state.dateTo = "2026-12-07";
        } else if (p === "07") {
          state.dateFrom = "2026-12-07";
          state.dateTo = "2026-12-07";
        }
        syncDateInputs();
        await refreshAll(false);
      });
    });

    // Balance pill shortcut
    document.getElementById("balance-pill").addEventListener("click", () => {
      document.querySelector('.nav-tab[data-tab="inventory"]').click();
    });

    // Chart mode toggle
    document.querySelectorAll("#chart-mode-toggle .seg-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.chartMode = btn.dataset.mode;
        document.querySelectorAll("#chart-mode-toggle .seg-btn").forEach((b) => b.classList.toggle("active", b === btn));
        renderBarChart();
      });
    });

    // Ledger toggle
    document.getElementById("btn-toggle-ledger").addEventListener("click", (e) => {
      state.ledgerVisible = !state.ledgerVisible;
      document.getElementById("ledger-container").classList.toggle("hidden", !state.ledgerVisible);
      e.target.textContent = state.ledgerVisible ? "Скрыть журнал" : "Показать журнал";
    });

    // Open modals
    document.getElementById("btn-open-receipt").addEventListener("click", () => openModal("modal-receipt"));
    document.getElementById("btn-ops-add-receipt").addEventListener("click", () => openModal("modal-receipt"));
    document.getElementById("btn-open-sale").addEventListener("click", () => openModal("modal-sale"));
    document.getElementById("btn-ops-add-sale").addEventListener("click", () => openModal("modal-sale"));

    // Close modals
    document.querySelectorAll("[data-close-modal]").forEach((btn) => {
      btn.addEventListener("click", () => closeModal(btn.dataset.closeModal));
    });
    document.querySelectorAll(".modal-backdrop").forEach((bg) => {
      bg.addEventListener("click", (e) => {
        if (e.target === bg) bg.classList.add("hidden");
      });
    });

    // Drawer close
    document.getElementById("drawer-close").addEventListener("click", closeDrawer);
    document.getElementById("drawer-backdrop").addEventListener("click", closeDrawer);
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape") {
        closeDrawer();
        closeModal("modal-receipt");
        closeModal("modal-sale");
      }
    });

    // Live previews
    document.getElementById("form-receipt").addEventListener("input", updateReceiptPreview);
    document.getElementById("form-sale").addEventListener("input", updateSalePreview);

    // Submit receipt
    document.getElementById("form-receipt").addEventListener("submit", async (e) => {
      e.preventDefault();
      const form = e.target;
      const errEl = document.getElementById("receipt-error");
      errEl.classList.add("hidden");
      const payload = {
        receipt_date: form.receipt_date.value,
        product_id: Number(form.product_id.value),
        quantity: Number(form.quantity.value),
        unit_cost: Number(form.unit_cost.value),
        supplier_name: form.supplier_name.value,
        comment: form.comment.value,
      };
      try {
        await api("/api/receipts", { method: "POST", body: JSON.stringify(payload) });
        closeModal("modal-receipt");
        if (payload.receipt_date < state.dateFrom) state.dateFrom = payload.receipt_date;
        if (payload.receipt_date > state.dateTo) state.dateTo = payload.receipt_date;
        syncDateInputs();
        toast("Поступление добавлено, FIFO и остатки пересчитаны", "success");
        await refreshAll(false);
      } catch (err) {
        errEl.textContent = err.message;
        errEl.classList.remove("hidden");
      }
    });

    // Submit sale
    document.getElementById("form-sale").addEventListener("submit", async (e) => {
      e.preventDefault();
      const form = e.target;
      const errEl = document.getElementById("sale-error");
      errEl.classList.add("hidden");
      const payload = {
        sale_date: form.sale_date.value,
        marketplace_id: Number(form.marketplace_id.value),
        product_id: Number(form.product_id.value),
        quantity: Number(form.quantity.value),
        unit_price: Number(form.unit_price.value),
        commission_amount: Number(form.commission_amount.value),
        logistics_amount: Number(form.logistics_amount.value),
        ads_amount: Number(form.ads_amount.value),
        comment: form.comment.value,
      };
      try {
        await api("/api/sales", { method: "POST", body: JSON.stringify(payload) });
        closeModal("modal-sale");
        if (payload.sale_date < state.dateFrom) state.dateFrom = payload.sale_date;
        if (payload.sale_date > state.dateTo) state.dateTo = payload.sale_date;
        syncDateInputs();
        toast("Продажа добавлена, себестоимость FIFO пересчитана", "success");
        await refreshAll(false);
      } catch (err) {
        errEl.textContent = err.message;
        errEl.classList.remove("hidden");
      }
    });

    // Reset data
    document.getElementById("btn-reset").addEventListener("click", async () => {
      if (!confirm("Сбросить базу данных к исходному набору данных EXPIM?")) return;
      try {
        await api("/api/reset", { method: "POST" });
        document.getElementById("sync-result").classList.add("hidden");
        document.querySelectorAll("#preset-chips .chip").forEach((c) => {
          c.classList.toggle("active", c.dataset.preset === "all");
        });
        toast("Исходные тестовые данные восстановлены", "success");
        await refreshAll(true);
      } catch (err) {
        toast(err.message, "error");
      }
    });

    // Simulate sync
    document.getElementById("btn-run-sync").addEventListener("click", async () => {
      try {
        const res = await api("/api/sync/simulate", { method: "POST" });
        const box = document.getElementById("sync-result");
        box.classList.remove("hidden");
        const tag = (a) => {
          if (a === "inserted") return `<span class="badge badge-green">Новая</span>`;
          if (a === "updated") return `<span class="badge badge-amber">Обновлена</span>`;
          return `<span class="badge badge-slate">Дубль</span>`;
        };
        box.innerHTML = `
          <div style="font-weight:700;font-size:13px">
            Результат импорта: получено ${res.received_count} · новых ${res.inserted_count} · обновлено ${res.updated_count} · пропущено дублей ${res.skipped_count}
          </div>
          ${res.events.map((ev) => `<div class="sync-event">${tag(ev.action)} <div><code>${escapeHtml(ev.external_id)}</code> — ${escapeHtml(ev.message)}</div></div>`).join("")}
        `;
        await refreshAll(true);
        toast("Синхронизация завершена, отчёты пересчитаны", "success");
      } catch (err) {
        toast(err.message, "error");
      }
    });

    // Copy SQL
    document.getElementById("btn-copy-sql").addEventListener("click", async () => {
      const text = document.getElementById("sql-viewer").textContent;
      try {
        await navigator.clipboard.writeText(text);
        toast("Скопировано в буфер обмена", "success");
      } catch {
        toast("Не удалось скопировать автоматически", "error");
      }
    });
  }

  // --- Boot ---
  async function init() {
    bindEvents();
    try {
      await refreshAll(true);
    } catch (err) {
      toast(`Ошибка загрузки данных: ${err.message}`, "error");
    }
  }

  init();
})();
