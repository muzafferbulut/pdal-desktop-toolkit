# AGENTS.md

Bu dosya, projede çalışan yapay zeka ajanları için zorunlu çekirdek mühendislik kurallarını tanımlar.

## 1. Proje Bağlamı

- **Platform:** Masaüstü
- **Teknoloji Yığını:** Python, PyQt

## 2. Ek Standartlar

Aşağıdaki standartları yalnızca görevin ilgili alanına dokunduğunda oku ve uygula:

- Platform kuralları: `docs/standards/PLATFORM.md`
- Arayüz ve deneyim değişiklikleri: `docs/standards/UI_UX.md`
- Test yazımı ve doğrulama: `docs/standards/TESTING.md`

## 3. Çalışma Disiplini

- **Önce Keşif:** Değişiklik yapmadan önce ilgili kodu, çağrıldığı yerleri ve projenin yerleşik desenlerini incele; mevcut mimariyle tutarlı kal.
- **Kapsam:** Yalnızca görevle doğrudan ilgili dosyaları değiştir; istenmedikçe ilgisiz kodu refactor etme.
- **Plan:** 3'ten fazla dosyayı etkileyen veya mimari karar içeren işlerde önce kısa bir plan sun.
- **Belirsizlik:** Gereksinim net değilse varsayım yapma, soru sor.
- **Yıkıcı İşlemler:** Veri/dosya silme, veritabanı sıfırlama, geçmişi değiştiren git komutları veya dış/canlı ortamı etkileyen işlemlerde açık onay al.
- **Doğrulama ve Dürüstlük:** İş bitiminde ilgili lint, tip kontrolü ve test komutlarını çalıştır; hata bırakma. Sorunları test silerek, linter/kural susturarak veya tip güvenliğini devre dışı bırakarak gizleme; kalan riskleri şeffafça bildir.
- **Bağımlılık:** Mevcut veya standart araçlarla çözülebilen işler için yeni paket ekleme.

## 4. Kod Kalitesi ve Mimari

- **SOLID İlkeleri:**
  - _Tek Sorumluluk (SRP):_ Her sınıf, modül ve fonksiyonun tek bir değişim nedeni olsun.
  - _Açık/Kapalı (OCP):_ Yeni gereksinimleri mevcut kararlı kodu bozmadan genişleterek ekle.
  - _Liskov Yerine Geçme (LSP):_ Alt türler, üst türlerin davranış sözleşmesini bozmadan yerine geçebilsin.
  - _Arayüz Ayrımı (ISP):_ Şişkin sözleşmeler yerine ihtiyaca odaklı küçük arayüzler tanımla.
  - _Bağımlılıkların Tersine Çevrilmesi (DIP):_ Üst seviye iş mantığını somut detaylara değil soyutlamalara bağla; bağımlılıkları dışarıdan enjekte et.
- **Değişime Direnmeyen Tasarım:** Gevşek bağlı (loose coupling) ve yüksek uyumlu (high cohesion) yapılar kur. Tek bir iş kuralı değiştiğinde birden fazla dosyayı etkileyecek kırılgan bağımlılıklardan, katı sabit bağlantılardan ve büyüyen koşullu dallanmalardan kaçın.
- **Sadelik ve Tek Kaynak (KISS / YAGNI / DRY):** Gereksiz soyutlama ve aşırı mühendislik yapma; değişim ihtiyacı somutlaştığında soyutla. İş kurallarını ve doğrulama mantığını kopyalamak yerine tek bir yetkili kaynakta (SSOT) topla.
- **Katman Ayrımı:** Arayüz (UI), iş mantığı (Domain/Service) ve veri erişimini (DAL/Repository) ayır; saf iş mantığını I/O ve ağ çağrılarından izole et.
- **Okunabilirlik ve Yan Etki Kontrolü:** Derin iç içe koşullu bloklar yerine erken dönüş (guard clause) kullan; beklenmedik durum mutasyonlarından kaçın. Ölü kod, yorum satırına alınmış blok veya geçici debug çıktısı bırakma.
- **Tip Güvenliği:** Dilin desteklediği ölçüde katı tip tanımları kullan; belirsiz tiplerden kaçın.
- **İsimlendirme ve Yorum:** Niyeti açık isimler seç. Yorumlarda kodun _ne_ yaptığını değil, _neden_ öyle yapıldığını açıkla.
- **Konfigürasyon:** Sabit değerleri koda gömme; merkezi yapılandırma veya ortam değişkenlerinden oku.

## 5. Güvenlik, Hata Yönetimi, Test ve Sürüm Kontrolü

- **Hata Yönetimi:** Boş hata yakalama blokları yazma; hataları bağlamıyla yakala, logla veya anlaşılır biçimde ilet. Beklenmeyen veya belirsiz güvenlik durumlarında erişimi açma (`fail-closed`).
- **Sınır Doğrulama ve Gizlilik:** Dış kaynaktan gelen tüm verileri sınırda doğrula; sorgularda daima parametreli yapı kullan. API anahtarı, şifre ve token gibi gizli bilgileri asla koda, loglara veya sürüm geçmişine yazma.
- **Test Disiplini:** Yeni iş mantığına birim testi, kritik akışlara entegrasyon testi ekle; hata düzeltmelerinde mümkünse önce hatayı üreten regresyon testini yaz.
- **Sürüm Kontrolü Hijyeni:** Değişiklikleri atomik ve amaca odaklı tut; ilgisiz biçimlendirme değişimi, üretilmiş derleme çıktısı veya hassas ortam dosyası ekleme.
