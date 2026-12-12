"use strict";

const byId = (id) => document.getElementById(id);
const numeric = new Intl.NumberFormat("fa-IR", { maximumFractionDigits: 2 });
const quantity = new Intl.NumberFormat("fa-IR", { maximumFractionDigits: 6 });
const percent = new Intl.NumberFormat("fa-IR", { style: "percent", maximumFractionDigits: 2 });
const clock = new Intl.DateTimeFormat("fa-IR-u-ca-gregory", {
  timeZone: "Asia/Tehran", month: "short", day: "numeric", hour: "2-digit", minute: "2-digit",
  hour12: false,
});
const reasons = {
  strategy_exit: "خروج با سیگنال",
  strategy_reversal: "تغییر جهت با سیگنال",
  stop: "حد ضرر",
  target: "هدف سود",
  margin_breach: "عبور از حد نگهداری",
  paper_session_end: "پایان جلسه",
};

function number(value) {
  if (value === null || value === undefined || value === "") return null;
  const parsed = Number(value);
  return Number.isFinite(parsed) ? parsed : null;
}

function format(value, formatter = numeric) {
  const parsed = number(value);
  return parsed === null ? "—" : formatter.format(parsed);
}

function timestamp(value) {
  return new Date(String(value).replace(" ", "T")).getTime();
}

function timeText(value) {
  const parsed = timestamp(value);
  return Number.isFinite(parsed) ? clock.format(parsed) : "—";
}

function setNumber(id, value, formatter = numeric, color = false) {
  const target = byId(id);
  const parsed = number(value);
  target.textContent = format(parsed, formatter);
  if (color) {
    target.classList.toggle("positive", parsed > 0);
    target.classList.toggle("negative", parsed < 0);
  }
}

function modeLabel(mode) {
  if (mode === "backtest") return "بک‌تست";
  if (mode === "paper") return "اجرای کاغذی";
  return "شبیه‌سازی";
}

function intervalLabel(interval) {
  if (interval?.endsWith("m")) return format(interval.slice(0, -1)) + " دقیقه";
  if (interval?.endsWith("h")) return format(interval.slice(0, -1)) + " ساعت";
  return interval;
}

function runLabel(run) {
  const leverage = run.leverage == null ? null : "اهرم " + format(run.leverage) + "×";
  return [modeLabel(run.mode), run.symbol, intervalLabel(run.interval), leverage, timeText(run.created)]
    .filter(Boolean).join(" · ");
}

async function loadJSON(url, options) {
  const response = await fetch(url, options);
  const data = await response.json();
  if (!response.ok) throw new Error(data.error ?? "request_failed");
  return data;
}

class EquityChart {
  constructor(canvas) {
    this.canvas = canvas;
    this.context = canvas.getContext("2d");
    this.points = [];
    this.bounds = null;
    this.selected = null;
    new ResizeObserver(() => this.draw()).observe(canvas);
    document.fonts.ready.then(() => this.draw());
    canvas.addEventListener("pointermove", (event) => this.move(event));
    canvas.addEventListener("pointerleave", () => this.select(null));
    canvas.addEventListener("keydown", (event) => {
      if (!this.points.length || !["ArrowLeft", "ArrowRight"].includes(event.key)) return;
      event.preventDefault();
      const current = this.selected ?? this.points.length - 1;
      const offset = event.key === "ArrowLeft" ? -1 : 1;
      this.select(Math.min(this.points.length - 1, Math.max(0, current + offset)));
    });
  }

  setRows(rows) {
    this.points = rows.flatMap((row) => {
      const time = timestamp(row.timestamp);
      const equity = number(row.equity);
      return Number.isFinite(time) && equity !== null ? [{ time, equity }] : [];
    });
    this.select(null);
  }

  select(index) {
    this.selected = index;
    const point = index == null ? this.points.at(-1) : this.points[index];
    byId("chart-value").textContent = format(point?.equity);
    byId("chart-date").textContent = point == null ? "نمونه‌ای برای نمایش وجود ندارد." : clock.format(point.time);
    this.draw();
  }

  move(event) {
    if (!this.bounds || !this.points.length) return;
    const rect = this.canvas.getBoundingClientRect();
    const { left, width, timeSpan } = this.bounds;
    const time = this.points[0].time + ((event.clientX - rect.left - left) / width) * timeSpan;
    let nearest = 0;
    for (let index = 1; index < this.points.length; index += 1) {
      if (Math.abs(this.points[index].time - time) >= Math.abs(this.points[nearest].time - time)) break;
      nearest = index;
    }
    this.select(nearest);
  }

