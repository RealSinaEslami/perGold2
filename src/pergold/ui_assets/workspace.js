"use strict";

const query = new URLSearchParams(location.search);
const view = query.has("run") || query.get("view") === "saved" ? "saved"
  : query.get("view") === "backtest" ? "backtest" : "live";
const isLive = view === "live";
const titles = { live: "بازار زندهٔ طلا", backtest: "بک‌تست طلا", saved: "اجراهای ذخیره‌شده" };
const inputs = { stop_loss: "stop-loss", take_profit: "take-profit", leverage: "leverage", risk: "trade-risk" };
const directionLabels = { original: "فعلی", inverse: "معکوس", neural: "شبکهٔ عصبی" };
const form = byId("simulation-settings");
const historyHours = byId("history-hours");
const directionPicker = byId("signal-direction");
const feedClock = new Intl.DateTimeFormat("fa-IR", {
  timeZone: "Asia/Tehran", hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false,
});

let marketChart;
let workspace;
let anchor = query.get("end");
let datasetId;
let reportId;
let exportable;
let generation = 0;
let controller;
let timer;
let stream;
let clockTimer;
let lastQuote;
let lastSnapshot;
let displayedInterval;

const selectedInterval = () => form.elements.interval.value;

document.body.dataset.view = view;
document.title = titles[view] + " | perGold";
byId("page-title").textContent = titles[view];
byId("nav-" + view).setAttribute("aria-current", "page");

function amountWithCurrency(value, currency = "USDT") {
  return format(value) + " " + currency;
}

function showAccount(info) {
  if (!info.account) return;
  byId("account-summary").hidden = false;
  byId("account-balance").textContent = amountWithCurrency(info.account.balance, info.account.currency);
}

function refreshLinks() {
  const selected = new URLSearchParams(new FormData(form));
  if (anchor) selected.set("end", anchor);
  for (const target of ["live", "backtest"]) {
    const url = new URL("/", location.href);
    url.search = selected;
    if (target !== "live") url.searchParams.set("view", target);
    byId("nav-" + target).href = url;
    if (target === view) history.replaceState(null, "", url);
  }
}

function marketBadge(state, label) {
  const badge = byId("market-status");
  badge.dataset.state = state;
  badge.textContent = label;
}

function renderLiveClock() {
  const now = Date.now();
  const quoteIsFresh = lastQuote && now - lastQuote.receivedAt < 12_000;
  const candlesAreFresh = lastSnapshot && now - lastSnapshot.asOf < 19_000;
  if (quoteIsFresh) marketBadge("current", "جریان زنده");
  else if (candlesAreFresh) marketBadge("current", "دریافت دوره‌ای");
  else if (lastSnapshot) marketBadge("warning", "در انتظار دادهٔ تازه");
  else marketBadge("waiting", "در حال اتصال");
  const lastUpdate = quoteIsFresh ? lastQuote.receivedAt : lastSnapshot?.asOf;
  byId("market-time").textContent = Number.isFinite(lastUpdate) ? "دریافت " + feedClock.format(lastUpdate) : "";
  const bar = marketChart.candles.at(-1);
  const countdown = byId("candle-countdown");
  const showCountdown = bar && !bar.closed && displayedInterval === selectedInterval()
    && (quoteIsFresh || candlesAreFresh);
  countdown.hidden = !showCountdown;
  if (showCountdown) {
    const remaining = Math.ceil((bar.time + marketChart.duration - now) / 1000);
    if (remaining > 0) {
      countdown.textContent = "بسته‌شدن تا " + format(Math.floor(remaining / 60)) + " دقیقه و " + format(remaining % 60) + " ثانیه";
    } else {
      countdown.textContent = "در انتظار کندل تازه";
    }
  }
}

function paintLatest() {
  setNumber("last-mark", marketChart.candles.at(-1)?.close);
}

function connectMarks() {
  if (stream) return;
  stream = new EventSource("/api/mark-stream");
  stream.addEventListener("message", (event) => {
    let update;
    try { update = JSON.parse(event.data); } catch { return; }
    const quotedAt = timestamp(update.quoted_at);
    const receivedAt = timestamp(update.received_at);
    const price = number(update.price);
    if (!Number.isFinite(quotedAt) || !Number.isFinite(receivedAt) || price === null || price <= 0) return;
    lastQuote = { quotedAt, receivedAt, price };
    if (selectedInterval() === displayedInterval) {
      marketChart.applyMark(quotedAt, price);
      paintLatest();
    }
    renderLiveClock();
  });
  stream.addEventListener("error", renderLiveClock);
  clockTimer = setInterval(renderLiveClock, 1000);
}

