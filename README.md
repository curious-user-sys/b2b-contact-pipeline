# B2B Contact Pipeline

**B2B Contact Pipeline**, kurumsal web sitelerinden yetkili kişi (`Contact`) ve iletişim kanalı (`email`, `phone`, `whatsapp`) verilerini kanıt (`Evidence`) izlenebilirliğiyle toplayan; **tam asenkron**, **katmanlı mimariye (Layered Architecture)** sahip, çoklu iş parçacıklı (multi-thread) bir veri toplama ve dışa aktarım hattıdır.

---

## Temel Özellikler

- **Katmanlı Mimari & SOLID:** `models`, `repositories`, `services`, `crawlers` ve `exports` katmanları kesin sınırlarla ayrılmıştır. `crawlers` ve `exports` katmanları veritabanı oturumlarını veya SQL sorgularını bilmez; tüm veri akışı `ContactPipelineService` üzerinden ilerler.
- **Hibrit Tarama (Scrapy + Crawl4AI):**
  - **`auto` (Varsayılan):** Önce hızlı ve düşük maliyetli Scrapy HTTP motoruyla tarar. Boş SPA kabuğu (`#root`, `#app`, `<noscript>`, kısa metin) veya `contact`/`impressum` sayfalarında sıfır çıkarım tespit ederse yalnızca o sayfa için otomatik **Crawl4AI (Playwright/Chromium)** fallback devreye girer (şirket başına sayfa sınırı ve eşzamanlı sekme kilidiyle).
  - **`crawl4ai`:** `config/js_domains.json` listesindeki domainler veya manuel parametreyle doğrudan tarayıcı üzerinden JS render eder (`domcontentloaded` bekleme stratejisi ile arka planda açık kalan analytics/chat bağlantılarında zaman aşımına takılmaz).
  - **`scrapy`:** Yalnızca saf HTTP kullanır, tarayıcı fallback tamamen kapalıdır.
- **Kuyruk ve Çoklu Thread Eşzamanlılığı:**
  - `worker.py` (`ThreadPoolExecutor`) ile paralel worker thread'ler çalıştırır; her thread kendi izole asenkron motorunu ve olay döngüsünü kullanır.
  - PostgreSQL `FOR UPDATE SKIP LOCKED` ve kısmi tekil indeks (`uq_crawl_jobs_active_company`) ile aynı şirket için çakışan iş açılmasını ve aynı işin iki worker tarafından alınmasını önler.
  - Başlangıçta `.txt` dosyasından (`targets.txt`) toplu URL okuyup otomatik kuyruğa ekleyebilir.
- **Strateji Deseni (Strategy Pattern) ile Çıkarım ve Normalizasyon:**
  - `ContactExtractorService`, Scrapy ve Crawl4AI'den bağımsız çalışır.
  - **8 iletişim stratejisi:** `mailto:`, `tel:`, `wa.me/`, **Schema.org JSON-LD** (`JsonLdContactStrategy`), görünür metin regex'leri (e-posta, WhatsApp, telefon) ve aynı domain HTML/script içi gömülü e-posta taraması (`SameDomainHtmlEmailStrategy`).
  - **Kişi çıkarımı:** `JsonLdPersonStrategy` ile Schema.org `Person` düğümlerinden yetkili kişi ve unvan çıkarımı (yeni stratejilere açık arayüz).
  - Telefon numaralarını `phonenumbers` ile uluslararası **E.164** (`+90...`, `+49...`) formatına çevirir.
- **Kanıt (Evidence) ve Tekilleştirme:** Tüm şirket, kişi ve iletişim noktaları PostgreSQL `ON CONFLICT` ile tekilleştirilir; her bulgunun kaynak URL'si, çıkarım yöntemi ve güven skoru (`confidence`) `evidence` tablosunda saklanır.
- **Bellek Dostu Streaming Dışa Aktarım:** `yield_per` tabanlı asenkron akışla yüz binlerce kaydı RAM'i şişirmeden UTF-8 **CSV** ve **JSONL** formatında diske yazar.

---

## Proje Yapısı

