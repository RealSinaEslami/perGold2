# مستندات رسمی API صرافی LBank

- صرافی LBank در حال حاضر API نسخه V3 را ارائه می‌دهد (مستندات V2 تا ژانویه 2027 منسوخ می‌شود). مستندات V3 شامل دو دسته اصلی است: API داده‌های بازار (Market Data) و API معامله‌گری (Trading) برای دارایی‌های اسپات و فیوچرز. برای داده‌های بازار اسپات و فیوچرز بر پایه تتر (Linear Perpetual)، نقطه‌ی پایان مشترک `openapi.lbank.com/api/v3/market` استفاده می‌شود. به عنوان مثال، دریافت کندل (OHLCV) از طریق درخواست `POST /api/v3/market/kline` انجام می‌شود که پارامتر `category` آن می‌تواند `spot` یا `linear` باشد. همین مستند نشان می‌دهد محدودیت نرخ ۱۰ درخواست در ثانیه است و پارامترهای `startTime`/`endTime` امکان بازه‌بندی تاریخی را فراهم می‌کنند. همچنین در مستند V3 لیست نمادها (symbols) و اطلاعات آن‌ها (واحد پایه و ارز مظنه) با endpoint `/market/symbols` قابل دریافت است. پاسخ این API نام نماد، واحد پایه (baseCoin) و ارزمظنه (quoteCoin) را نشان می‌دهد که برای درک نوع ارز مظنه (مثلاً USDT) مفید است.

- **API معاملات اسپات (Spot Trading)**: مستندات V3 بخش مشخصی برای معاملات اسپات ندارد اما از همان مسیر `/api/v3/trade` یا `/api/v3/spot` در مستندات یکپارچه می‌توان استفاده کرد. برای مثال در مستندات V2، endpoints اساسی اسپات شامل `create_order.do`، `cancel_order.do`، `user_info.do` و موارد مشابه است (که در راهنمای CCXT نیز به صورت یکپارچه پوشش داده شده). همچنین LBank اتصال‌های رسمی برای Python, Java, Node.js را ارائه می‌دهد که تنها لایه HTTP رووی endpointهای خود لِبانک هستند.

- **API فیوچرز/پروپتوالی (Perpetual Futures)**: برای فیوچرز و پروپتوال تتر، مستندات جداگانه‌ای (قرارداد یا Contract API) وجود دارد. URL پایه REST این بخش `https://lbkperp.lbank.com/` است و برای WebSocket بازار از `wss://lbkperpws.lbank.com/ws` استفاده می‌شود. بازارها و داده‌های فیوچرز از طریق مسیر `/cfd/openApi/v1/pub` در دسترسند. به‌عنوان مثال، فهرست نمادهای قراردادها (Instrument List) با GET `/cfd/openApi/v1/pub/instrument` و اطلاعات قیمت لحظه‌ای هر قرارداد با GET `/cfd/openApi/v1/pub/marketData` در دسترس است. کتاب سفارشات (order book) قراردادها نیز با GET `/cfd/openApi/v1/pub/marketOrder` قابل دریافت است که مشخصات عمق بازار (asks/bids) را ارائه می‌دهد. در هر دو دسته، برای درخواست‌های خصوصی (ثبت سفارش یا حساب) نیاز به امضا (RSA یا HmacSHA256) و هدرهای خاص است.

- **WebSocket**: LBank دو نوع WebSocket ارائه می‌دهد. یکی برای داده‌های بازار (بدون احراز هویت) و دیگری برای رویدادهای حساب/سفارشات (با کلید اشتراک). آدرس WS بازار اسپات نسخه V2‌ `wss://api.lbank.info/ws/V2/` است که پینگ/پونگ و مکانیزم اشتراک (subscribe) را پشتیبانی می‌کند. برای مثال می‌توان با پیام JSON نظیر `{"action":"subscribe","subscribe":"kbar","kbar":"5min","pair":"btc_usdt"}` به کندل‌­های پنج دقیقه‌ای یک جفت اشتراک کرد. خروجی WS شامل ساختار JSON با فیلدهای زمان، قیمت باز/بسته و حجم است. همچنین پیام‌های عمق بازار و تریدهای زنده در این کانال در دسترس است. برای داده‌های حساب و سفارشات اسپات، ابتدا باید کلید اشتراک (subscribeKey) بگیریم (با POST `/v2/subscribe/get_key.do`) و سپس روی کانال `ws.lbank.com/ws` به آن کلید متصل شویم (مفصل در مستندات ارائه شده). در بخش فیوچرز (پروپتوال) نیز امکان اتصال WS وجود دارد (مطابق آدرس `lbkperpws.lbank.com/ws`) که احتمالا مکانیزم مشابه دریافت داده‌های عمق و معاملات برای قراردادها را دارد.