function signalStatus(action, context = "") {
  byId("signal-action").textContent = action;
  byId("signal-action").classList.remove("positive", "negative");
  byId("signal-context").textContent = context;
  byId("signal-time").textContent = "";
  byId("signal-time").removeAttribute("datetime");
  byId("signal-levels").hidden = true;
  byId("signal-score").hidden = true;
}

function showSignal(data) {
  const { suggestion, position, issue, market_leverage_limit: cap } = data;
  byId("venue-limit").hidden = data.settings.leverage <= cap;
  byId("venue-limit").textContent = "سقف سفارش تازه در LBank اکنون " + format(cap) + "× است.";
  if (!suggestion) {
    const isStale = issue === "stale";
    signalStatus("در انتظار دادهٔ معتبر", isStale ? "کندل تازه نرسیده است."
      : "دادهٔ کندل‌های بسته یا Funding این پنجره هنوز کامل نیست.");
    return;
  }
  const targetSide = suggestion.side === "short" ? "شورت" : "لانگ";
  const isEntry = suggestion.action === "enter" || suggestion.action === "reverse";
  const score = data.model_score;
  const rejected = score && score.time === suggestion.time && score.value < score.threshold;
  const labels = {
    enter: ["پیشنهاد ورود " + targetSide, "سیگنال روی آخرین کندل بسته‌شده"],
    reverse: ["پیشنهاد تغییر جهت به " + targetSide, "خروج از موقعیت فعلی و ورود در جهت مخالف"],
    exit: ["پیشنهاد خروج", rejected ? "تقاطع مخالف و امتیاز زیر آستانهٔ ورود" : "تقاطع مخالف روی آخرین کندل بسته‌شده"],
    hold: ["نگهداری " + (position?.side === "short" ? "شورت" : "لانگ"), "موقعیت شبیه‌سازی‌شده باز است."],
    wait: ["انتظار برای ورود", rejected ? "امتیاز ستاپ زیر آستانهٔ ورود بود." : "در کندل بسته‌شدهٔ آخر، ورود تازه تأیید نشد."],
  };
  signalStatus(...labels[suggestion.action]);
  byId("signal-action").classList.toggle("positive", isEntry);
  byId("signal-action").classList.toggle("negative", suggestion.action === "exit");
  byId("signal-time").textContent = hourMinute.format(timestamp(suggestion.time));
  byId("signal-time").dateTime = suggestion.time;
  if (score) {
    byId("signal-score").hidden = false;
    byId("signal-score").textContent = "امتیاز آخرین ستاپ " + format(score.value, percent)
      + " · آستانه " + format(score.threshold, percent) + " · " + hourMinute.format(timestamp(score.time));
  }
  const levels = isEntry ? suggestion : position;
  if (levels) {
    byId("signal-levels").hidden = false;
    byId("signal-entry-label").textContent = isEntry ? "قیمت مرجع" : "ورود";
    setNumber("signal-entry", isEntry ? suggestion.reference : position.entry);
    setNumber("signal-stop", levels.stop);
    setNumber("signal-target", levels.target);
  }
}

function showMarket(data) {
  displayedInterval = data.settings.interval;
  byId("price-interval").textContent = "Mark · " + displayedInterval;
  const key = displayedInterval + "/" + (!isLive ? data.window.start + "/" + data.window.end : view);
  marketChart.setData(data, key !== datasetId);
  datasetId = key;
  if (isLive) {
    lastSnapshot = { asOf: timestamp(data.as_of) };
    if (lastQuote && Date.now() - lastQuote.receivedAt < 12_000) marketChart.applyMark(lastQuote.quotedAt, lastQuote.price);
    renderLiveClock();
    showSignal(data);
  } else {
    marketBadge("historical", "دادهٔ تاریخی");
    byId("market-time").textContent = timeText(data.window.end);
  }
  paintLatest();
}

