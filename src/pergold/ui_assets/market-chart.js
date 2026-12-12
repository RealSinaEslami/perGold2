"use strict";

const minute = 60_000;
const hourMinute = new Intl.DateTimeFormat("fa-IR", {
  timeZone: "Asia/Tehran", hour: "2-digit", minute: "2-digit", hour12: false,
});
const axisDay = new Intl.DateTimeFormat("fa-IR-u-ca-gregory", {
  timeZone: "Asia/Tehran", month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit", hour12: false,
});

function priceCandles(rows, strategy) {
  const candles = [];
  const sums = [0];
  for (const row of rows) {
    const time = timestamp(row.t);
    const [open, high, low, close] = [row.o, row.h, row.l, row.c].map(number);
    if (!Number.isFinite(time) || [open, high, low, close].includes(null)) continue;
    sums.push(sums.at(-1) + close);
    const count = sums.length - 1;
    const average = (size) => count >= size ? (sums[count] - sums[count - size]) / size : null;
    candles.push({
      time, open, high, low, close, closed: row.closed,
      fast: average(strategy.fast), slow: average(strategy.slow),
    });
  }
  return candles;
}

function priceMarkers(trades, position, suggestion) {
  const marks = [];
  const add = (kind, when, price, label, reference) => {
    const time = timestamp(when);
    const value = number(price);
    if (Number.isFinite(time) && value !== null) marks.push({ kind, time, value, label, reference: number(reference) });
  };
  for (const trade of trades) {
    add("entry", trade.opened_at, trade.entry, trade.side === "short" ? "ورود شورت" : "ورود لانگ", trade.entry_reference);
    add("exit", trade.closed_at, trade.exit, reasons[trade.reason] ?? "خروج", trade.exit_reference);
  }
  if (position) add("entry", position.opened_at, position.entry, "ورود به موقعیت باز", position.entry_reference);
  if (["enter", "exit", "reverse"].includes(suggestion?.action)) {
    add("signal", suggestion.time, suggestion.reference,
      suggestion.action === "exit" ? "سیگنال خروج" : suggestion.side === "short" ? "سیگنال شورت" : "سیگنال لانگ");
  }
  return marks;
}

