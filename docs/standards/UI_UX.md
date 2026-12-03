# UI / UX ve Görünüm Standartları

Bu doküman, arayüz geliştirmelerinde uyulması gereken genel tasarım, yerleşim, erişilebilirlik ve etkileşim ilkelerini tanımlar.

## 1. Yerleşim ve Bilgi Mimarisi

- **Çalışma Alanı Önceliği:** Ekranın en büyük bölümünü ana içerik veya çalışma yüzeyine ayır. Yardımcı panelleri (kenar çubuğu, alt panel, denetçi vb.) ihtiyaç duyulduğunda açılıp kapatılabilir ve boyutlandırılabilir kurgula.
- **Düşük Görsel Gürültü:** Üst araç çubuklarını ve menüleri kalabalıklaştırma. Bağlama özel sık kullanılan araçları ilgili çalışma yüzeyi üzerinde veya bağlam menülerinde sun.
- **Odaklanmış Diyaloglar:** Gereksiz buton kalabalığı yerine tek ve belirgin bir birincil eylem sun. Onay ve iptal akışlarını standart klavye etkileşimleriyle destekle.
- **Boş ve Hata Durumları:** Veri yokken, arama sonuçsuz kaldığında veya bir hata oluştuğunda ham teknik jargon ya da boş yüzey bırakma; kullanıcıyı bir sonraki adıma veya kurtarma eylemine (ör. yeniden dene) yönlendiren kısa, sade bir açıklama sun.

## 2. Tasarım Sistemi ve Görsel Tutarlılık

- **Tekil Tasarım Tokenları:** Renk (arka plan, panel, metin, ayraç, etkileşim, vurgu, durum), boşluk (spacing), köşe yarıçapı, gölge ve katman (z-index) değerlerini tek bir merkezi kaynaktan yönet; bileşenlerin içine dağınık ve çelişkili sabit değerler yazma.
- **Tema Bütünlüğü:** Açık ve koyu temaları tam kapsamlı destekle. Tema değişimi mevcut kullanıcı durumunu (açık öğeler, seçimler, form girdileri) sıfırlamadan tüm ana yüzeylere, diyaloglara ve yüzer panellere anında yansımalı.
- **İkonografi Birliği:** Uygulama genelinde tek ve tutarlı bir vektör ikon dili kullan; sistem emojileri ile vektör ikonları karıştırma. İkonları aktif temaya göre renklendir.
- **Tipografi Hiyerarşisi:** Genel arayüzde okunaklı sistem yazı tipleriyle net boyut kademeleri (gövde, menü/tablo, yardımcı etiket/rozet) uygula. Kod, ifade, koordinat veya teknik verilerde sabit genişlikli (monospace) yazı tipi kullan.
- **Kontrol Ölçeği ve Hizalama:** Girdi alanları, butonlar ve satır yükseklikleri için uygulama genelinde sınırlı ve tutarlı bir boyut ölçeği (ör. kompakt ve standart) belirle; hizalamayı koru.
- **Yerelleştirme ve Metin Dayanıklılığı:** Kullanıcıya görünen metinleri bileşenlere gömme; farklı dil uzunluklarına, yerel tarih/sayı/para birimi biçimlerine ve uzun metin taşmalarına (kısaltma ve tam metin ipucu) dayanıklı yerleşimler kur.

## 3. Etkileşim, Formlar ve Performans Hissi

- **Bloklamayan Tepkisellik:** Uzun süren işlemleri arayüzü dondurmadan arka planda yürüt. İlk yüklemelerde iskelet/yer tutucu (skeleton), arka plan işlerinde akıcı ilerleme göstergesi veya odak çalmayan, üzerine gelindiğinde zamanlayıcısı duraklayan bildirimler kullan.
- **Form Doğrulama ve Çift Gönderim Koruması:** Zorunlu alanları ve beklenen biçimleri baştan belirt; doğrulama hatalarını ilgili alanın yanında çözüm odaklı ve anlaşılır dille göster (kullanıcı yazmayı bitirmeden agresif hata verme). Gönderim sırasında eylemi kilitleyerek mükerrer gönderimi engelle.
- **Büyük Veri Akıcılığı:** Yüksek hacimli liste, ağaç ve tablolarda sanallaştırma (virtualization), talep üzerine yükleme (lazy loading) ve canlı aramalarda gecikmeli tetikleme (debounce) uygula. Gizli panellerin güncellemelerini görünür olana kadar ertele.
- **Durum Geri Bildirimi:** Seçili, eklenmiş, yükleniyor, devre dışı ve hata durumlarını görsel olarak net biçimde ayırt et.

## 4. Güvenli Veri Düzenleme ve Erişilebilirlik

- **Kaydedilmemiş Değişiklik Görünürlüğü:** Düzenleme yapılan yüzeylerde kaydedilmemiş durumları kullanıcıya açıkça işaret et.
- **Özet İnceleme ve Geri Alma:** Kritik, toplu veya kalıcı yazma işlemlerinden önce özet inceleme/onay adımı ve geri alma (Undo/Redo veya tekil Revert) imkanı sağla.
- **Klavye ve Odak Yönetimi:** Tüm etkileşimli kontrollerde belirgin odak göstergesi (focus ring) ve tutarlı sekme (Tab) sırası sağla. Araç ipuçlarında (tooltip) varsa aktif klavye kısayolunu dinamik göster; kısayolları aranabilir ve çakışma kontrollü tut.
- **Kontrast, Ekran Okuyucu ve Hareket Tercihi:** Metin ve etkileşimli öğelerde yeterli renk kontrastını (WCAG AA) koru; durum bilgisini yalnızca renkle değil ikon veya metinle de ilet. Yalnızca ikon içeren kontroller ve dinamik bildirimler için erişilebilir etiketler sağla; sistemin "hareketi azalt" (reduced motion) tercihine saygı göster.
