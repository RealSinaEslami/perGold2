# پژوهش و شبیه‌سازی استراتژی‌های طلای پورصمدی

پروژهٔ Python برای ثبت شواهد، دریافت دادهٔ عمومی LBank، بک‌تست و معاملات کاغذی. چهار مشخصات پژوهشیِ SP2L، Pro BTB، MicroMAP و تحلیل زمانی در [گزارش فارسی](research/REPORT.fa.md) و [دفتر شواهد](research/evidence.csv) قابل پیگیری‌اند. نقشهٔ ۱۱ پنجرهٔ طلا و الگوی اولویت‌بندی زمان در CLI اجرا می‌شوند. استراتژی فعال پیکربندی نمونه، یک تقاطع میانگین ساختگی برای آزمون موتور است.

## نصب و اجرای آفلاین

در ریشهٔ پروژه روی Windows و Python 3.10 اجرا کنید.

```powershell
py -3.10 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m pergold research
.\.venv\Scripts\python.exe -m pergold backtest --config config.yaml
.\.venv\Scripts\python.exe -m pergold paper --config config.yaml
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe -m ruff check
```

`config.yaml` با سرمایهٔ ۱٬۰۰۰ USDT روی ۴۰ کندل ساختگی در `tests/fixtures/` اجرا می‌شود. `paper` در حالت پیش‌فرض همان فایل را بازپخش می‌کند. مسیر فایل‌ها نسبت به محل پیکربندی است. هر اجرا پوشه‌ای مستقل در `runs/` می‌سازد و مسیرش را چاپ می‌کند. نسخه‌های وابستگی‌های نصب‌شده برای Windows و Python 3.10 در `requirements-lock.txt` قفل شده‌اند.

| فایل اجرا | محتوا |
|---|---|
| `run.json` | پیکربندی مؤثر، SHA-256 ورودی‌ها و کد، نسخهٔ Python و بسته‌ها |
| `events.jsonl` | سیگنال، دلیل رد یا لغو، گپ، ورود، خروج، Funding و شناسهٔ شاهد |
| `trades.csv` | مبلغ مجازی معامله، قیمت‌ها، هزینه، دلیل خروج و سود یا زیان بسته‌شده |
| `equity.csv` و `metrics.json` | منحنی موجودی و ارزش موقعیت باز، افت سرمایه، Sharpe، Profit Factor و سایر معیارها |

گزینهٔ `research --schema manifest` شِمای JSON منابع را چاپ می‌کند. مدل‌های `specs` و `evidence` نیز به همین شکل قابل دریافت‌اند. انتخاب یک استراتژی ناقص با دلیل فارسی و کد خروج ۲ پایان می‌یابد.

## دادهٔ عمومی LBank

```powershell
.\.venv\Scripts\python.exe -m pergold market symbols --market spot --golds
.\.venv\Scripts\python.exe -m pergold market symbols --market linear --golds
.\.venv\Scripts\python.exe -m pergold market kline --market linear --symbol GOLDUSDT --basis mark --interval 1m --limit 120
.\.venv\Scripts\python.exe -m pergold market depth --symbol xaut_usdt
.\.venv\Scripts\python.exe -m pergold market trades --symbol xaut_usdt
.\.venv\Scripts\python.exe -m pergold market tickers --market linear --symbol GOLDUSDT
.\.venv\Scripts\python.exe -m pergold market-ws --symbol xaut_usdt --topics kline trade depth --messages 12
```