# نمادهای مرتبط با طلا در LBank و تفاوت‌ها

- **نمادهای طلا در اسپات**: صرافی LBank چندین محصول دیجیتال طلا دارد که در بازار اسپات معامله می‌شوند. به عنوان مثال، نماد «GOLD(XAU)/USDT» که نمایانگر قیمت لحظه‌ای طلا (به ازای هر اونس) است، توسط LBank لیست شده و با نماد `GOLD` نمایش داده می‌شود. همچنین توکن طلا (تاثر گلد، XAUT) تحت نماد `XAUT/USDT` و توکن PAXG (Paxos Gold) تحت نماد `PAXG/USDT` نیز معامله می‌شوند. اینها همه با تتر (USDT) مظنه می‌شوند. نکته اینکه در نمادهای LBank حروف به شکل اصطلاحاً «بیس_کوین» و «کوت_کوین» آمده (مثلاً `gold_usdt`). برای مثال **GOLD** (که همان XAU است) واحد پایه بوده و **USDT** ارز مظنه است.

- **نمادهای طلا در فیوچرز/پروپتوال**: LBank قرارداد دائم (Perpetual) طلا را نیز عرضه می‌کند. برای مثال، نماد «GOLD(XAU)USDT Perp» موجود است که قیمت طلا را از بازار اسپات به عنوان دارایی پایه دارد. در این قرارداد معامله‌گران می‌توانند با اهرم وارد پوزیشن خرید یا فروش طلا شوند. (احتمالاً معادل بازارهای دیگر مانند XAUUSD-PERP). طبق لیست «فلزات» در سایت LBank، نماد مرتبط با XAUT نیز تحت عنوان «XAUT Perp» دیده می‌شود، گرچه در کد نامگذاری احتمالا `XAUTUSDT` خواهد بود. این قراردادها برخلاف نماد اسپات، ساعت کار شبانه‌روزی (24/7) بوده و دارای funding rate برای نرخ تامین مالی هستند.

- **تفاوت XAUUSD بازار فارکس با توکن/قراردادهای طلا**: 
  - در بازار فارکس **XAU/USD** نشان‌دهنده قیمت هر اونس طلا بر حسب دلار واقعی آمریکاست و معمولاً در بازارهای OTC یا طی ساعات استاندارد کار در روز (معمولاً 24 ساعت در روز اما تعطیلی هفتگی) معامله می‌شود. برخلاف آن، نمادهای طلا در LBank برحسب دارایی‌های رمزنگاری مظنه می‌شوند (مثل USDT) و ۲۴/۷ باز هستند. 
  - ارز مظنه: در XAU/USD از دلار آمریکا (USD) استفاده می‌شود ولی در LBank از استیبل‌کوین تتر (USDT) یا گاهی دیگر (مثل در XAUT ممکن است ارز جداگانه داشته باشد). 
  - نحوه تعریف واحد: در فارکس هر لات طلا معادل ۱ اونس تروی (حدود ۳۱.۱۰۳ گرم) است. در LBank اسپات، ۱ واحد توکن GOLD برابر ۱ اونس طلا فرض می‌شود؛ توکن‌های XAUT/PAXG هرکدام تقریباً ۱ اونس طلای واقعی پشتیبانی شده دارند. 
  - **سشن‌های معاملاتی و تعطیلات**: بازار فارکس تعطیلات مشخص سالیانه و بسته‌های هفتگی (آخر هفته) دارد. اما بازار رمزارزها همواره فعال است. بنابراین داده‌های روزانه طلا در LBank بدون وقفه بدست می‌آید و نیازی به برابری با سشن‌های فارکس نیست. 
  - **بنیاد قیمتی (Basis)**: در معاملات دائمی (Perpetual) ممکن است بین قیمت معاملات اسپات طلا و قیمت فعلی قرارداد اختلاف (کنتانگو یا باک‌واردیشن) وجود داشته باشد. معمولا LBank از یک **قیمت شاخص (index price)** برای تعیین funding rate و mark price استفاده می‌کند تا اختلاف‌های بزرگ را تعدیل کند. قیمت نهایی ثبت شده (last price) ممکن است کمی از مارک پرایس متفاوت باشد.
  - **اسپرد و نقدشوندگی**: نقدشوندگی طلا در بازارهای بزرگ فارکس و آتی بسیار بالاست و اسپرد کم است. در صرافی رمزارزی، حجم ممکن است کمتر و اسپردها بیشتر باشد. نقدشوندگی XAU بر حسب USDT احتمالا از حجم قابل توجهی برخوردارست اما کمتر از BTC/USDT است. 
  - **Funding و فیوچرز**: قراردادهای طلا (مثلاً GOLDUSDT PERP) نرخ تامین مالی دارند که هر چند ساعت یک بار معاوضه می‌شود. این موضوع در فارکس یا در توکن‌های اسپات طلا وجود ندارد. همچنین برای مارجین تریدینگ در آتی طلا، مفهوم مارجین و اهرم است. 
  - **خلاصه**: به طور خلاصه، روی LBank طلا به صورت دیجیتال (توکن/قرارداد) معامله می‌شود و برخی ویژگی‌های معاملات فیوچرز رمزارز (اهرم، funding) را دارد. XAU/USD سنتی فارکس متفاوت است و برای دریافت قیمت لحظه‌ای طلا بهتر است منبع مستقلی (مانند داده‌های LBMA یا سایر APIهای معتبر قیمتی طلا) در نظر گرفته شود. اگر نیاز به قیمت دقیق XAU/USD باشد، بهتر است یک ماژول جداگانه داده‌های مرجع (مثلاً از پایگاه‌های قیمت طلا) تهیه شود تا با داده‌های LBank هم‌زمان مقایسه یا ترکیب شود، نه اینکه صرفاً از نماد غیرواقعی در LBank استفاده کنیم.

