# B2B Contact Pipeline

**B2B Contact Pipeline**, kurumsal web sitelerinden yetkili kişi (`Contact`) ve iletişim kanalı (`email`, `phone`, `whatsapp`) verilerini yüksek doğrulukla, kanıt (`Evidence`) izlenebilirliğiyle toplayan; **tam asenkron**, **katmanlı mimariye (Layered Architecture)** sahip, **Redis/Celery gerektirmeyen** çoklu iş parçacıklı (multi-thread) bir veri toplama ve dışa aktarım hattıdır.

---

## Temel Özellikler

* **Temiz Katmanlı Mimari & SOLID:** `models`, `repositories`, `services`, `crawlers` ve `exports` katmanları birbirinden kesin sınırlarla ayrılmıştır. `crawlers` ve `exports` katmanları veritabanı oturumlarını veya SQL sorgularını bilmez; tüm akış `ContactPipelineService` üzerinden ilerler.
* **Hibrit Tarama (Scrapy + Crawl4AI):**
  * **`auto` (Varsayılan):** Önce hızlı ve düşük maliyetli Scrapy HTTP motoruyla tarar; boş SPA kabuğu (`#root`, `#app`, `<noscript>`, kısa metin vb.) tespit ederse yalnızca o sayfa için otomatik olarak **Crawl4AI (Playwright/Chromium)** fallback devreye girer.
  * **`crawl4ai`:** `config/js_domains.json` listesindeki domainler veya manuel parametreyle doğrudan tarayıcı üzerinden JS render eder.
  * **`scrapy`:** Yalnızca saf HTTP kullanır, tarayıcı fallback tamamen kapalıdır.
* **Redis/Celery Olmadan Çoklu Thread Kuyruk Yönetimi:** `ThreadPoolExecutor` ile çalışan worker thread'ler, her thread için izole `AsyncEngine` ve `asyncio` olay döngüsü açar. İş paylaşımı PostgreSQL üzerinde **`FOR UPDATE SKIP LOCKED`** ve aktif iş tekilleştirmesi (**`uq_crawl_jobs_active_company`** kısmi tekil indeksi) ile çakışmasız yürütülür.
* **Strateji Deseni (Strategy Pattern) ile Çıkarım:** `ContactExtractorService`, Scrapy'den bağımsız çalışır. `mailto:`, `tel:`, `wa.me/`, etiketli regex kalıpları ve yapısal **Schema.org JSON-LD** (`JsonLdPersonStrategy`) üzerinden kişi ve iletişim bilgisi çıkarır; telefonları `phonenumbers` ile **E.164** standardına çevirir.
* **Kanıt (Evidence) ve Tekilleştirme:** Tüm şirket, kişi ve iletişim noktaları PostgreSQL `ON CONFLICT` ile tekilleştirilir; her bulgunun kaynak URL'si, çıkarım yöntemi ve güven skoru (`confidence`) `evidence` tablosunda saklanır.
* **Bellek Dostu Streaming Dışa Aktarım:** `yield_per` tabanlı asenkron akışla yüz binlerce kaydı RAM'i şişirmeden UTF-8 **CSV** ve **JSONL** formatında diske yazar.

---

## Proje Yapısı

```text
b2b-contact-pipeline/
├── app/
│   ├── crawlers/
│   │   ├── spiders/
│   │   │   └── company_site_spider.py  # Hibrit Scrapy + Crawl4AI örümceği
│   │   ├── crawl4ai_fetcher.py         # Playwright/Chromium yaşam döngüsü ve eşzamanlılık sınırı
│   │   ├── items.py                    # Scrapy Item tanımları (ContactPoint, Person)
│   │   ├── pipelines.py                # Async kayıt pipeline'ı
│   │   ├── settings.py                 # Scrapy (AsyncioSelectorReactor) ayarları
│   │   └── worker.py                   # Çoklu thread kuyruk tüketicisi (Redis/Celery'siz)
│   ├── exports/
│   │   └── exporter.py                 # Streaming UTF-8 CSV & JSONL dışa aktarıcı
│   ├── models/
│   │   └── entities.py                 # SQLAlchemy ORM tabloları ve indeksler
│   ├── repositories/
│   │   └── contact_repo.py             # Async PostgreSQL sorguları, ON CONFLICT, SKIP LOCKED
│   ├── services/
│   │   ├── enrichment_base.py          # Harici doğrulama/zenginleştirme arayüzleri
│   │   ├── extractor_service.py        # Framework bağımsız çıkarım orkestratörü
│   │   ├── js_detector.py              # SPA/JS fallback tespiti ve crawl_mode çözümleyici
│   │   ├── normalizers.py              # E-posta, E.164 telefon, WhatsApp ve URL temizleyiciler
│   │   ├── pipeline_service.py         # Oturum koordinasyonu ve izole engine yönetimi
│   │   └── strategies.py               # ExtractionStrategy & PersonExtractionStrategy sınıfları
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
* Python **3.11+** (Python 3.14 ile test edilmiştir)
* PostgreSQL **15+**

### Adımlar

```bash
# 1. Repoyu klonla ve sanal ortam oluştur
git clone https://github.com/curious-user-sys/b2b-contact-pipeline.git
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

### 1. Tekil Şirket Taraması

```bash
# Varsayılan hibrit mod (Scrapy + boş SPA sayfalarında otomatik Crawl4AI fallback)
python -m scrapy crawl company_site \
  -a company_name="Ornek GmbH" \
  -a url="https://ornek-sirket.de" \
  -a country_code="DE"

# Yalnızca HTTP (fallback kapalı)
python -m scrapy crawl company_site -a url="https://ornek-sirket.de" -a crawl_mode=scrapy

# Doğrudan tarayıcı (JS/SPA siteler için)
python -m scrapy crawl company_site -a url="https://ornek-spa.de" -a crawl_mode=crawl4ai
```

### 2. Çoklu Thread Worker Runner (Kuyruk Tüketimi)

```bash
# 4 paralel worker thread, her biri tek turda 2 şirket alır
python -m app.crawlers.worker --workers 4 --batch-size 2 --crawl-mode auto

# Kuyruk boşalsa bile sürekli yeni iş bekleme (daemon/poll) modu
python -m app.crawlers.worker --workers 2 --batch-size 2 --poll --poll-interval 5
```

### 3. Streaming Dışa Aktarım (CSV & JSONL)

```bash
python -m app.exports.exporter --output-dir exports
```

Çıktılar `exports/b2b_contacts.csv` ve `exports/b2b_contacts.jsonl` yollarına UTF-8 olarak yazılır.

---

## Testler

Tüm testler dış internete çıkmadan yerel sahte HTTP sunucuları ve PostgreSQL üzerinde çalışır:

```bash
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

## Yol Haritası (Planlanan Modüller)

* **PDF Ayrıştırma (`Docling`):** Katalog ve faaliyet raporlarından metin çıkarıp doğrudan `ContactExtractorService` hattına besleme.
* **Yerel NER (`GLiNER ONNX`):** `PersonExtractionStrategy` arayüzünün ikinci stratejisi olarak düz metinden karar verici kişi/unvan çıkarımı.
* **Harici Doğrulama & Zenginleştirme:** `app/services/enrichment_base.py` arayüzleri üzerine `BounceBan`, `LeadMagic` vb. sağlayıcı entegrasyonları.