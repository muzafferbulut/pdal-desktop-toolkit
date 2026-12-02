from PyQt5.QtCore import QObject, pyqtSignal
from core.render_utils import RenderUtils
import numpy as np
import traceback
import pdal
import json
import math
import os


class MergeWorker(QObject):
    # Sinyal yapısı: output_name, bounds, full_meta, summary_meta, vis_data, source_config
    finished = pyqtSignal(str, dict, dict, dict, dict, list)
    error = pyqtSignal(str)
    progress = pyqtSignal(int)

    def __init__(self, file_paths, output_name="Merged"):
        super().__init__()
        self.file_paths = file_paths
        self.output_name = output_name

    def _get_file_count(self, file_path):
        """
        Dosyanın nokta sayısını okur. Okuyamazsa sistemi korumak için 
        çok yüksek bir sayı döndürür.
        """
        try:
            # Sadece metadata okumak için count=0 ile pipeline kuruyoruz
            pipeline = pdal.Pipeline(json.dumps([
                {"type": "readers.las", "filename": file_path, "count": 0}
            ]))
            pipeline.execute()
            meta = json.loads(pipeline.metadata)
            
            m = meta.get("metadata", {})
            
            # Reader ismini dinamik bulmaya çalış ve count değerini al
            for key, val in m.items():
                if key.startswith("readers.") and "count" in val:
                    return val["count"]
            
            # Eğer standart yoldan bulamazsak güvenli taraf (seyreltme yapsın)
            return 100_000_000 

        except Exception:
            # Hata durumunda dosyayı çok büyük varsay ki seyreltme yapsın
            return 100_000_000 

    def run(self):
        try:
            self.progress.emit(10)
            
            # 1. Toplam nokta sayısını hesapla
            total_points = 0
            for path in self.file_paths:
                total_points += self._get_file_count(path)
            
            # 2. Step (atlama) değerini hesapla
            step = 1
            if total_points > RenderUtils.MAX_VISIBLE_POINTS:
                step = math.ceil(total_points / RenderUtils.MAX_VISIBLE_POINTS)
            
            # Güvenlik önlemi: Step 1 olsa bile nokta sayısı riskli seviyedeyse zorla
            if step == 1 and total_points > 5_000_000:
                 step = 5

            self.progress.emit(20)

            # 3. EXPORT için: Orijinal (Seyreltilmemiş) Konfigürasyon
            source_config = list(self.file_paths)
            source_config.append({"type": "filters.merge"})
            
            # 4. EKRAN (Display) için: Seyreltilmiş Konfigürasyon
            display_config = list(self.file_paths)
            display_config.append({"type": "filters.merge"})
            
            # Eğer step > 1 ise decimation filtresi ekle
            if step > 1:
                display_config.append({
                    "type": "filters.decimation",
                    "step": step
                })

            json_str = json.dumps(display_config)
            pipeline = pdal.Pipeline(json_str)

            self.progress.emit(-1) # İşlem süresi belirsiz
            
            # Pipeline'ı çalıştır
            count = pipeline.execute()

            self.progress.emit(70)
            
            # Verileri numpy array olarak al
            arrays = pipeline.arrays[0]
            
            extracted_data = {
                "X": arrays["X"],
                "Y": arrays["Y"],
                "Z": arrays["Z"],
                "count": count,
            }
            
            # Ek kanalları ekle
            dims = arrays.dtype.names
            if "Intensity" in dims:
                extracted_data["Intensity"] = arrays["Intensity"]
            if "Red" in dims:
                extracted_data["Red"] = arrays["Red"]
                extracted_data["Green"] = arrays["Green"]
                extracted_data["Blue"] = arrays["Blue"]
            if "Classification" in dims:
                extracted_data["Classification"] = arrays["Classification"]

            vis_data = extracted_data
            vis_data["status"] = True 
            
            # Sınırları (Bounds) hesapla
            if len(arrays["X"]) > 0:
                minx, maxx = float(np.min(arrays["X"])), float(np.max(arrays["X"]))
                miny, maxy = float(np.min(arrays["Y"])), float(np.max(arrays["Y"]))
                minz, maxz = float(np.min(arrays["Z"])), float(np.max(arrays["Z"]))
            else:
                minx, maxx, miny, maxy, minz, maxz = 0, 0, 0, 0, 0, 0

            bounds = {
                "minx": minx, "maxx": maxx,
                "miny": miny, "maxy": maxy,
                "status": True,
            }

            summary_metadata = {
                "points": count, 
                "total_original_points": total_points,
                "is_compressed": "N/A",
                "crs_name": "Merged CRS",
                "epsg": "N/A",
                "software_id": "PDAL Merge",
                "x_range": f"[{minx:.2f} to {maxx:.2f}]",
                "y_range": f"[{miny:.2f} to {maxy:.2f}]",
                "z_range": f"[{minz:.2f} to {maxz:.2f}]",
                "unit": "N/A",
                "status": True
            }

            full_metadata = {"metadata": pipeline.metadata}
            
            self.progress.emit(100)
            self.finished.emit(
                self.output_name, bounds, full_metadata, summary_metadata, vis_data, source_config
            )

        except Exception as e:
            self.error.emit(
                f"Merge operation failed: {str(e)}\n{traceback.format_exc()}"
            )