function showComparison(data) {
  byId("strategy-comparison").hidden = !data.comparison;
  if (!data.comparison) return;
  for (const direction of Object.keys(directionLabels)) {
    const metrics = data.comparison[direction];
    const card = byId("compare-" + direction);
    const chosen = direction === data.settings.direction;
    card.hidden = !metrics;
    card.classList.toggle("is-selected", chosen);
    card.querySelector(".comparison-active").hidden = !chosen;
    if (!metrics) continue;
    const readout = byId("compare-" + direction + "-pnl");
    readout.textContent = amountWithCurrency(metrics.net_pnl);
    readout.classList.toggle("positive", number(metrics.net_pnl) > 0);
    readout.classList.toggle("negative", number(metrics.net_pnl) < 0);
    byId("compare-" + direction + "-detail").textContent = format(metrics.closed_trades)
      + " معامله · کارمزد " + amountWithCurrency(metrics.total_fees);
  }
}

function showResults(data) {
  if (!data.report) {
    byId("report").hidden = true;
    reportId = null;
    return;
  }
  const { start, end } = data.window;
  const settings = data.settings;
  const key = JSON.stringify([start, end, settings]);
  if (key !== reportId) {
    byId("results-window").textContent = timeText(start) + " تا " + timeText(end) + " به وقت تهران · "
      + format(data.report.metrics.bars) + " کندل بسته";
    byId("results-settings").textContent = [
      intervalLabel(settings.interval), directionLabels[settings.direction],
      "حد ضرر " + format(settings.stop_loss) + "٪", "حد سود " + format(settings.take_profit) + "٪",
      "اهرم " + format(settings.leverage) + "×", "ریسک " + format(settings.risk) + "٪",
    ].join(" · ");
    showReport(data.report);
    showComparison(data);
    reportId = key;
  } else {
    byId("report").hidden = false;
  }
  if (!isLive) {
    exportable = data;
    byId("download-result").disabled = false;
  }
}

async function update(version, retry = false) {
  if (version !== generation) return;
  const settings = new URLSearchParams(new FormData(form));
  if (isLive) settings.delete("hours");
  else if (anchor) settings.set("end", anchor);
  controller = new AbortController();
  const started = performance.now();
  const slow = isLive ? setTimeout(() => {
    if (version !== generation) return;
    renderLiveClock();
    signalStatus("در انتظار کندل تازه");
  }, 8000) : null;
  try {
    const data = await loadJSON("/api/" + view + "?" + settings, { signal: controller.signal });
    if (version !== generation) return;
    if (!isLive) {
      anchor = data.cutoff ?? data.window.end;
      refreshLinks();
      byId("historical-leverage").textContent = data.settings.leverage <= 100 ? ""
        : "اهرم در کل بازه ثابت است. سقف سفارش تازه در آخرهفتهٔ LBank برابر ۱۰۰× است.";
    }
    showMarket(data);
    showResults(data);
    byId("settings-status").textContent = "";
    byId("retry-data").hidden = true;
  } catch (error) {
    if (version !== generation || error.name === "AbortError") return;
    if (!isLive && !retry && error.message === "exchange_unavailable") {
      byId("settings-status").textContent = "دریافت داده از LBank دوباره امتحان می‌شود…";
      timer = setTimeout(() => update(version, true), 1200);
      return;
    }
    if (isLive) renderLiveClock();
    else marketBadge("warning", "داده بارگذاری نشد");
    byId("report").hidden = true;
    if (isLive) signalStatus("سیگنال در دسترس نیست", "دریافت داده دوباره امتحان می‌شود.");
    byId("settings-status").textContent = error.message === "invalid_settings" ? "مقدار تنظیمات یا زمان پایان بازه را بررسی کن."
      : error.message === "incomplete_market_data" ? "کندل‌ها یا سوابق Funding برای این بازه کامل نیستند."
      : error.message === "model_window" ? "بازهٔ مدل باید پس از پایان دورهٔ اعتبارسنجی آغاز شود. بازه را کوتاه‌تر یا تازه کن."
      : "پاسخ LBank دریافت نشد.";
    byId("retry-data").hidden = false;
  } finally {
    clearTimeout(slow);
    if (version === generation && isLive) {
      const delay = Math.max(1000, workspace.poll_seconds * 1000 - (performance.now() - started));
      timer = setTimeout(() => update(version), delay);
    }
  }
}