  draw() {
    const ctx = this.context;
    const width = this.canvas.clientWidth;
    const height = this.canvas.clientHeight;
    if (!ctx || width < 100 || height < 100) return;
    const ratio = Math.min(window.devicePixelRatio || 1, 2);
    const pixelsWide = Math.round(width * ratio);
    const pixelsHigh = Math.round(height * ratio);
    if (this.canvas.width !== pixelsWide || this.canvas.height !== pixelsHigh) {
      this.canvas.width = pixelsWide;
      this.canvas.height = pixelsHigh;
    }
    ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
    ctx.clearRect(0, 0, width, height);
    if (!this.points.length) return;

    const first = this.points[0];
    const last = this.points.at(-1);
    let min = first.equity;
    let max = first.equity;
    for (const point of this.points) {
      min = Math.min(min, point.equity);
      max = Math.max(max, point.equity);
    }
    const padding = Math.max((max - min) * 0.08, 0.25);
    min -= padding;
    max += padding;
    const left = 60;
    const right = width - 18;
    const top = 14;
    const bottom = height - 33;
    const timeSpan = Math.max(last.time - first.time, 1);
    this.bounds = { left, width: right - left, timeSpan };
    const x = (time) => left + ((time - first.time) / timeSpan) * (right - left);
    const y = (equity) => bottom - ((equity - min) / (max - min)) * (bottom - top);

    ctx.font = "12px Vazirmatn, Tahoma, sans-serif";
    ctx.textBaseline = "middle";
    ctx.textAlign = "right";
    ctx.fillStyle = "#a4b5d3";
    ctx.strokeStyle = "#2c3c5a";
    ctx.lineWidth = 1;
    for (let index = 0; index < 5; index += 1) {
      const amount = min + ((max - min) * index) / 4;
      const lineY = y(amount);
      ctx.beginPath();
      ctx.moveTo(left, lineY);
      ctx.lineTo(right, lineY);
      ctx.stroke();
      ctx.fillText(numeric.format(amount), left - 7, lineY);
    }
    const dateLabels = width < 480 ? [0, 1] : [0, 0.5, 1];
    for (const fraction of dateLabels) {
      const labelTime = first.time + (last.time - first.time) * fraction;
      ctx.textAlign = fraction === 0 ? "left" : fraction === 1 ? "right" : "center";
      ctx.fillText(clock.format(labelTime), x(labelTime), bottom + 19);
    }

    const trace = () => {
      ctx.moveTo(x(first.time), y(first.equity));
      for (const point of this.points) ctx.lineTo(x(point.time), y(point.equity));
    };
    const fill = ctx.createLinearGradient(0, top, 0, bottom);
    fill.addColorStop(0, "#659ef740");
    fill.addColorStop(1, "#659ef708");
    ctx.beginPath();
    trace();
    ctx.lineTo(x(last.time), bottom);
    ctx.lineTo(x(first.time), bottom);
    ctx.closePath();
    ctx.fillStyle = fill;
    ctx.fill();

    ctx.beginPath();
    trace();
    ctx.strokeStyle = "#85b7ff";
    ctx.lineWidth = 2;
    ctx.stroke();
    if (this.selected !== null || this.points.length === 1) {
      const point = this.points[this.selected ?? 0];
      const cursorX = x(point.time);
      const cursorY = y(point.equity);
      ctx.beginPath();
      ctx.setLineDash([4, 4]);
      ctx.strokeStyle = "#9aadce";
      ctx.lineWidth = 1;
      ctx.moveTo(cursorX, top);
      ctx.lineTo(cursorX, bottom);
      ctx.stroke();
      ctx.setLineDash([]);
      ctx.beginPath();
      ctx.arc(cursorX, cursorY, 4, 0, Math.PI * 2);
      ctx.fillStyle = "#85b7ff";
      ctx.fill();
    }
  }
}

const chart = new EquityChart(byId("equity-chart"));
const picker = byId("run-picker");
const filter = byId("exit-filter");
const pageSize = 12;
let trades = [];
let page = 0;
let requestId = 0;

function showTrades() {
  const matches = filter.value ? trades.filter((trade) => trade.reason === filter.value) : trades;
  const start = page * pageSize;
  const rows = matches.slice(start, start + pageSize).map((trade) => {
    const row = document.createElement("tr");
    const cells = [
      [timeText(trade.opened_at)], [timeText(trade.closed_at)],
      [trade.side === "long" ? "لانگ" : trade.side === "short" ? "شورت" : "—"],
      [format(trade.quantity, quantity), "ltr"], [format(trade.entry), "ltr"],
      [format(trade.exit), "ltr"], [format(trade.net_pnl), "ltr", number(trade.net_pnl)],
      [reasons[trade.reason] ?? trade.reason ?? "—"],
    ];
    for (const [value, direction, signed] of cells) {
      const cell = row.insertCell();
      cell.textContent = value;
      if (direction) cell.dir = direction;
      if (signed > 0) cell.classList.add("positive");
      if (signed < 0) cell.classList.add("negative");
    }
    if (document.body.dataset.view !== "saved") {
      const jump = document.createElement("button");
      jump.type = "button";
      jump.className = "trade-jump";
      jump.textContent = cells[0][0];
      jump.setAttribute("aria-label", "نمایش معاملهٔ " + cells[0][0] + " روی نمودار");
      jump.addEventListener("click", () => marketChart.goToTime(timestamp(trade.opened_at)));
      row.cells[0].replaceChildren(jump);
    }
    if (trade.side === "long" || trade.side === "short") row.cells[2].classList.add("trade-" + trade.side);
    return row;
  });
  byId("trade-rows").replaceChildren(...rows);
  byId("no-trades").hidden = matches.length > 0;
  byId("previous-page").disabled = page === 0;
  byId("next-page").disabled = start + pageSize >= matches.length;
  const end = Math.min(start + pageSize, matches.length);
  byId("trade-count").textContent = matches.length
    ? format(start + 1) + " تا " + format(end) + " از " + format(matches.length)
    : "۰ معامله";
}

