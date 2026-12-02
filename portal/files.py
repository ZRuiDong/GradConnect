import re
from pathlib import Path
from urllib.parse import quote
from django.conf import settings
from django.http import FileResponse, Http404, HttpResponse, HttpResponseRedirect, StreamingHttpResponse
from django.utils.http import content_disposition_header

from gradconnect.oss_storage import OSSMediaStorage


def send_private_file(request, field, content_type, filename, download=False):
    if not field:
        raise Http404("文件不存在。")

    disposition = content_disposition_header(download, Path(filename).name)
    if isinstance(field.storage, OSSMediaStorage):
        try:
            return send_oss_file(request, field, content_type, disposition)
        except FileNotFoundError as error:
            raise Http404("文件不存在。") from error

    if not field.storage.exists(field.name):
        raise Http404("文件不存在。")
    if settings.USE_X_ACCEL_REDIRECT:
        response = HttpResponse(content_type=content_type)
        response["X-Accel-Redirect"] = "/_protected/" + quote(field.name, safe="/")
    else:
        range_header = request.headers.get("Range") if content_type == "video/mp4" else None
        if range_header:
            size = field.size
            bounds = parse_byte_range(range_header, size)
            if bounds is None:
                return invalid_range(size)
            start, end = bounds

            def chunks():
                with field.open("rb") as stream:
                    stream.seek(start)
                    remaining = end - start + 1
                    while remaining:
                        block = stream.read(min(65536, remaining))
                        if not block:
                            break
                        remaining -= len(block)
                        yield block
            response = StreamingHttpResponse(chunks() if request.method != "HEAD" else [], status=206, content_type=content_type)
            response["Content-Range"] = f"bytes {start}-{end}/{size}"
            response["Content-Length"] = end - start + 1
        else:
            response = FileResponse(field.open("rb"), content_type=content_type)
    return set_file_headers(response, content_type, disposition)


class OSSResponseBody:
    def __init__(self, body):
        self.body = body

    def __iter__(self):
        return self.body.iter_bytes(block_size=65536)

    def close(self):
        self.body.close()


def send_oss_file(request, field, content_type, disposition):
    storage = field.storage
    metadata = storage.stat(field.name)
    size = metadata.content_length
    byte_range = None
    if content_type == "video/mp4" and (range_header := request.headers.get("Range")):
        byte_range = parse_byte_range(range_header, size)
        if byte_range is None:
            return invalid_range(size)

    if content_type == "video/mp4" and storage.video_host and request.method == "GET":
        return HttpResponseRedirect(storage.signed_video_url(field.name, disposition),
                                    preserve_request=True, content_type=content_type)

    status = 206 if byte_range else 200
    length = byte_range[1] - byte_range[0] + 1 if byte_range else size
    if request.method == "HEAD":
        response = HttpResponse(status=status, content_type=content_type)
    else:
        obj = storage.download(field.name, metadata, byte_range=byte_range)
        if obj.content_length != length:
            obj.body.close()
            raise OSError("OSS 返回的文件长度不符。")
        response = StreamingHttpResponse(OSSResponseBody(obj.body), status=status, content_type=content_type)

    response["Content-Length"] = length
    if byte_range:
        start, end = byte_range
        response["Content-Range"] = f"bytes {start}-{end}/{size}"
    return set_file_headers(response, content_type, disposition)


def set_file_headers(response, content_type, disposition):
    response["Content-Disposition"] = disposition
    response["X-Content-Type-Options"] = "nosniff"
    if content_type == "video/mp4":
        response["Accept-Ranges"] = "bytes"
    return response


def parse_byte_range(header, size):
    match = re.fullmatch(r"bytes=([0-9]{0,20})-([0-9]{0,20})", header)
    if not match or not any(match.groups()):
        return None
    first, last = match.groups()
    if first:
        start, end = int(first), min(int(last) if last else size - 1, size - 1)
    else:
        start, end = max(0, size - int(last)), size - 1
    if start > end:
        return None
    return start, end


def invalid_range(size):
    response = HttpResponse(status=416)
    response["Content-Range"] = f"bytes */{size}"
    return response
