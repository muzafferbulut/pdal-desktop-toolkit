from PyQt5.QtCore import QThread, pyqtSignal, QObject
from sqlalchemy import text, create_engine
from core.render_utils import RenderUtils
from core.geo_utils import GeoUtils
import numpy as np
import pdal
import json
import math
import os
import uuid

class DbWorkerSignals(QObject):
    finished = pyqtSignal(object)
    error = pyqtSignal(str)
    progress = pyqtSignal(int)
    item_finished = pyqtSignal(str)


class DbImportWorker(QThread):

    def __init__(
        self,
        files: list,
        conn_info,
        schema,
        table,
        srid=None,
    ):
        super().__init__()
        self.files = files
        self.conn_info, self.schema, self.table = (
            conn_info,
            schema,
            table,
        )
        self.srid = srid
        self.signals = DbWorkerSignals()

    def run(self):
        total_files = len(self.files)
        success_count = 0
        
        conn_str = f"host={self.conn_info['host']} port={self.conn_info['port']} dbname={self.conn_info['dbname']} user={self.conn_info['user']} password={self.conn_info['password']}"
        url = f"postgresql://{self.conn_info['user']}:{self.conn_info['password']}@{self.conn_info['host']}:{self.conn_info['port']}/{self.conn_info['dbname']}"

        base_writer_config = {
            "type": "writers.pgpointcloud",
            "connection": conn_str,
            "table": self.table,
            "schema": self.schema,
            "column": "patch",
            "compression": "dimensional",
            "overwrite": False,
        }
        chipper = {"type": "filters.chipper", "capacity": 1000}

        for i, file_path in enumerate(self.files):
            source_name = os.path.basename(file_path)
            
            current_srid = self.srid
            if not current_srid:
                try:
                    meta_pipeline = pdal.Pipeline(json.dumps([
                        {"type": "readers.las", "filename": file_path, "count": 5}
                    ]))
                    meta_pipeline.execute()
                    meta = meta_pipeline.metadata
                    
                    readers_meta = meta.get("metadata", {}).get("readers.las", {})
                    wkt = readers_meta.get("srs", {}).get("wkt")
                    if not wkt:
                        wkt = readers_meta.get("spatialreference")
                    
                    if wkt:
                        crs_info = GeoUtils.parse_crs_info(wkt)
                        if crs_info.get("epsg"):
                            current_srid = crs_info.get("epsg")
                except Exception:
                    pass

            try:
                def create_pipeline(use_srid=True):
                    w_conf = base_writer_config.copy()
                    if use_srid and current_srid:
                        w_conf["srid"] = str(current_srid)
                    
                    reader_config = {"type": "readers.las", "filename": file_path}
                    pipeline_stages = [reader_config, chipper, w_conf]
                    return pdal.Pipeline(json.dumps(pipeline_stages))
                
                try:
                    pipeline = create_pipeline(use_srid=True)
                    pipeline.execute()
                except RuntimeError as e:
                    err_msg = str(e).lower()
                    if "pcid" in err_msg and "consistent" in err_msg:
                        engine = create_engine(url)
                        with engine.connect() as conn:
                            conn.execute(text(f'ALTER TABLE "{self.schema}"."{self.table}" ALTER COLUMN patch TYPE public.pcpatch'))
                            conn.commit()
                        pipeline.execute()
                    elif "pcid is zero" in err_msg:
                        pipeline = create_pipeline(use_srid=False)
                        pipeline.execute()
                    else:
                        raise e

                engine = create_engine(url)
                with engine.connect() as conn:
                    conn.execute(
                        text(
                            f'UPDATE "{self.schema}"."{self.table}" SET source = :s WHERE source IS NULL'
                        ),
                        {"s": source_name},
                    )
                    
                    conn.commit()
                
                success_count += 1
                self.signals.item_finished.emit(file_path)

            except Exception as e:
                self.signals.error.emit(f"Error importing {source_name}: {str(e)}")

            progress = int(((i + 1) / total_files) * 100)
            self.signals.progress.emit(progress)

        self.signals.finished.emit(
            f"Batch import completed. {success_count}/{total_files} files imported."
        )