# قابلیت‌های داده و محدودیت‌ها

- **داده‌های تاریخی OHLCV**: همان‌طور که اشاره شد، برای هر جفت ارز (اسپات یا فیوچرز) می‌توان از endpoint کندل (`/market/kline`) استفاده کرد. این API امکان تعیین بازه زمانی (startTime، endTime) و تعداد کندل‌ها (پارامتر `limit` حداکثر ۱۰۰۰ کندل برگردانده و پیش‌فرض آن برای اسپات ۳۰۰ است) را دارد. توجه شود که اگر نیاز به بیش از ۱۰۰۰ کندل باشد، باید درخواست‌ها را بخش‌بندی (صفحه‌بندی) کرد. امواج کندلی در این API بر پایه بازه‌های زمانی استاندارد است (از ۱ دقیقه تا ۱ ماه) و پارامتر `type` می‌تواند نوع قیمت (شاخص یا مارک) را تعیین کند (پیش‌فرض `mark`). 
- **داده‌های معاملات (Trades)**: جدیدترین معاملات هر نماد را می‌توان از طریق endpoint `POST /api/v3/market/trades` دریافت کرد. این API مقدار پیش‌فرض ۱۰۰ معامله آخر را برمی‌گرداند (حداکثر ۱۰۰). چون محدودیت ۱۰۰ رکورد دارد، برای دریافت تاریخچه معاملات عمیق‌تر نیاز به راهکارهای دیگری (مثلاً ذخیره مستمر WS یا چند request پیاپی) است. خروجی شامل شناسه معامله، قیمت، حجم، سمت (خرید/فروش) و زمان اجرا است.
- **دفتر سفارشات (Order Book)**: عمق بازار قابل پرسش از طریق `POST /api/v3/market/depth` است. پارامتر `depth` تعداد سطوح قیمت مورد نیاز را مشخص می‌کند (پیش‌فرض ۵ و حداکثر ۲۰۰). خروجی دو لیست از خریدها (bids) و فروش‌ها (asks) به صورت آرایه‌ای از جفت [قیمت، حجم] مرتب شده ارائه می‌دهد. همچنین زمان snapshot به صورت `snapshotTime` بر حسب میلی‌ثانیه و (در صورت موجود بودن) آخرین قیمت معامله (`lastPrice`) قابل دریافت است. توجه شود که این پاسخ تنها لحظه‌ای است و هر بار باید برای تازه‌ترین داده درخواست جدید ارسال کرد. 
- **محدودیت‌های رایج (Rate Limits)**: مستندات عمومی اعلام می‌کنند که برای هر endpoint حدود ۱۰ درخواست در ثانیه بر حسب IP اجازه داده می‌شود. همچنین توجه داشته باشید برخی endpointها پارامتر `limit` یا `depth` دارند که نیاز است مقدار معقول درخواست شود تا از Rate Limit عبور نشود.
- **سیمانتیک داده‌های کندل**: یک نکته مهم، تفسیر دقیق زمان‌بندی کندل‌هاست. در مثال مستند، هر کندل یک تایم‌استمپ می‌خورد (مثلاً `1793196240000`). لازم است مشخص شود که این زمان معمولاً ابتدای کندل (open time) است. همچنین اگر داده برای بعضی کندل‌ها وجود نداشته باشد (مثلاً بازار بسته بود یا نقدشوندگی کم)، API نمی‌تواند به‌صورت خودکار کندل خالی وارد کند و باید در کد دستِ‌کم با gap detection و interpolations منطقی برخورد شود. 
- **پشتیبانی WebSocket**: همانطور که گفته شد، WS داده‌های بازار امکان دریافت زنده کندل، معاملات و عمق را می‌دهد. با استفاده از کانال WebSocket، می‌توان به‌صورت مداوم داده‌ها را دریافت و کمترین تأخیر را داشت. برای مثال `subscribe: "trade"` تریدهای زنده را ارسال می‌کند. همچنین تا حد زیادی نیاز به مدیریت اتصال (پینگ/پونگ، پاکسازی اتصال بعد از مدتی عدم پاسخ) و بازپرونویسی دوباره (reconnect) در صورت قطعی وجود دارد.
- **دیتای نمادها و متادیتا**: با فراخوانی `/market/symbols` می‌توان اطلاعات پایه نمادها (مانند Base/Quote Coin، دقت قیمت/حجم، حداقل/حداکثر حجم و مقدار سفارش) را دریافت کرد. این شامل فیلدهایی مانند `minOrderQty`، `maxOrderQty`، `pricePrecision`، `quantityPrecision`، `status` (آنلاین یا آفلاین)، `makerFeeRate` و `takerFeeRate` است. این داده‌ها برای اعتبارسنجی ورودی‌های سفارش (مثلاً مبالغ دلخواه مطابق با stepها) ضروری‌اند. 
- **محدودیت‌های خاص CCXT**: اگر از کتابخانه‌هایی مانند CCXT استفاده شود، لازم است بدانیم CCXT هم از هر دو API اسپات و فیوچرز LBank پشتیبانی می‌کند. CCXT به صورت یکپارچه نمادهای فیوچرز را با پسوند `:USDT` لیست می‌کند. با این حال، برخی قابلیت‌های خاص (مانند برخی endpointهای مدیریت حساب یا ws شخصی‌شده) در CCXT ممکن است وجود نداشته باشد. به طور کلی، برای داده‌های بازار (تیکر، عمق، کندل) CCXT تمامی متدهای استاندارد را دارد. باید توجه شود که محدودیت‌های CCXT (مثلاً `rateLimit` خودکار ۲۰ms) با محدودیت‌های رسمی متفاوت است و ممکن است بستن حسابرسی (throttling) خود را داشته باشد.