function showReport(data) {
  const { run, metrics, scenario } = data;
  if (document.body.dataset.view === "saved") {
    const strategy = run.strategy === "synthetic_crossover" ? "تقاطع میانگین آزمایشی" : run.strategy;
    byId("run-caption").textContent = [run.symbol, intervalLabel(run.interval),
      run.leverage == null ? null : "اهرم " + format(run.leverage) + "×", strategy,
    ].filter(Boolean).join(" · ");
    byId("results-window").textContent = metrics.start_balance == null ? ""
      : "سرمایهٔ آغاز این اجرای ذخیره‌شده " + format(metrics.start_balance) + " USDT";
  }

  byId("scenario").hidden = !scenario.note;
  byId("scenario-title").textContent = scenario.title ?? "";
  byId("scenario-note").textContent = scenario.note ?? "";
  setNumber("ending-equity", metrics.ending_equity);
  setNumber("net-pnl", metrics.net_pnl, numeric, true);
  setNumber("max-drawdown", metrics.max_drawdown, percent);
  setNumber("closed-trades", metrics.closed_trades);
  setNumber("price-movement", metrics.price_movement_pnl, numeric, true);
  const execution = number(metrics.execution_cost);
  const fees = number(metrics.total_fees);
  setNumber("execution-cost", execution === null ? null : -execution, numeric, true);
  setNumber("total-fees", fees === null ? null : -fees, numeric, true);
  setNumber("funding", metrics.net_funding, numeric, true);
  setNumber("max-notional", metrics.max_entry_notional);
  byId("entry-margin-row").hidden = metrics.max_entry_margin == null;
  setNumber("entry-margin", metrics.max_entry_margin);
  setNumber("margin-breaches", metrics.margin_breaches);
  byId("open-position").textContent = metrics.open_position ? "یک موقعیت باز در ارزش پایان لحاظ شده است." : "";

  trades = data.trades;
  const exitReasons = [...new Set(trades.map((trade) => trade.reason).filter(Boolean))];
  filter.replaceChildren(new Option("همهٔ علت‌ها", ""),
    ...exitReasons.map((reason) => new Option(reasons[reason] ?? reason, reason)));
  filter.disabled = exitReasons.length < 2;
  page = 0;
  showTrades();
  byId("status").hidden = true;
  byId("report").hidden = false;
  chart.setRows(data.equity);
}

async function showRun(id) {
  const currentRequest = ++requestId;
  const status = byId("status");
  status.hidden = false;
  status.textContent = "در حال خواندن نتایج…";
  byId("report").hidden = true;
  try {
    const data = await loadJSON("/api/run?id=" + encodeURIComponent(id));
    if (currentRequest !== requestId) return;
    showReport(data);
    const url = new URL(location.href);
    url.searchParams.set("run", id);
    history.replaceState(null, "", url);
  } catch {
    if (currentRequest === requestId) status.textContent = "خروجی‌های این اجرا خوانده نشدند.";
  }
}

async function startSavedRuns() {
  const status = byId("status");
  try {
    const { runs } = await loadJSON("/api/runs");
    if (!runs.length) {
      status.textContent = "اجرای تکمیل‌شده‌ای در پوشهٔ نتایج پیدا نشد.";
      return;
    }
    picker.replaceChildren(...runs.map((run) => new Option(runLabel(run), run.id)));
    const requested = new URLSearchParams(location.search).get("run");
    picker.value = runs.some((run) => run.id === requested) ? requested : runs[0].id;
    picker.disabled = false;
    await showRun(picker.value);
  } catch {
    status.textContent = "فهرست اجراها بارگذاری نشد.";
  }
}

picker.addEventListener("change", () => showRun(picker.value));
filter.addEventListener("change", () => {
  page = 0;
  showTrades();
});
byId("previous-page").addEventListener("click", () => {
  page -= 1;
  showTrades();
});
byId("next-page").addEventListener("click", () => {
  page += 1;
  showTrades();
});
