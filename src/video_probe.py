"""隔離原生影片解碼器；只接受記憶體內 MP4／WebM，不接受路徑或 URL。"""
import io
import json
import sys


def probe(data):
    import av
    if data[4:8] != b'ftyp' and not data.startswith(b'\x1a\x45\xdf\xa3'):
        raise ValueError('UNSUPPORTED_VIDEO_CONTAINER')
    with av.open(io.BytesIO(data), mode='r', options={'protocol_whitelist':'pipe','format_whitelist':'mov,matroska,webm'}) as container:
        streams = list(container.streams.video)
        if len(streams) != 1:
            raise ValueError('UNSUPPORTED_VIDEO_STREAMS')
        stream = streams[0]
        declared = float(container.duration / av.time_base) if container.duration is not None else None
        if declared is not None and declared > 15:
            return declared
        start = end = None
        count = 0
        for frame in container.decode(stream):
            if frame.pts is None or frame.time_base is None:
                raise ValueError('VIDEO_TIMING_MISSING')
            timestamp = float(frame.pts * frame.time_base)
            duration = float(frame.duration * frame.time_base) if frame.duration else (1 / float(stream.average_rate) if stream.average_rate else 0)
            if duration <= 0:
                raise ValueError('VIDEO_TIMING_MISSING')
            start = timestamp if start is None else min(start,timestamp)
            end = max(end or timestamp,timestamp+duration)
            count += 1
            if count > 15000:
                raise ValueError('VIDEO_FRAME_LIMIT')
            if end-start > 15:
                return end-start
        if not count:
            raise ValueError('VIDEO_NOT_DECODABLE')
        result=max(end-start,declared or 0)
        if result<=0:
            raise ValueError('VIDEO_TIMING_MISSING')
        return result


if __name__ == '__main__':
    from local_ocr import deny_network
    sys.addaudithook(deny_network)
    try:
        data=sys.stdin.buffer.read(128*1024*1024+1)
        if len(data)>128*1024*1024:
            raise ValueError('VIDEO_SIZE_LIMIT')
        print(json.dumps({'duration':probe(data)}))
    except Exception:
        print(json.dumps({'state':'unverified'}))
        sys.exit(1)