# معماری پیشنهادی ماژولار

با توجه به نیازهای فوق، معماری پیشنهادی یک سامانه رویداد-محور (event-driven) است که از اجزای زیر تشکیل شود:

- **Data Adapter (REST/WS)**: یک لایه «آداپتور داده» که هم از REST (با درخواست‌های HTTP) و هم از WebSocket استفاده کند. داده‌های خام دریافت‌شده باید به صورت دست‌نخورده (immutable) ذخیره شوند (مثلاً در فایل‌های Parquet/CSV خام با برچسب زمانی). سپس در لایه بعدی نرمالایز شده و تبدیل به فرمت‌های استاندارد زمانی (UTC timezone) شوند. ضمناً نیاز به حذف داده‌های تکراری (deduplication) و شناسایی کندل یا معاملات گمشده وجود دارد. اگر شکافی در داده‌ها باشد، نباید با تولید مصنوعی کندل پر شود، بلکه باید گزارش gap یا بدتر نشان داده شود.
- **ساختار پوشه و تنظیمات پروژه**: پروژه Python باید یک ساختار منظم (مثلاً `src/`, `tests/` و ...) داشته باشد. فایل پیکربندی `pyproject.toml` شامل وابستگی‌های ثابت (پایگاه‌های داده مانند pandas یا polars، httpx برای HTTP/WS، pydantic برای اعتبارسنجی، pytest برای تست، ruff برای lint و ...) باشد. نسخه‌های کتابخانه‌ها باید قفل (pinned) شوند تا تجدیدپذیری تضمین گردد. مستندات README (به زبان فارسی) راهنمای نصب (`pip install -r requirements.txt`) و اجرا (`pytest` و دستور CLI) را توضیح دهد.
- **StrategySpec و Registry**: خروجی گام اول شامل یک «مانفیست» کلی و جزئیات استراتژی‌ها (به صورت JSON یا YAML) خواهد بود. برای بازتولید و اعتبارسنجی آنها، یک کلاس یا داده‌ی مدل (با pydantic) تعریف می‌کنیم که ساختار JSON/YAML را چک کند (شامل فیلدهای schema validation و لینک‌های evidence_id به ویدئوها/منابع). یک StrategyRegistry مرکزی وجود دارد که مشخصات تاییدشده استراتژی‌ها را در خود نگه می‌دارد. هر استراتژی یک شیء جداگانه (یا یک مدل داده) است که بر اساس قواعد استخراج‌شده (مانند SP2L، Pro BTB، MicroMAP، و استراتژی زمانی) ساخته می‌شود.
- **ماژول‌های Feature/Market Structure**: برای هر قاعده استخراج‌شده، ماژول‌های مربوط به محاسبه خصوصیات بازار (مانند تشخیص نقاط پیوت، الگوهای تکانش‌های قیمت، تایم‌بندی کندل‌ها و ...) در لایه‌ای جدا تعریف می‌شوند. این ماژول‌ها فقط با استفاده از قواعد تأییدشده کار می‌کنند. اگر قاعده‌ای ناقص باشد یا اطلاعات کافی نداشته باشد، باید آن استراتژی غیرفعال (disable) شود و علت آن گزارش گردد. لازم است یک سیستم ثبت خطاها (logging) داشته باشیم که در صورت غیرفعالی ناشی از ابهام در داده، پیام توضیحی بدهد.
- **ماشین‌حالت سیگنال و موتور ریسک**: بر اساس خروجی استراتژی‌ها، سیگنال‌های ورود/خروج تولید می‌شوند. این سیگنال‌ها باید از طریق یک state machine مدیریت شوند تا شرایط توقف ضرر (SL) و هدف سود (TP) و مدیریت پرتفوی را رعایت کنند. یک «موتور ریسک» نیز باید پارامترهایی مانند بیشینه‌ی اهرم یا موقعیت قابل قبول را کنترل کند. مقادیر پارامترها (مانند اندازه پوزیشن) نباید توصیه مالی باشند، بلکه توسط کاربر قابل تنظیم باشند. 
- **شبیه‌سازی و بک‌تست**: یک شبیه‌ساز اجرای معاملات بر اساس تاریخچه داده‌ها نوشته شود. این شبیه‌ساز باید رویدادهای بازار را به‌صورت توالی زمانی (event time vs availability time) استفاده کند و از هرگونه نگاه به آینده (lookahead) جلوگیری کند. **پرایس فیل‌های همزمان (optimistic fills) نباید در یک کندل اجرا شوند**؛ اگر سیگنال در میانه‌ی کندل صادر شود، تنها در کندل بعد یا با فرض محافظه‌کارانه اعمال شود. تأخیر در تأیید نقاط پیوت و قیمت نیز باید لحاظ گردد. هزینه‌ها (کارمزد maker/taker)، اسپرد بین bid و ask و اسلیپج احتمالی باید مدل شوند. در قراردادهای آتی فقط funding rate اعمال می‌شود و برای بازه تست باید نرخ مالیات و اعمال آن لحاظ شود. دقت قیمت (pricePrecision) و حداقل حجم (lot size) هر نماد باید رعایت شود و در معاملات اهرمی (leverage) ملزومات margin کنترل شود (این مقوله تنها در صورت مدل مشخص گنجانده می‌شود). **سیگنال‌گذاری در صورتی که داده‌های ورودی قدیمی یا ناقص باشند، نباید انجام شود** (مثلاً اگر کندل معتبری وجود نداشته باشد).
- **روند توسعه و تست**: تست‌های واحد (unit tests) و یکپارچه (integration tests) بر پایه مجموعه داده‌های نمونه آفلاین (fixtures) جدا از داده‌ی زنده بنویسید. این داده‌ها می‌توانند بخش کوچکی از تاریخچه‌ی LBank یا داده‌های شبیه‌سازی‌شده باشند. CI (مثلاً pytest) باید بدون وابستگی به اینترنت پاس کند. در انتها، با استفاده از ابزارهای reproducible hashes و قفل بسته‌بندی، اطمینان حاصل کنید که همان پیکربندی و داده‌ها نتیجۀ تکرارپذیری را می‌دهند.