function queueUpdate(delay = 240) {
  clearTimeout(timer);
  controller?.abort();
  const version = ++generation;
  byId("report").hidden = true;
  byId("download-result").disabled = true;
  byId("retry-data").hidden = true;
  byId("direction-note").textContent = {
    original: "تقاطع صعودی برای لانگ و تقاطع نزولی برای خروج",
    inverse: "تقاطع صعودی برای شورت و تقاطع نزولی برای لانگ",
    neural: "شبکه بر اساس کندل‌های بسته‌شده به ورود معکوس امتیاز می‌دهد.",
  }[directionPicker.value];
  if (isLive) signalStatus("در حال محاسبهٔ سیگنال…");
  if (!form.checkValidity()) {
    byId("settings-status").textContent = "مقادیر را در بازهٔ مجاز وارد کن.";
    return;
  }
  refreshLinks();
  byId("settings-status").textContent = isLive ? "در حال به‌روزرسانی با تنظیمات جدید…"
    : "در حال محاسبهٔ بک‌تست…";
  timer = setTimeout(() => update(version), delay);
}

function exportResult() {
  if (byId("download-result").disabled || !exportable) return;
  const file = new Blob([JSON.stringify(exportable, null, 2)], { type: "application/json" });
  const url = URL.createObjectURL(file);
  const link = document.createElement("a");
  link.href = url;
  link.download = ["pergold", "GOLDUSDT", exportable.settings.interval, exportable.settings.direction,
    exportable.window.end.slice(0, 16).replaceAll(":", "-")].join("-") + ".json";
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

async function initialize() {
  if (view === "saved") {
    byId("saved-picker").hidden = false;
    loadJSON("/api/workspace").then(showAccount).catch(() => {});
    await startSavedRuns();
    return;
  }
  try {
    workspace = await loadJSON("/api/workspace");
    showAccount(workspace);
    byId("workspace-capital").textContent = amountWithCurrency(workspace.initial_balance);
    byId("run-caption").textContent = "LBank · قیمت Mark · تقاطع آزمایشی SMA";
    byId("fast-label").textContent = "SMA " + workspace.strategy.fast;
    byId("slow-label").textContent = "SMA " + workspace.strategy.slow;
    byId("leverage").max = workspace.max_leverage;
    for (const [parameter, id] of Object.entries(inputs)) {
      const input = byId(id);
      input.value = query.get(parameter) ?? String(Number(workspace.defaults[parameter]));
      if (!input.validity.valid) input.value = String(Number(workspace.defaults[parameter]));
    }
    historyHours.replaceChildren(...workspace.history_hours.map((hours) => new Option(
      hours < 24 ? format(hours) + " ساعت" : format(hours / 24) + " روز", hours,
    )));
    const hours = Number(query.get("hours"));
    historyHours.value = workspace.history_hours.includes(hours) ? hours : workspace.defaults.hours;
    const interval = query.get("interval");
    form.elements.interval.value = workspace.intervals.includes(interval) ? interval : workspace.defaults.interval;
    const direction = query.get("direction");
    directionPicker.value = workspace.directions.includes(direction) ? direction : workspace.defaults.direction;
    const syncDirections = () => {
      const disabled = !workspace.models[selectedInterval()];
      directionPicker.querySelector('option[value="neural"]').disabled = disabled;
      if (disabled && directionPicker.value === "neural") directionPicker.value = "original";
    };
    syncDirections();
    byId("history-settings").hidden = isLive;
    byId("backtest-controls").hidden = isLive;
    byId("signal-panel").hidden = !isLive;
    byId("signal-legend").hidden = !isLive;
    byId("results-title").textContent = isLive ? "شبیه‌سازی کندل‌های اخیر" : "نتیجهٔ بک‌تست";
    byId("workspace").hidden = false;
    byId("status").hidden = true;
    marketChart = new MarketChart(byId("price-chart"));
    form.addEventListener("input", () => queueUpdate());
    byId("intervals").addEventListener("change", () => {
      syncDirections();
      queueUpdate(0);
    });
    form.addEventListener("submit", (event) => {
      event.preventDefault();
      queueUpdate(0);
    });
    byId("refresh-history").addEventListener("click", () => {
      anchor = null;
      queueUpdate(0);
    });
    byId("retry-data").addEventListener("click", () => queueUpdate(0));
    byId("download-result").addEventListener("click", exportResult);
    if (isLive) {
      connectMarks();
      window.addEventListener("pagehide", () => {
        stream?.close();
        stream = undefined;
        clearInterval(clockTimer);
      });
      window.addEventListener("pageshow", (event) => {
        if (event.persisted) connectMarks();
      });
    }
    queueUpdate(0);
  } catch {
    byId("status").textContent = "داشبورد بازار بارگذاری نشد. سرور محلی را بررسی کن.";
  }
}

initialize();