class MarketChart {
  constructor(canvas) {
    this.canvas = canvas;
    this.ctx = canvas.getContext("2d");
    this.candles = [];
    this.base = [];
    this.previews = [];
    this.duration = minute;
    this.markers = [];
    this.end = null;
    this.selected = null;
    this.bounds = null;
    this.range = byId("price-range");
    this.earlier = byId("earlier-prices");
    this.later = byId("later-prices");
    this.latest = byId("latest-prices");
    this.latestTrade = byId("latest-trade");
    this.cursor = byId("price-cursor");
    new ResizeObserver(() => this.draw()).observe(canvas);
    document.fonts.ready.then(() => this.draw());
    this.range.addEventListener("change", () => this.setView(this.end));
    this.earlier.addEventListener("click", () => this.shift(-1));
    this.later.addEventListener("click", () => this.shift(1));
    this.latest.addEventListener("click", () => this.setView(null));
    this.latestTrade.addEventListener("click", () => {
      const entry = this.markers.filter((mark) => mark.kind === "entry").at(-1);
      if (entry) this.goToTime(entry.time);
    });
    canvas.addEventListener("pointermove", (event) => this.pointer(event));
    canvas.addEventListener("pointerdown", (event) => this.pointer(event));
    canvas.addEventListener("pointerleave", (event) => {
      if (event.pointerType === "mouse") this.select(null);
    });
    canvas.addEventListener("keydown", (event) => {
      if (!this.bounds || !["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) return;
      event.preventDefault();
      const { start, end } = this.bounds;
      const offset = event.key === "ArrowLeft" ? -1 : 1;
      const index = event.key === "Home" ? start : event.key === "End" ? end - 1
        : (this.selected ?? end - 1) + offset;
      this.select(Math.min(end - 1, Math.max(start, index)));
    });
  }

  setData(data, reset) {
    const visibleTime = this.end === null ? null : this.candles[this.end - 1]?.time;
    const selectedTime = this.candles[this.selected]?.time;
    const duration = Number.parseInt(data.settings.interval, 10) * minute;
    if (this.duration !== duration) this.previews = [];
    this.duration = duration;
    this.snapshotAt = timestamp(data.as_of);
    this.strategy = data.strategy;
    this.base = priceCandles(data.candles, data.strategy);
    this.candles = this.withPreview();
    this.markers = priceMarkers(data.report?.trades ?? [], data.position, data.suggestion);
    this.latestTrade.disabled = !this.markers.some((mark) => mark.kind === "entry");
    this.position = data.position;
    if (reset) {
      this.end = null;
      this.selected = null;
    } else {
      const visibleIndex = this.candles.findIndex((candle) => candle.time === visibleTime);
      if (visibleTime !== null) this.end = visibleIndex + 1;
      const selectedIndex = this.candles.findIndex((candle) => candle.time === selectedTime);
      this.selected = selectedIndex < 0 ? null : selectedIndex;
    }
    this.draw();
    this.readout();
  }

  applyMark(quotedAt, price) {
    if (!this.base.length || !Number.isFinite(quotedAt) || price === null || price <= 0) return;
    const at = Math.floor(quotedAt / this.duration) * this.duration;
    const last = this.base.at(-1);
    if (at < last.time || at > last.time + this.duration || (at === last.time && last.closed)) return;
    const preview = this.previews.at(-1);
    if (preview && quotedAt < preview.quotedAt) return;
    if (preview?.time !== at) {
      this.previews.push({ time: at, open: price, high: price, low: price, close: price, closed: false, quotedAt });
      if (this.previews.length > 2) this.previews.shift();
    } else {
      if (preview.close === price && preview.quotedAt === quotedAt) return;
      preview.high = Math.max(price, preview.high);
      preview.low = Math.min(price, preview.low);
      preview.close = price;
      preview.quotedAt = quotedAt;
    }
    this.candles = this.withPreview();
    this.draw();
    this.readout();
  }

  withPreview() {
    if (!this.previews.length) return this.base;
    const candles = [...this.base];
    for (const preview of this.previews) {
      const last = candles.at(-1);
      if (!last || preview.time < last.time || preview.time > last.time + this.duration) continue;
      const same = preview.time === last.time;
      if (same && last.closed) continue;
      const candle = same ? {
        ...last,
        high: Math.max(last.high, preview.high),
        low: Math.min(last.low, preview.low),
        close: preview.quotedAt >= this.snapshotAt ? preview.close : last.close,
      } : { ...preview };
      if (same) candles.pop();
      for (const [field, size] of [["fast", this.strategy.fast], ["slow", this.strategy.slow]]) {
        const trail = candles.slice(Math.max(0, candles.length - size + 1));
        candle[field] = trail.length + 1 === size
          ? (trail.reduce((summary, bar) => summary + bar.close, 0) + candle.close) / size : null;
      }
      candles.push(candle);
    }
    return candles;
  }

  setView(end) {
    this.end = end;
    this.select(null);
  }

  shift(direction) {
    const end = (this.bounds?.end ?? this.candles.length) + direction * Number(this.range.value);
    this.setView(end >= this.candles.length ? null : end);
  }

  goToTime(time) {
    const index = this.candles.findIndex((candle) => candle.time === time);
    if (index < 0) return;
    const end = index + Math.ceil(Number(this.range.value) / 2);
    this.end = end < this.candles.length ? end : null;
    this.select(index);
    this.canvas.focus({ preventScroll: true });
    this.canvas.scrollIntoView({ block: "center" });
  }

  pointer(event) {
    if (!this.bounds) return;
    const { left, spacing, start, end } = this.bounds;
    const x = event.clientX - this.canvas.getBoundingClientRect().left;
    const time = this.candles[start].time + Math.floor((x - left) / spacing) * this.duration;
    let nearest = start;
    for (let index = start + 1; index < end; index += 1) {
      if (Math.abs(this.candles[index].time - time) >= Math.abs(this.candles[nearest].time - time)) break;
      nearest = index;
    }
    this.select(nearest);
  }

  select(index) {
    this.selected = index;
    this.draw();
    this.readout();
  }

  readout() {
    const point = this.candles[this.selected ?? (this.bounds?.end ?? this.candles.length) - 1];
    if (!point) {
      this.cursor.textContent = "برای مرور قیمت، یک کندل را انتخاب کن.";
      return;
    }
    const marks = this.markers.filter((mark) => mark.time === point.time)
      .map((mark) => mark.label + " " + format(mark.value));
    this.cursor.textContent = [
      clock.format(point.time),
      !point.closed ? "در حال تشکیل" : null,
      "باز " + format(point.open), "بالا " + format(point.high),
      "پایین " + format(point.low), "بسته " + format(point.close), ...marks,
    ].filter(Boolean).join(" · ");
  }

  draw() {
    const { ctx, canvas, candles } = this;
    const width = canvas.clientWidth;
    const height = canvas.clientHeight;
    if (!ctx || width < 100 || height < 100) return;
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    if (canvas.width !== Math.round(width * dpr) || canvas.height !== Math.round(height * dpr)) {
      canvas.width = Math.round(width * dpr);
      canvas.height = Math.round(height * dpr);
    }
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, width, height);
    const span = Math.min(Number(this.range.value), candles.length);
    this.earlier.disabled = this.later.disabled = this.latest.disabled = !span;
    if (!span) {
      this.bounds = null;
      return;
    }
    const end = Math.min(candles.length, Math.max(span, this.end ?? candles.length));
    const start = end - span;
    const visible = candles.slice(start, end);
    const first = visible[0].time;
    const last = visible.at(-1).time;
    const intervalCount = Math.max(1, (last - first) / this.duration + 1);
    const left = 9;
    const right = width - 66;
    const top = 14;
    const bottom = height - 23;
    const spacing = (right - left) / intervalCount;
    this.bounds = { start, end, left, spacing };
    this.earlier.disabled = start === 0;
    this.later.disabled = this.latest.disabled = end === candles.length;
    const marks = this.markers.filter((mark) => mark.time >= first && mark.time <= last + this.duration);
    const lows = visible.map((bar) => bar.low);
    const highs = visible.map((bar) => bar.high);
    const min = Math.min(...lows, ...marks.map((mark) => mark.value));
    const max = Math.max(...highs, ...marks.map((mark) => mark.value));
    const pad = Math.max((max - min) * .1, .05);
    const y = (price) => bottom - (price - min + pad) / (max - min + 2 * pad) * (bottom - top);
    const x = (time) => left + ((time - first) / this.duration + .5) * spacing;

    ctx.font = "11px Vazirmatn, Tahoma, sans-serif";
    ctx.textBaseline = "middle";
    ctx.textAlign = "left";
    ctx.fillStyle = "#a5b7d7";
    ctx.strokeStyle = "#253756";
    ctx.lineWidth = 1;
    for (let index = 0; index < 5; index += 1) {
      const value = min - pad + (max - min + 2 * pad) * index / 4;
      const lineY = y(value);
      ctx.beginPath();
      ctx.moveTo(left, lineY);
      ctx.lineTo(right, lineY);
      ctx.stroke();
      ctx.fillText(format(value), right + 6, lineY);
    }
    const ticks = width < 470 ? 3 : 5;
    const timeAxis = last - first >= 23 * 60 * minute ? axisDay : hourMinute;
    for (let index = 0; index < ticks; index += 1) {
      const bar = visible[Math.round((span - 1) * index / (ticks - 1))];
      const tickX = x(bar.time);
      ctx.beginPath();
      ctx.moveTo(tickX, top);
      ctx.lineTo(tickX, bottom);
      ctx.stroke();
      ctx.textAlign = index === 0 ? "left" : index === ticks - 1 ? "right" : "center";
      ctx.fillText(timeAxis.format(bar.time), tickX, bottom + 12);
    }

    ctx.save();
    ctx.beginPath();
    ctx.rect(left, top - 8, right - left + 1, bottom - top + 16);
    ctx.clip();
    const candleWidth = Math.max(1, Math.min(7, spacing * .67));
    for (const bar of visible) {
      const candleX = x(bar.time);
      const upper = y(Math.max(bar.open, bar.close));
      const lower = y(Math.min(bar.open, bar.close));
      ctx.strokeStyle = ctx.fillStyle = bar.close >= bar.open ? "#7cbaff" : "#f08ea3";
      ctx.globalAlpha = bar.closed ? .84 : 1;
      ctx.beginPath();
      ctx.moveTo(candleX, y(bar.high));
      ctx.lineTo(candleX, y(bar.low));
      ctx.stroke();
      ctx.fillRect(candleX - candleWidth / 2, upper, candleWidth, Math.max(1, lower - upper));
    }
    ctx.globalAlpha = 1;
    for (const [field, color] of [["fast", "#a3c6ff"], ["slow", "#bd9cf9"]]) {
      ctx.beginPath();
      ctx.strokeStyle = color;
      for (const bar of visible) {
        if (bar[field] !== null) ctx.lineTo(x(bar.time), y(bar[field]));
      }
      ctx.stroke();
    }
    if (this.position && end === candles.length) {
      ctx.setLineDash([4, 4]);
      for (const [field, color] of [["stop", "#f08ea3"], ["target", "#7cbaff"]]) {
        const price = number(this.position[field]);
        if (price === null || price < min - pad || price > max + pad) continue;
        ctx.strokeStyle = color;
        ctx.beginPath();
        ctx.moveTo(left, y(price));
        ctx.lineTo(right, y(price));
        ctx.stroke();
      }
      ctx.setLineDash([]);
    }
    for (const mark of marks) {
      const markX = Math.min(right - 6, Math.max(left + 6, x(mark.time) - spacing / 2));
      if (mark.reference !== null && Math.abs(y(mark.reference) - y(mark.value)) > 8) {
        ctx.beginPath();
        ctx.strokeStyle = "#788eae";
        ctx.setLineDash([2, 3]);
        ctx.moveTo(markX, y(mark.reference));
        ctx.lineTo(markX, y(mark.value));
        ctx.stroke();
        ctx.setLineDash([]);
      }
      this.drawMarker(mark, markX, y(mark.value));
    }
    if (end === candles.length && !visible.at(-1).closed) {
      const spotY = y(visible.at(-1).close);
      ctx.strokeStyle = "#7cbaff";
      ctx.setLineDash([3, 4]);
      ctx.beginPath();
      ctx.moveTo(left, spotY);
      ctx.lineTo(right, spotY);
      ctx.stroke();
      ctx.setLineDash([]);
    }
    const selected = this.candles[this.selected];
    if (selected && this.selected >= start && this.selected < end) {
      const cursorX = x(selected.time);
      ctx.strokeStyle = "#bcd0ed";
      ctx.setLineDash([4, 4]);
      ctx.beginPath();
      ctx.moveTo(cursorX, top);
      ctx.lineTo(cursorX, bottom);
      ctx.stroke();
    }
    ctx.restore();
  }

  drawMarker(mark, x, y) {
    const { ctx } = this;
    ctx.beginPath();
    if (mark.kind === "signal") {
      ctx.moveTo(x, y - 6);
      ctx.lineTo(x + 6, y);
      ctx.lineTo(x, y + 6);
      ctx.lineTo(x - 6, y);
      ctx.fillStyle = "#d0a6ff";
    } else {
      const edge = y + (mark.kind === "entry" ? 8 : -8);
      ctx.moveTo(x, y);
      ctx.lineTo(x - 5, edge);
      ctx.lineTo(x + 5, edge);
      ctx.fillStyle = mark.kind === "entry" ? "#8eccff" : "#ffa3b2";
    }
    ctx.closePath();
    ctx.fill();
    ctx.strokeStyle = "#0c172e";
    ctx.stroke();
  }
}