# بک‌تست واقع‌بینانه و معیارهای ارزیابی

- **زمان‌بندی رویدادها**: بک‌تست باید بر مبنای زمان رخداد (Event time) بازار باشد، نه زمان دریافت دیتا. این یعنی سیگنال‌ها فقط زمانی معتبر هستند که داده مربوط به آن کندل در دسترس باشد. از Leverage یا کندل‌های آینده‌ی معرف استفاده نشود.  
- **عدم استفاده از آتی**: هیچ داده بعد از وقوع معامله یا بسته شدن کندل استفاده نشود (no lookahead). اگر سیگنالی در نیمه کندلی تولید شود، به‌عنوان محافظه‌کارانه صرفاً در اولین کندل بعدی اجرا گردد (no same-bar fills). همچنین **تأیید نقاط پیوت** (Pivot confirmation) باید با کندل‌های بعدی انجام شود تا سیگنال‌های جعلی فیلتر شوند.
- **هزینه‌ها و انتشار معاملات**: کارمزد معاملات (Maker/Taker) لحاظ شده و در محاسبه سود/زیان (PnL) کسر می‌شوند. برای معاملات فیوچرز، funding rate و هر کارمزد مربوط نیز اعمال شود. اگر اسپرد سفارش وارد شود، می‌توان فرض کرد که سفارش‌ها در بهترین قیمت بازار (bid/ask) انجام نشدند و مقداری اختلاف قیمت لحاظ شود (اسلیپج). حجم معاملات باید با دقت واحد تعیین شده (Precision) هماهنگ باشد.
- **اهرم و اندازه موقعیت**: اگر از اهرم استفاده می‌شود، حداکثر لِولِر مجاز و نیاز حاشیه (margin) کنترل شود. ولی توصیه نکنید که کاربران خود اهرم بگذارند (این صرفاً جنبه آموزشی دارد). پارامترهای اندازه پوزیشن باید قابل تنظیم برای کاربر باشند (مثلاً درصدی از موجودی).  
- **گپ‌های داده‌ای**: در صورت رخ دادن وقفه‌ها (مثلاً بازار متوقف است یا یک تعطیلی)، باید بدون فرض خرید/فروش خودکار عمل شود. اگر کندل نادرست یا ناقص است، سیگنالی صادر نشود و این خطا در گزارش‌ها ذکر گردد.
- **روش‌های آماری و ارزیابی**: برای نتایج نهایی بک‌تست معیارهایی مانند **سود خالص (Net PnL)**، **حداکثر افت سرمایه (Max Drawdown)**، **نسبت سود به زیان (Profit Factor)**، **انتظار ریاضی (Expectancy)**، **شاپر (Sharpe Ratio)** با سالانه‌سازی متناسب، تعداد معاملات موفق/ناموفق، و هزینه‌های کلی گزارش شود. از تحلیل حساسیت (sensitivity analysis) روی پارامترهای کلیدی استفاده شود تا پایداری استراتژی سنجیده شود. تمام خروجی‌ها باید همراه با کانفیگ و نسخه‌های کتابخانه‌ها ثبت شوند تا قابلیت بازتولید وجود داشته باشد.
- **مکانیزم‌های دفاعی**: در گزارش و گزارش خطا (log)، شناسه‌های evidence (مثلاً شناسه ویدئو یا برگه شواهد) ذکر شود تا بتوان هر سیگنال را به منبع قانون منسوب کرد. اگر داده‌ها برای بک‌تست کافی نباشند (مثلاً تاریخچه کم یا قطعی), سیستمی برای اعلام «عدم امکان بک‌تست معتبر» پیش‌بینی شود.

