# Masaüstü Platform Standartları

Bu doküman, masaüstü uygulamaları geliştirilirken uyulması gereken pencere yönetimi, yerel kaynak kullanımı, veri bütünlüğü ve masaüstü güvenliği kurallarını tanımlar.

## 1. Pencere Yönetimi ve İşletim Sistemi Uyumu

- **Çoklu Ekran ve Ölçekleme:** Farklı ekran çözünürlükleri, yüksek DPI ölçekleme ve çoklu monitör kurulumlarıyla uyumlu çalış. Son pencere boyutunu ve konumunu hatırlarken, bağlı olmayan veya ekran dışı kalan koordinatları güvenli alana çek.
- **Yerel Masaüstü Alışkanlıkları ve Erişilebilirlik:** Sürükle-bırak (drag & drop), sistem panosu, işletim sisteminin standart dosya seçici pencereleri ve platforma özgü temel klavye kısayollarını destekle. Tüm temel işlevleri fare olmadan klavyeyle kullanılabilir kıl; işletim sisteminin erişilebilirlik ağacına ve yüksek kontrast temalarına uyum sağla.
- **Örnek Yönetimi ve Dosya İlişkilendirme:** Uygulamanın tekil örnek (single instance) mi yoksa çoklu pencere/örnek mi desteklediğini net yönet; dosya yöneticisinden çift tıklama veya komut satırı argümanıyla dosya açma akışlarını sorunsuz işle.
- **Temiz Kapanış ve Çökme Kurtarma:** Uygulama kapatılırken kaydedilmemiş değişiklikler için kullanıcıdan onay al; arka plan işçilerini, açık dosya tutamaçlarını ve alt süreçleri (subprocess) temiz biçimde sonlandır. Uzun düzenleme oturumları için otomatik taslak kaydı ve beklenmedik kapanış sonrası kurtarma seçeneği sun.

## 2. Eşzamanlılık ve Kaynak Yönetimi

- **Ana UI İş Parçacığını Koru:** Dosya I/O, veritabanı erişimi, ağ çağrıları ve ağır hesaplamaları asla ana arayüz iş parçacığında yürütme; uzun süren tüm arka plan işlemlerine iptal edilebilirlik (cancellation) desteği ekle.
- **Kaynak, Bellek ve Uzun Çalışma Disiplini:** Açılan dosya tutamaçları, veritabanı bağlantıları, geçici dosyalar, olay dinleyicileri ve alt süreçlerin yaşam döngüsünü deterministik biçimde kapat; yetim (orphan) süreç veya bellek sızıntısı bırakma. Uzun süre açık kalan oturumlarda önbellek boyutlarını sınırla ve geçici dosyaları düzenli temizle.
- **Hızlı Açılış ve Ölçekli Okuma:** Açılışta zorunlu olmayan modülleri ve ağır kaynakları talep üzerine yükle; büyük yerel dosyaları tek seferde belleğe almak yerine akış (streaming) veya parça bazlı işle.
- **Yerel Log Döndürme ve Teşhis:** Yerel log dosyalarını boyut ve saklama süresi sınırıyla döndürerek (log rotation) diski doldurmasını engelle; çökme ve teşhis kayıtlarında hassas kullanıcı verisi bırakma.

## 3. Dosya Sistemi ve Yerel Veri Bütünlüğü

- **Platform Bağımsız Yollar:** Sabit dizin ayırıcıları veya varsayılan çalışma dizinleri kullanma; boşluk ve Unicode karakter içeren dosya yollarını güvenli yönet. Kullanıcı yapılandırma, önbellek ve veri dosyalarını çalıştırılabilir dosya klasörü yerine işletim sisteminin standart kullanıcı dizinlerinde tut.
- **Atomik Yazma ve Veri Koruma:** Dosya kayıtlarında veri bozulmasını önlemek için önce geçici dosyaya yazıp sonra atomik olarak değiştir; yerel veritabanı işlemlerini transaction bütünlüğü içinde yürüt.
- **Format Sürümleme ve Harici Değişiklik Farkındalığı:** Proje ve yapılandırma dosyalarına şema sürüm numarası ekle; format yükseltmelerinde geriye dönük uyumluluğu veya yükseltme öncesi otomatik yedeği sağla. Açık bir dosya dışarıdan değiştirildiğinde ya da silindiğinde sessizce üzerine yazma; kullanıcıya bilgi verip seçenek sun.
- **Dosya Erişim Dayanıklılığı:** Salt okunur dosyalar, yetersiz disk alanı, ağ sürücüsü kopmaları ve başka bir süreç tarafından kilitlenmiş dosyalar için anlaşılır hata yönetimi sağla.

## 4. Masaüstü Güvenliği ve Dağıtım

- **Güvenli Alt Süreç Çağrıları:** Harici komut veya araç çalıştırırken kabuk (shell) metin birleştirmesinden kaçın; argümanları güvenli parametre listesi olarak ilet.
- **Dış Dosya ve Yol Güvenliği:** Arşivlerden çıkarılan veya kullanıcı tarafından açılan proje dosyalarındaki yolları doğrula (path traversal koruması); güvenilmeyen dosyalardaki gömülü betik veya dış bağlantıları kullanıcı onayı olmadan çalıştırma.
- **Yerel Kimlik Bilgisi Koruması:** Veritabanı şifreleri, API anahtarları ve oturum belirteçlerini düz metin yapılandırma dosyalarında saklama; işletim sisteminin güvenli kimlik bilgisi deposunu (credential manager / keychain) kullan.
- **İmzalı Güncelleme, Asgari Ayrıcalık ve IPC:** Uygulama güncellemelerini yalnızca şifreli (HTTPS) ve kriptografik olarak imzalanmış paketlerle doğrula. Uygulamayı zorunlu olmadıkça yönetici/root yetkisiyle çalıştırma; yerel süreçler arası iletişim (IPC, localhost portları, named pipe) kullanılıyorsa yalnızca yerel ve yetkili çağrılara sınırla.