class DbLoadWorker(QThread):

    def __init__(self, conn_info, schema, table, where_clause=""):
        super().__init__()
        self.conn_info, self.schema, self.table, self.where = (
            conn_info,
            schema,
            table,
            where_clause,
        )
        self.signals = DbWorkerSignals()

    def run(self):
        temp_view_name = None
        try:
            self.signals.progress.emit(-1)
            url = f"postgresql://{self.conn_info['user']}:{self.conn_info['password']}@{self.conn_info['host']}:{self.conn_info['port']}/{self.conn_info['dbname']}"
            engine = create_engine(url)
            
            total_points = 0
            detected_pcid = None

            with engine.connect() as conn:
                where_sql = f"WHERE {self.where}" if self.where else ""
                query = text(f'SELECT sum(PC_NumPoints(patch)) FROM "{self.schema}"."{self.table}" {where_sql}')
                result = conn.execute(query).scalar()
                if result:
                    total_points = int(result)
                
                try:
                    pcid_q = text(f'SELECT pcid FROM "{self.schema}"."{self.table}" LIMIT 1')
                    res = conn.execute(pcid_q).scalar()
                    if res:
                        detected_pcid = int(res)
                except Exception:
                    pass

            target_points = RenderUtils.MAX_VISIBLE_POINTS
            step = 1
            
            if total_points > target_points:
                step = math.ceil(total_points / target_points)
            
            if step < 1: 
                step = 1

            read_table = self.table

            if detected_pcid:
                temp_view_name = f"v_{uuid.uuid4().hex[:8]}"
                create_view_sql = text(f"""
                    CREATE OR REPLACE VIEW "{self.schema}"."{temp_view_name}" AS 
                    SELECT patch::pcpatch({detected_pcid}) as patch 
                    FROM "{self.schema}"."{self.table}"
                """)
                with engine.connect() as conn:
                    conn.execute(create_view_sql)
                    conn.commit()
                read_table = temp_view_name

            config = {
                "type": "readers.pgpointcloud",
                "schema": self.schema,
                "table": read_table,
                "column": "patch",
                "where": self.where,
                "connection": f"host={self.conn_info['host']} port={self.conn_info['port']} dbname={self.conn_info['dbname']} user={self.conn_info['user']} password={self.conn_info['password']}",
            }
            
            pipeline = pdal.Pipeline(
                json.dumps([config, {"type": "filters.decimation", "step": step}])
            )
            pipeline.execute()

            if not pipeline.arrays:
                raise Exception("No points found for the given query.")

            arrays = pipeline.arrays[0]
            data_dict = {}
            for name in arrays.dtype.names:
                data_dict[name] = arrays[name]
            
            data_dict["count"] = len(arrays)
            
            raw_meta = pipeline.metadata.get("metadata", {})
            reader_meta = raw_meta.get("readers.pgpointcloud", {})
            wkt = reader_meta.get("srs", {}).get("wkt")

            if not wkt:
                wkt = reader_meta.get("spatialreference")
            
            source_epsg = None
            if wkt:
                crs_info = GeoUtils.parse_crs_info(wkt)
                source_epsg = crs_info.get("epsg")

            minx, maxx = float(np.min(data_dict["X"])), float(np.max(data_dict["X"]))
            miny, maxy = float(np.min(data_dict["Y"])), float(np.max(data_dict["Y"]))
            minz, maxz = 0.0, 0.0
            if "Z" in data_dict:
                 minz, maxz = float(np.min(data_dict["Z"])), float(np.max(data_dict["Z"]))

            raw_bounds = {
                "minx": minx, "maxx": maxx,
                "miny": miny, "maxy": maxy,
                "minz": minz, "maxz": maxz,
            }

            map_bounds = raw_bounds.copy()
            map_bounds["status"] = True

            if source_epsg:
                if str(source_epsg) != "4326":
                    transformed = GeoUtils.transform_bbox(raw_bounds, int(source_epsg), 4326)
                    if transformed.get("status"):
                        map_bounds.update(transformed)
                        map_bounds["minz"] = minz
                        map_bounds["maxz"] = maxz

            x_range = f"[{minx:.2f} to {maxx:.2f}]"
            y_range = f"[{miny:.2f} to {maxy:.2f}]"
            z_range = f"[{minz:.2f} to {maxz:.2f}]"

            summary_metadata = {
                "status": True,
                "points": len(arrays), 
                "total_points_db": total_points,
                "is_compressed": False,
                "crs_name": f"EPSG:{source_epsg}" if source_epsg else "Unknown",
                "epsg": source_epsg if source_epsg else "N/A", 
                "unit": "N/A",
                "software_id": "PostgreSQL/PointCloud",
                "x_range": x_range,
                "y_range": y_range,
                "z_range": z_range,
            }

            self.signals.progress.emit(100)
            self.signals.finished.emit(
                {
                    "data": data_dict,
                    "raw_metadata": pipeline.metadata,
                    "summary_metadata": summary_metadata,
                    "conn": self.conn_info,
                    "bounds": map_bounds,
                    "table_info": f"{self.schema}.{self.table}",
                    "query_filter": self.where,
                }
            )
        except Exception as e:
            self.signals.progress.emit(0)
            self.signals.error.emit(str(e))
        finally:
            if temp_view_name:
                try:
                    with engine.connect() as conn:
                        conn.execute(text(f'DROP VIEW IF EXISTS "{self.schema}"."{temp_view_name}"'))
                        conn.commit()
                except:
                    pass


class DbQueryWorker(QThread):
    finished_success = pyqtSignal(object)
    finished_error = pyqtSignal(str)
    finished = pyqtSignal()

    def __init__(self, inspector, sql):
        super().__init__()
        self.inspector, self.sql = inspector, sql

    def run(self):
        try:
            res = self.inspector.execute_query(self.sql)
            if res["status"]:
                self.finished_success.emit(res["data"])
            else:
                self.finished_error.emit(res["error"])
        finally:
            self.finished.emit()