"""獨立、禁止連網的本機 OCR 工作；辨識結果按圖檔雜湊保存。"""
import ctypes
import json
import os
from pathlib import Path
import sqlite3
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
MODEL_ID = 'rapidocr-3.10.0-ppocrv6-small'


PENDING = """SELECT a.sha256,MIN(a.relative_path) FROM attachment_versions a LEFT JOIN image_ocr o ON a.sha256=o.image_hash
    WHERE a.kind IN ('original_image','thumbnail_image') AND (o.image_hash IS NULL OR o.model_id!=?
      OR (o.state='error' AND o.updated_at<?)) GROUP BY a.sha256"""


def parameters():
    return MODEL_ID, int(time.time() * 1000) - 86400000


def deny_network(event, arguments):
    if event in ('socket.connect', 'socket.getaddrinfo', 'socket.bind'):
        raise PermissionError('OCR_NETWORK_DISABLED')


def create_engine():
    # 不接受 URL，也不讓函式庫在缺少模型時自動下載。
    sys.addaudithook(deny_network)
    from rapidocr import RapidOCR
    from rapidocr.utils.download_file import DownloadFile
    def no_download(*args, **kwargs):
        raise PermissionError('OCR_MODEL_DOWNLOAD_DISABLED')
    DownloadFile.run = no_download
    models = ROOT / 'models/ocr'
    names = {'Det': 'PP-OCRv6_det_small.onnx', 'Rec': 'PP-OCRv6_rec_small.onnx',
             'Cls': 'ch_ppocr_mobile_v2.0_cls_mobile.onnx'}
    parameters = {'Global.log_level': 'error', 'EngineConfig.onnxruntime.intra_op_num_threads': 2,
                  'EngineConfig.onnxruntime.inter_op_num_threads': 1}
    for task, name in names.items():
        path = models / name
        if not path.is_file():
            raise FileNotFoundError('OCR_LOCAL_MODEL_MISSING')
        parameters[task + '.model_path'] = str(path)
    return RapidOCR(params=parameters)


def recognize(engine, path):
    # GIF 取至多 12 個等距影格；保存本體不變，只供辨識使用。
    from PIL import Image
    import numpy as np
    lines = []
    with Image.open(path) as image:
        count = getattr(image, 'n_frames', 1)
        indices = sorted({round(i * (count - 1) / max(1, min(count, 12) - 1)) for i in range(min(count, 12))})
        for index in indices:
            image.seek(index)
            result = engine(np.array(image.convert('RGB'))[:, :, ::-1].copy())
            for text, score in zip(result.txts or (), result.scores or ()):
                if score >= 0.5 and text.strip() and text not in [line['text'] for line in lines]:
                    lines.append({'text': text, 'confidence': float(score), 'frame': index})
    return '\n'.join(line['text'] for line in lines), lines


def run():
    kernel = ctypes.windll.kernel32
    kernel.CreateMutexW(None, False, 'Local\\LineMessageArchiveOCR')
    if kernel.GetLastError() == 183:
        return
    connection = sqlite3.connect(ROOT / 'data/messages.sqlite', timeout=30)
    engine = None
    for digest, relative in connection.execute(PENDING, parameters()).fetchall():
        config = json.loads((ROOT / 'config/archive-settings.json').read_text(encoding='utf-8-sig'))
        if not config['enabled'] or not config.get('ocr_enabled', True):
            break
        engine = engine or create_engine()
        try:
            text, lines = recognize(engine, ROOT / 'data' / relative)
            result = (text, 'done', json.dumps(lines, ensure_ascii=False), int(time.time() * 1000), None)
        except Exception as error:
            result = ('', 'error', '[]', int(time.time() * 1000), type(error).__name__)
        with connection:
            connection.execute('INSERT OR REPLACE INTO image_ocr VALUES (?,?,?,?,?,?,?)', (digest, MODEL_ID, *result))
            connection.execute('''INSERT OR REPLACE INTO message_ocr
                SELECT message_id,group_concat(text,char(10)) FROM (
                  SELECT DISTINCT a.message_id,o.text FROM attachment_versions a JOIN image_ocr o ON a.sha256=o.image_hash
                  WHERE o.state='done' AND o.text!='' AND a.message_id IN
                    (SELECT message_id FROM attachment_versions WHERE sha256=?) ORDER BY a.message_id,a.observed_at)
                GROUP BY message_id''', (digest,))


if __name__ == '__main__':
    run()