```text
b2b-contact-pipeline/
├── app/
│   ├── crawlers/
│   │   ├── spiders/
│   │   │   └── company_site_spider.py  # Hibrit Scrapy + Crawl4AI örümceği ve öncelikli yol keşfi
│   │   ├── crawl4ai_fetcher.py         # Playwright/Chromium yaşam döngüsü, domcontentloaded ve sekme sınırı
│   │   ├── items.py                    # Scrapy Item tanımları (ContactPoint, Person)
│   │   ├── pipelines.py                # Async kayıt pipeline'ı
│   │   ├── settings.py                 # Scrapy (AsyncioSelectorReactor) ayarları
│   │   └── worker.py                   # Çoklu thread kuyruk tüketicisi ve .txt hedef okuyucu
│   ├── exports/
│   │   └── exporter.py                 # Streaming UTF-8 CSV & JSONL dışa aktarıcı
│   ├── models/
│   │   └── entities.py                 # SQLAlchemy ORM tabloları, kısıtlamalar ve indeksler
│   ├── repositories/
│   │   └── contact_repo.py             # Async PostgreSQL sorguları, ON CONFLICT, SKIP LOCKED
│   ├── services/
│   │   ├── enrichment_base.py          # Harici doğrulama/zenginleştirme arayüzleri
│   │   ├── extractor_service.py        # Framework bağımsız çıkarım orkestratörü
│   │   ├── js_detector.py              # SPA/JS fallback tespiti ve crawl_mode çözümleyici
│   │   ├── normalizers.py              # E-posta, E.164 telefon, WhatsApp ve URL temizleyiciler
│   │   ├── pipeline_service.py         # Oturum koordinasyonu ve izole engine yönetimi
│   │   └── strategies.py               # 8 iletişim stratejisi + JSON-LD kişi stratejisi
│   ├── database.py                     # AsyncEngine, AsyncSessionLocal ve izole motor fabrikası
│   ├── main.py                         # Veritabanı sağlık kontrolü giriş noktası
│   └── schemas.py                      # Katmanlar arası immutable DTO sözleşmeleri
├── config/
│   ├── countries.json                  # Ülke yapılandırmaları
│   └── js_domains.json                 # Doğrudan Crawl4AI ile taranacak domain listesi
├── migrations/                         # Alembic veritabanı şema sürümleri
├── scripts/                            # Yerel uçtan uca ve eşzamanlılık test betikleri
├── .env.example                        # Örnek ortam değişkenleri
├── alembic.ini
├── requirements.txt
└── scrapy.cfg
```

---

## Kurulum

### Gereksinimler
- Python **3.11+** (Python 3.14 ile test edilmiştir)
- PostgreSQL **15+**

### Adımlar

```bash
# 1. Repoyu klonla ve sanal ortam oluştur
git clone [https://github.com/curious-user-sys/b2b-contact-pipeline.git](https://github.com/curious-user-sys/b2b-contact-pipeline.git)
cd b2b-contact-pipeline
python -m venv .venv
source .venv/bin/activate

# 2. Bağımlılıkları ve Crawl4AI tarayıcısını kur
pip install -r requirements.txt
crawl4ai-setup

# 3. Ortam değişkenlerini ayarla
cp .env.example .env
# .env dosyasındaki DB_USER, DB_PASSWORD, DB_HOST, DB_PORT, DB_NAME alanlarını doldurun

# 4. Veritabanı tablolarını ve indeksleri oluştur
alembic upgrade head

# 5. Bağlantıyı doğrula
python -m app.main
```

---

## Kullanım

### 1. Toplu Hedef Dosyası (`targets.txt`) ile Tarama

Her satıra yalnızca URL yazabilir ya da `|` / `,` ile şirket adı ve ISO-2 ülke kodu ekleyebilirsin (`#` ile başlayan satırlar ve boş satırlar atlanır):