برای کندل تاریخی، `--start` و `--end` را به صورت ISO 8601 با افست زمانی وارد کنید. بازه از ابتدا شامل و از انتها باز است. صفحه‌بندی REST پاسخ هر درخواست را با بدنهٔ خام و هش در CSV جداگانه ذخیره می‌کند. این مسیر برای بازه‌های با طول ثابت از ۱ دقیقه تا ۱ هفته و قیمت `last` در اسپات و `mark` یا `index` در فیوچرز است. نمونهٔ معاملات اسپات ممکن است شناسهٔ معاملهٔ خالی داشته باشد. آن ردیف‌ها حفظ می‌شوند. نرخ درخواست، بسته‌شدن کندل و گپ‌های بین ردیف‌ها کنترل می‌شوند. [مستندات دادهٔ بازار LBank V3](https://www.lbank.com/apidocs/api-reference/market-data/)

در CSV ورودی، `open_time,open,high,low,close,volume` اجباری‌اند. `close_time` و `available_at` اختیاری‌اند و در حالت پیش‌فرض با زمان بازشدن و طول کندل تعیین می‌شوند. فایل خروجی خود پروژه هویت نماد، بازار، اساس قیمت و تایم‌فریم را دارد. `XAUUSD` مرجع را می‌توان از CSV مستقل با `market: reference` و `price_basis: reference` خواند.

برای Paper با دادهٔ جاری، یک کپی از تنظیمات با نماد و مشخصات بازار واقعی بسازید و `paper --config ... --source rest` یا `--source ws` را صدا بزنید. REST اولین مجموعهٔ کندل‌های بسته را برای گرم‌کردن استفاده می‌کند. در WS می‌توان از CSV هم‌ساز و پیوسته برای گرم‌کردن یا از خود جریان برای شروع استفاده کرد. خروجی اجرا به `--bars` و `--max-seconds` محدود است. WS جریان عمومی کندل، معامله و عمق را با heartbeat و اتصال مجدد پشتیبانی می‌کند. سفارش‌های Paper در موتور محلی روی موجودی مجازی ثبت می‌شوند. تنظیمات نمونهٔ `.env.example` رزرو شده‌اند. [WebSocket عمومی LBank](https://www.lbank.info/apidocs/websocket/subscription/)

در حالت `linear`، تنظیم Funding صریح است. برای اجرای آفلاین با `mode: required`، فایل CSV زمان تسویه و نرخ، فاصلهٔ تسویه بر حسب دقیقه و در صورت نیاز قیمت `mark_price` را مشخص کنید. `market funding --market linear --symbol GOLDUSDT --start ... --end ...` تاریخچهٔ نرخ را می‌گیرد. وقتی کندل از نوع `mark` است، قیمت بازشدن همان لحظه برای تسویه قابل استفاده است. روی دادهٔ دیگر، قیمت مرجع تسویه باید در فایل بیاید یا فرض `allow_open_proxy` در تنظیمات ثبت شود. `mode: ignore` حذف Funding را در لاگ ثبت می‌کند. [مستندات تاریخچهٔ Funding](https://www.lbank.com/apidocs/api-reference/market-data/get-funding-rate-history/)

## حساب کاغذی ۱۰۰۰ USDT

[پیکربندی GOLDUSDT](configs/gold-paper-1000.yaml) حسابی محلی با سرمایهٔ اولیهٔ ۱٬۰۰۰ USDT مجازی، اهرم ۱ و منطق آزمایشی تقاطع میانگین می‌سازد. حساب `gold-1000` با این پیکربندی ایجاد شده است. موجودی و سوابق تسویه در `runs/paper-accounts.sqlite3` ثبت می‌شوند.

```powershell
.\.venv\Scripts\python.exe -m pergold account show gold-1000
.\.venv\Scripts\python.exe -m pergold paper --account gold-1000 --source rest --config configs/gold-paper-1000.yaml --bars 6 --max-seconds 420
```

برای ایجاد حساب تازه، `account create <id> --config configs/gold-paper-1000.yaml` را یک بار اجرا کنید. هر جلسه با آخرین موجودی تسویه‌شده آغاز می‌شود. `--bars` شامل کندل پایانی تسویه است. موتور در قیمت بازشدن آن کندل با هزینه‌های پیکربندی، موقعیت مجازی را تسویه می‌کند و موجودی نهایی را در حساب ثبت می‌کند.

## داشبورد بازار و بک‌تست

در ریشهٔ پروژه دستور زیر را اجرا کنید و پنجرهٔ PowerShell را باز نگه دارید.

```powershell
.\.venv\Scripts\python.exe -m pergold ui
```

در [بازار زنده](http://127.0.0.1:8765/) کندل‌های ۱، ۵ و ۱۵ دقیقه‌ای قیمت Mark قرارداد `GOLDUSDT` و نشانگرهای ورود و خروج شبیه‌سازی دیده می‌شوند. جریان عمومی Ticker قیمت کندلِ در حال تشکیل را به‌روز می‌کند. کندل‌های تاریخی و بسته‌شده از REST دریافت می‌شوند و راهبرد فقط با کندل بسته سیگنال می‌دهد. شبیه‌سازی زنده حداکثر ۲۴۰ کندل اخیر تایم‌فریم انتخابی را با سرمایهٔ پایهٔ ۱٬۰۰۰ USDT بازپخش می‌کند. دفتر حساب `gold-1000` از طریق جلسات کاغذی CLI تسویه می‌شود. [مستندات جریان Ticker](https://www.lbank.info/apidocs/websocket/public/ticker/)

در [بک‌تست](http://127.0.0.1:8765/?view=backtest) تایم‌فریم، راهبرد، حد ضرر، حد سود، ریسک هر معامله، اهرم و طول بازه قابل تغییرند. بعد از هر تغییر معتبر، شبیه‌سازی و خروجی JSON تا آخرین کندل کاملی که در زمان پایان بازه قرار دارد دوباره محاسبه می‌شوند. دکمهٔ «تازه‌کردن بازه تا اکنون» زمان پایان را جلو می‌برد. قیمت Mark، نرخ Funding منتشرشده، هزینه‌های پیکربندی و مارجین ایزوله در مدل لحاظ می‌شوند. اهرم انتخاب‌شده در کل سناریو ثابت است. [اطلاعیهٔ سقف اهرم آخرهفتهٔ LBank](https://www.lbank.com/uk/support/articles/2049007158065889280)

حالت فعلی در تقاطع صعودی وارد لانگ می‌شود و در تقاطع نزولی خارج می‌شود. حالت معکوس تقاطع صعودی را به شورت و تقاطع نزولی را به لانگ تبدیل می‌کند. موقعیت مخالف در بازشدن کندل بعدی بسته می‌شود و ورود تازه با هزینهٔ خودش ثبت می‌شود. حالت شبکهٔ عصبی به همین فرصت‌های معکوس، با استفاده از ۱۷ کندل بسته امتیاز می‌دهد. بک‌تست مقایسهٔ راهبردها را روی داده‌ها و تنظیمات یکسان نشان می‌دهد.

### آموزش شبکهٔ عصبی

برای اجرای دوباره، فایل‌های `1m.csv`، `5m.csv`، `15m.csv` و `funding.csv` را با قالب خروجی بازار در پوشهٔ ورودی قرار دهید. آموزش روی ۱۴ روز، انتخاب آستانه روی هفت روز بعد و آزمون روی هفت روز بعد از آن انجام می‌شود. اجراهای مدل در داشبورد از پایان اعتبارسنجی به بعد در دسترس‌اند. `report.json` شاخص‌های هر سه راهبرد و `model.json` وزن‌ها و آستانه‌ها را دارد.

```powershell
.\.venv\Scripts\python.exe -m pergold train-neural --data-dir runs/neural-signal/market --output runs/neural-retrain
.\.venv\Scripts\python.exe -m pergold ui --model runs/neural-retrain/model.json
```

مسیر پیش‌فرض مدل `runs/neural-signal/model.json` است. نمونهٔ این پروژه با اهرم ثابت ۳۰۰× و ریسک ۱٪ آموزش و آزمون شده است.

[اجراهای ذخیره‌شده](http://127.0.0.1:8765/?view=saved) گزارش‌های پوشهٔ `runs/` را با سرمایهٔ ثبت‌شدهٔ همان اجرا نشان می‌دهد.

برای اجرای دوبارهٔ سناریوی تاریخی یک‌دقیقه‌ای ۳۰۰×، از پیکربندی و دادهٔ ذخیره‌شده استفاده کنید.

```powershell
.\.venv\Scripts\python.exe -m pergold backtest --config runs/leverage-check/gold-1m-300x.yaml
```

## پنجره‌ها و اولویت تحلیل زمانی

```powershell
.\.venv\Scripts\python.exe -m pergold time-window --at 2026-03-16T12:40:00Z
.\.venv\Scripts\python.exe -m pergold time-priority --time-match --level-match --price-trigger
```

پنجره‌ها بر اساس جدول رسمی XAUUSD درجه‌بندی شده‌اند. مدل ساعت بروکر به‌طور پیش‌فرض `Europe/Athens` است و با `--broker-zone` قابل تنظیم است. جابه‌جایی نیویورک در هفته‌های ناهماهنگی DST اعمال می‌شود. خروجی می‌تواند هم‌پوشانی یا بازهٔ بدون طبقه‌بندی نشان دهد. ورودی‌های رتبه‌بندی باید از گزاره‌های زمان، سطح و تریگر ستاپ تأمین شوند. [درس رسمی تحلیل زمانی](https://poursamadi.com/time-analysis-strategy/)

## تحلیل فایل ویدئو و زیرنویس

```powershell
.\.venv\Scripts\python.exe -m pip install -c requirements-lock.txt -e ".[media]"
.\.venv\Scripts\python.exe -m pergold transcript --input media/youtube-sp2l.txt --source-id sp2l_video --output media/sp2l-cues.json
.\.venv\Scripts\python.exe -m pergold media --input media/close-strategy.mp4 --source-id close_video --output media/local-review --start 297 --end 306 --step 2 --ocr en-US --ocr-backend windows
```

`transcript` قالب‌های SRT، WebVTT و TXT زمان‌دار، از جمله خروجی `[mm:ss]` مرورگر، را می‌خواند. `media` فریم‌های واقعی با زمان منبع، هش و شناسهٔ قطعه‌های زیرنویس را در `index.json` ثبت می‌کند. برای ASR فارسی `--asr base` یا مسیر مدل محلی Faster Whisper را بدهید. اجرای اولیهٔ مدل نام‌دار ممکن است به دانلود وزن نیاز داشته باشد. برای برش، `--offset` زمان آغاز برش در ویدئوی اصلی را به زمانِ فریم و متن اضافه می‌کند.

روی Windows، `--ocr-backend windows` از زبان OCR نصب‌شدهٔ سیستم استفاده می‌کند. راه دیگر، Tesseract با زبان‌هایی مانند `eng+fas` و در صورت نیاز `--tesseract` است. مستطیل `--ocr-crop LEFT TOP RIGHT BOTTOM` خواندن برچسب‌های کوچک را آسان‌تر می‌کند. خروجی ASR و OCR در پروندهٔ شواهد باید با فریم، زمان و متن تأییدشده تطبیق داده شود. [WinOCR](https://pypi.org/project/winocr/)

## قرارداد اجرایی

- موتور فقط پس از بسته‌شدن کندل تصمیم می‌گیرد و سفارش سیگنال را روی اولین قیمت بازشدنِ در دسترس پس از آن اعمال می‌کند. استاپ و تارگت در یک کندل با فرض محافظه‌کارانه بررسی می‌شوند و هزینهٔ اسپرد، لغزش و کارمزد قابل تنظیم است.
- در سری زمانی ناقص، گپ گزارش می‌شود. در صورت موقعیت باز یا عبور از سقف گپ، اعتبار اجرا رد می‌شود. دادهٔ دیررس سیگنال تازه تولید نمی‌کند. قیمت و مقدار به tick و گام سفارش تنظیم می‌شوند.
- اهرم پیش‌فرض ۱ است. اهرم قراردادی به پیکربندی سقف و حاشیهٔ نگهداری نیاز دارد و موتور یک تقریب حاشیهٔ ایزوله را روی قیمت ورودی مدل می‌کند.
- معیارهای معاملات بسته از PnL پس از هزینه محاسبه می‌شوند. ارزش موقعیت باز در بازده نهایی لحاظ می‌شود. Sharpe به دورهٔ سالانهٔ صریح، سری متوالی و واریانس مثبت نیاز دارد.

[گزارش تحلیلی، تصمیم‌های پژوهش و طرح آزمون خارج از نمونه](research/REPORT.fa.md)