# نکات امنیتی و پیاده‌سازی

- **مدیریت کلیدها**: به طور پیش‌فرض نباید هیچ کلید API خصوصی در کد یا لاگ‌ها قرار گیرد. برای بخش‌های تست می‌توان از کلید تست یا محیط شبیه‌سازی استفاده کرد. یک فایل نمونه `.env.example` همراه پروژه باشد که ساختار کلیدهای لازم را نشان دهد ولی ارزش واقعی (secret) نداشته باشد.
- **عدم ارسال سفارش واقعی**: در این مرحله، برنامه نباید به هیچ وجه سفارش واقعی (live order) ارسال کند. بخش paper trading/Simulation جدا باشد و حالت پیش‌فرض «no live orders». حتی برای paper trading هم بهتر است هیچ سرویسی کلید خصوصی دریافت نکند. 
- **پیکربندی و ورود اطلاعات**: کاربر فقط در صورت دلخواه می‌تواند کلیدها را تنظیم کند، ولی برنامه به صورت offline بدون کلید کار کند و در تست از داده‌های آفلاین استفاده نماید. اطلاعات حساس نباید در خروجی گزارش یا لاگ نمایش داده شوند.
- **مسائل حقوقی و توصیه**: تاکید شود که این پیاده‌سازی **توصیه سرمایه‌گذاری یا تضمین سود نیست**. صرفاً یک پروژه فنی برای شبیه‌سازی و تست استراتژی‌های خودکار است. تمامی مسوولیت‌ها و ریسک‌های معامله بر عهده کاربر است.

