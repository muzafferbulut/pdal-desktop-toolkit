# Test ve Kalite Güvence Standartları

Bu doküman, otomatik testlerin kapsamı, güvenilirliği, izolasyonu ve sürdürülebilirliği için uyulması gereken temel mühendislik kurallarını tanımlar.

## 1. Test Stratejisi ve Kapsam

- **Test Piramidi ve Katman Odaklılık:** Saf iş mantığını hızlı birim testleriyle, servis/veritabanı/sözleşme sınırlarını entegrasyon testleriyle, yalnızca kritik kullanıcı akışlarını uçtan uca (E2E) testlerle doğrula.
- **Davranışı Test Et, Uygulamayı Değil:** Özel yardımcı fonksiyonlara veya iç uygulama detaylarına değil, dışa açık sözleşmeye, gözlemlenebilir çıktılara ve beklenen yan etkilere odaklan; refactoring sırasında kırılan kırılgan testlerden kaçın.
- **Sınır ve Hata Senaryoları:** Yalnızca mutlu yolu (happy path) değil; boş/geçersiz girdileri, sınır değerleri, yetkisiz erişimi, zaman aşımını ve hata kurtarma yollarını da test et.
- **Regresyon Disiplini:** Hata düzeltmelerinde mümkünse önce hatayı yeniden üreten başarısız bir test yaz, ardından düzeltmeyi uygulayıp testin geçtiğini doğrula.

## 2. İzolasyon ve Determinizm

- **Bağımsız Çalışma:** Testler birbirinin durumunu paylaşmamalı ve çalışma sırasına bağımlı olmamalı; her test kendi verisini oluşturup çalışma sonunda temizlemeli.
- **Deterministik Davranış:** Gerçek sistem saatine, rastgele değerlere, dış ağ erişimine veya sabit bekleme sürelerine (`sleep`) dayanma; zamanı, rastgeleliği ve dış saat/ağ bağımlılıklarını kontrol edilebilir soyutlamalarla yönet.
- **Temiz Test Verisi:** Okunabilir, minimum gerekli alanları içeren test üreticileri (factory/fixture) kullan; gerçek üretim verisini anonimleştirmeden test ortamına taşıma.

## 3. Bağımlılık ve Mock Disiplini

- **Ölçülü Mock Kullanımı:** Yalnızca gerçek sistem sınırlarını (harici API, e-posta, ödeme, saat vb.) sahte nesnelerle (mock/stub) izole et; test edilen birimin kendi mantığını veya iç bileşenlerini aşırı mock'layarak sahte güven oluşturma.
- **Gerçekçi Sınırlar ve Sözleşme Uyumu:** Mock yanıtlarını gerçek bağımlılık sözleşmeleriyle senkron tut; veritabanı veya kritik altyapı entegrasyonlarında mümkün olduğunca gerçekçi test ortamları (bellek içi veya izole test konteyneri) kullan.

## 4. Okunabilirlik, Hız ve Test Dürüstlüğü

- **Açık Yapı ve İsimlendirme:** Testleri Düzenle-Çalıştır-Doğrula (`Arrange-Act-Assert`) düzeninde kurgula; her test tek bir davranışı doğrulasın ve adı hangi koşulda ne beklendiğini açıkça ifade etsin.
- **Hız ve Çalışma Ayrımı:** Birim testlerini anında geri bildirim verecek kadar hafif ve hızlı tut; uzun süren entegrasyon ve E2E testlerini ayrı katmanlarda koştur.
- **Test Dürüstlüğü:** Başarısız bir testi geçirmek için doğrulama iddialarını (assertion) zayıflatma, testi atlama (`skip`) veya silme; üretim kodundaki ya da değişen gereksinimdeki kök nedeni düzelt.