```text
# Örnek targets.txt
https://www.celonis.com
https://www.siemens.com/de/de.html
https://canonical.com/contact-us

Dosyayı doğrudan worker komutuna vererek kuyruğa ekleme ve paralel taramayı tek adımda başlat:

```bash
python -m app.crawlers.worker targets.txt --workers 2 --batch-size 2 --crawl-mode auto
```

### 2. Mevcut Kuyruktan Worker Çalıştırma

```bash
# 4 paralel worker thread, her biri tek turda 2 şirket alır
python -m app.crawlers.worker --workers 4 --batch-size 2 --crawl-mode auto

# Kuyruk boşalsa bile sürekli yeni iş bekleme (daemon/poll) modu
python -m app.crawlers.worker --workers 2 --batch-size 2 --poll --poll-interval 5
```

### 3. Tekil Şirket Taraması (Scrapy CLI)

```bash
# Varsayılan hibrit mod (Scrapy + koşullu Crawl4AI fallback)
python -m scrapy crawl company_site \
  -a company_name="Ornek GmbH" \
  -a url="[https://ornek-sirket.de](https://ornek-sirket.de)" \
  -a country_code="DE"

# Yalnızca HTTP (fallback kapalı)
python -m scrapy crawl company_site -a url="[https://ornek-sirket.de](https://ornek-sirket.de)" -a crawl_mode=scrapy

# Doğrudan tarayıcı (JS/SPA siteler için) ve şirket başı sayfa limiti
python -m scrapy crawl company_site -a url="[https://ornek-spa.de](https://ornek-spa.de)" -a crawl_mode=crawl4ai -a max_js_pages=5
```

### 4. Streaming Dışa Aktarım (CSV & JSONL)

Tarama tamamlandıktan sonra veritabanındaki güncel kayıtları dışa aktar:

```bash
python -m app.exports.exporter --output-dir exports
```

Çıktılar `exports/b2b_contacts.csv` ve `exports/b2b_contacts.jsonl` yollarına UTF-8 olarak yazılır.

---

## Hibrit Tarama ve JS Fallback Kuralları

- **Doğrudan JS Domain Listesi (`config/js_domains.json`):** `auto` modunda hedef domain listede (veya alt domaininde) yer alıyorsa Scrapy HTTP adımı atlanıp doğrudan `Crawl4AI` çalıştırılır.
- **Otomatik Fallback Tetikleyicileri (`app/services/js_detector.py`):**
  - Sayfada boş SPA kabuğu (`#root`, `#app`, `__NEXT_DATA__`, `<noscript>` JS uyarısı) bulunması.
  - `<script>` içeren bir sayfada görünür metnin çok kısa (`< 200` karakter) olması.
  - Öncelikli bir sayfada (`homepage`, `contact`, `impressum`, `team`, `about`) dahili link sayısının olağandışı derecede düşük (`< 2`) olması.
  - `contact` veya `impressum` sayfasında `<script>` bulunmasına rağmen sıfır çıkarım yapılması.
- **Öncelikli Tohum Yolları:** `/about`, `/about-us`, `/team`, `/management`, `/contact`, `/contact-us`, `/company/contact-us`, `/company/about-us`, `/kontakt`, `/iletisim`, `/impressum`.

---

## Testler ve Mimari Doğrulama

Tüm testler dış internete çıkmadan yerel sahte HTTP sunucuları ve PostgreSQL üzerinde çalışır:

```bash
# Katman ihlali kontrolü (crawlers ve exports doğrudan DB/ORM import edemez)
grep -rnE --exclude-dir=__pycache__ "app\.(database|repositories|models)" app/crawlers app/exports || echo "[OK] Katman sınırı temiz."

# 1. ORM şeması ve UniqueConstraint doğrulaması
python -m scripts.seed_and_verify

# 2. Tekil Scrapy pipeline uçtan uca testi
python -m scripts.test_scrapy_pipeline

# 3. 6 adımlı async mimari, JSON-LD, Partial Unique Index, SKIP LOCKED ve Streaming Export testi
python -m scripts.test_async_architecture

# 4. 2 paralel thread ile 4 şirketli çakışmasız worker testi
python -m scripts.test_multithread_worker

# 5. Hibrit Scrapy + Crawl4AI (auto fallback, scrapy-only, direct crawl4ai) testi
python -m scripts.test_crawl4ai_hybrid
```

---