# نتیجه‌گیری و محدودیت‌ها

- با توجه به عدم تأیید قواعد دقیق استراتژی‌های پورصمدی در منابع رسمی (فقط نام‌ها و کلیات آنها در گزارش قبلی آمده)، **قوانین ورود/خروج دقیق آنها توسط Kodex ساخته نمی‌شود**. استراتژی‌هایی که داده‌ها یا قواعدش مشخص نیست (مثل SP2L یا Pro BTB خام) در سیستم به عنوان «ناقص» علامت‌گذاری و غیرفعال خواهند شد و علت آن گزارش می‌شود. در صورت نیاز می‌توان یک استراتژی نمونه (synthetic demo) مستقل ساخت که ساختگی و صرفاً برای تست باشد.
- در نهایت، یک **پرامپت فنی انگلیسی** به Codex نوشته خواهد شد که تمام موارد فوق را در قالب یک دستور مهندسی دقیق به صورت قدم‌به‌قدم ارائه کند. این پرامپت بیانگر ساختار پوشه‌ها، فایل‌ها، نیازمندی‌ها (مثل pyproject.toml و نوع داده‌ها)، چگونگی اجرای تست‌ها (`pytest`)، و معیارهای پذیرش پروژه است. تاکید می‌شود که خروجی نهایی کد باید عملیاتی، تست‌شده و آماده اجرا باشد، نه صرفاً توضیح یا شبه‌کد.
- **منابع**: در این تحقیق از مستندات رسمی LBank (نسخه‌های V2/V3) و داکیومنت‌های جانبی (مانند مرجع CCXT) استفاده شده است تا جزئیات و محدودیت‌های APIها به‌روز بررسی شوند.

```plaintext
# Codex Technical Prompt (English):

You are given the outputs of the research step: a manifest file, strategy specifications (JSON or YAML), an evidence ledger with links, and any assumptions/examples. Use these to implement a complete Python project that gathers data from LBank and builds a backtesting/paper-trading framework according to the specifications.

1. **Project Structure**: Create a Python project with a clear modular structure. Include:
   - `src/` directory with modules: `data_adapter.py`, `ws_adapter.py`, `strategy.py`, `risk_engine.py`, `backtester.py`, `paper_trader.py`, `config.py`, `logging_utils.py`, etc.
   - `tests/` directory with unit and integration tests for each component.
   - `pyproject.toml` or `requirements.txt` with pinned dependencies (e.g. `pandas` or `polars`, `httpx`, `websockets`, `pytest`, `pydantic`, `numpy`, etc.).
   - A `README.md` in Persian with installation (`pip install`), usage (CLI or Python calls), and test instructions (`pytest`).

2. **Configuration and Schema**: Implement configuration models and strategy specifications using Pydantic (or similar). Define a schema for `StrategySpec` that includes fields like name, entry/exit rules, stop/target, and evidence_id. Validate the strategy spec JSON/YAML against this schema at runtime, and load only complete specs.

3. **Data Adapter (REST)**: Write `data_adapter.py` using `httpx` or `requests` to fetch:
   - Spot and Perpetual market data from LBank REST API (e.g. `/api/v3/market/kline`, `/api/v3/market/trades`, `/api/v3/market/depth`, and contract endpoints like `/cfd/openApi/v1/pub/marketData`).
   - Implement pagination/lookback if needed to retrieve historical OHLCV beyond 1000 candles.
   - Normalize data into DataFrames (Pandas or Polars) with UTC timestamps, ordered by time, and write raw data to Parquet/CSV.
   - Handle rate limits (10 req/s) by sleeping if necessary.

4. **WebSocket Adapter**: In `ws_adapter.py`, implement WebSocket connections:
   - Market data WS (subscribe to kline/trade/depth for required symbols). Maintain heartbeat (ping/pong) and auto-reconnect logic.
   - (Optional) Account WS (asset/order) can be stubbed if no private key is provided. Ensure no actual private streams are opened without keys.

5. **Strategy Module**: In `strategy.py`, implement classes or functions for each extracted strategy rule (e.g. MicroMAP, timing pivot). **Do not invent unconfirmed rules**; if rules are incomplete, mark strategy inactive. Include any demonstration strategy with label "synthetic/test-only".

6. **Signal State Machine & Risk Engine**: In `risk_engine.py`, build a state machine that:
   - Accepts signals (entry/exit) and simulates position changes, taking into account stop-loss, take-profit, and position sizing from config parameters.
   - Applies fees (maker/taker), slippage (user-defined), and ensures no same-bar over-optimistic fills.
   - Applies leverage/margin if mode is futures, but default to no leverage unless explicitly enabled.

7. **Backtester**: In `backtester.py`, create an engine that:
   - Reads historical market data events in chronological order.
   - Feeds them to the strategy and risk engine to simulate trades.
   - Prevents lookahead: decisions at time T must not use data > T.
   - Logs each trade, PnL, and equity curve.
   - Computes metrics: net PnL, max drawdown, profit factor, expectancy, Sharpe ratio (annualized), number of trades, total fees, etc.
   - Reject scenarios with insufficient data (report and exit).

8. **Paper Trading**: In `paper_trader.py`, implement a real-time simulation mode that:
   - Listens to WS or REST in real-time (offline simulation for now).
   - Applies the same signal and risk logic as backtester.
   - Logs signals and state transitions.

9. **Logging & Metrics**: In `logging_utils.py`, set up structured logging (e.g. to files). Log events with timestamps, strategy names, evidence IDs, and results. Include metric logging (total PnL, drawdown etc).

10. **CLI & Execution**: Add a CLI (could be `run_backtest.py`) that:
   - Accepts config/strategy manifest file path.
   - Executes the backtest or paper trading session.
   - Prints summary of results and path to detailed logs/metrics.

11. **Testing**: Write unit tests for each component in `tests/`, and a top-level integration test that:
   - Loads a small historical CSV/JSON fixture.
   - Runs the backtester on a synthetic strategy.
   - Asserts expected behavior (e.g. no exceptions, output metrics are computed).
   - Ensure no dependency on real LBank API keys or internet. Use mocked data.

12. **Security & Defaults**: By default do **not** execute live orders. Indicate in README that real API keys are not used in this phase. Provide an `.env.example` with placeholders for API keys if needed, but ensure code can run with it unset.

13. **Dependencies & Quality**: Pin versions in `pyproject.toml`, use type hints in code. Use `pytest` for tests and `ruff` (or flake8/pylint) for linting. Ensure all tests pass (`pytest` returns exit code 0).

**Commands to Include in Prompt (for Runner)**:
- `pip install -r requirements.txt`
- `pytest`
- `python run_backtest.py --config config.yaml` (or similar)
- Check for zero failed tests and valid output (net PnL, Sharpe, etc).

**Acceptance Criteria**:
- The code compiles and tests pass without errors.
- Backtesting on provided fixture data runs and prints metrics.
- Strategies from manifest can be loaded or flagged as inactive without crashing.
- No live connections or orders executed by default.
- Code structure and logs follow the modular design described.

Only include actual code and commands to create/run files; do not output pseudocode. Ensure the prompt is clear and complete for a coding assistant to implement the project.