import re
from datetime import timedelta
from functools import cached_property
from tarfile import TarInfo

from django.core.exceptions import ImproperlyConfigured, SuspiciousFileOperation, ValidationError
from django.core.files import File
from django.core.files.storage import Storage
from django.core.files.utils import validate_file_name
from django.core.validators import DomainNameValidator


class OSSMediaStorage(Storage):
    """Store private FileField content using an ECS instance role."""

    prefix = "media/"

    def __init__(self, bucket, region, role_name="", video_host=""):
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]{1,61}[a-z0-9]", bucket):
            raise ImproperlyConfigured("请设置有效的 OSS_MEDIA_BUCKET。")
        if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)+", region):
            raise ImproperlyConfigured("请设置有效的 OSS_MEDIA_REGION，例如 cn-hangzhou。")
        if video_host:
            try:
                DomainNameValidator(accept_idna=False)(video_host)
            except ValidationError as error:
                raise ImproperlyConfigured("OSS_VIDEO_HOST 必须是已绑定到 Bucket 的域名。") from error

        try:
            import alibabacloud_oss_v2 as oss
            from alibabacloud_credentials.client import Client as CredentialsClient
            from alibabacloud_credentials.models import Config as CredentialsConfig
        except ImportError as error:
            raise ImproperlyConfigured("请安装 requirements-oss.txt 中的 OSS 依赖。") from error

        self.oss = oss
        self.bucket = bucket
        self.region = region
        self.video_host = video_host
        credentials = CredentialsClient(CredentialsConfig(
            type="ecs_ram_role", role_name=role_name or None, disable_imds_v1=True,
        ))
        self.credentials_provider = oss.credentials.CredentialsProviderFunc(
            lambda: self._credentials(credentials),
        )

    def _credentials(self, client):
        credential = client.get_credential()
        return self.oss.credentials.Credentials(
            access_key_id=credential.access_key_id,
            access_key_secret=credential.access_key_secret,
            security_token=credential.security_token,
        )

    def _client(self, endpoint, *, use_cname=False):
        config = self.oss.config.load_default()
        config.region = self.region
        config.endpoint = endpoint
        config.use_cname = use_cname
        config.credentials_provider = self.credentials_provider
        return self.oss.Client(config)

    @cached_property
    def client(self):
        return self._client(f"https://oss-{self.region}-internal.aliyuncs.com")

    @cached_property
    def video_client(self):
        return self._client(f"https://{self.video_host}", use_cname=True)

    def _object_key(self, name):
        validate_file_name(name, allow_relative_path=True)
        if "\\" in name or any(part in {"", ".", ".."} for part in name.split("/")):
            raise SuspiciousFileOperation("无效的 OSS 文件路径。")
        return self.prefix + name

    def _read_object(self, operation, request, name):
        try:
            return operation(request)
        except self.oss.exceptions.OperationError as error:
            cause = error.unwrap()
            if isinstance(cause, self.oss.exceptions.ServiceError) and (
                cause.code == "NoSuchKey" or (cause.status_code == 404 and cause.code == "BadErrorResponse")
            ):
                raise FileNotFoundError(name) from error
            raise

    def _open(self, name, mode="rb"):
        if mode != "rb":
            raise ValueError("OSS 文件只能以 rb 模式打开，请使用 Storage.save 上传文件。")
        return File(self.client.open_file(self.bucket, self._object_key(name)), name)

    def _save(self, name, content):
        content.seek(0)
        self.client.put_object(self.oss.PutObjectRequest(
            bucket=self.bucket,
            key=self._object_key(name),
            content_length=content.size,
            content_type="application/octet-stream",
            cache_control="private, no-store",
            body=content,
        ))
        return name

    def stat(self, name):
        return self._read_object(self.client.head_object, self.oss.HeadObjectRequest(
            bucket=self.bucket, key=self._object_key(name),
        ), name)

    def size(self, name):
        return self.stat(name).content_length

    def exists(self, name):
        try:
            self.stat(name)
        except FileNotFoundError:
            return False
        return True

    def delete(self, name):
        self.client.delete_object(self.oss.DeleteObjectRequest(
            bucket=self.bucket, key=self._object_key(name),
        ))

    def download(self, name, metadata, *, byte_range=None):
        return self._read_object(self.client.get_object, self.oss.GetObjectRequest(
            bucket=self.bucket,
            key=self._object_key(name),
            if_match=metadata.etag,
            range_header=f"bytes={byte_range[0]}-{byte_range[1]}" if byte_range else None,
        ), name)

    def signed_video_url(self, name, disposition):
        return self.video_client.presign(self.oss.GetObjectRequest(
            bucket=self.bucket,
            key=self._object_key(name),
            response_content_type="video/mp4",
            response_content_disposition=disposition,
            response_cache_control="private, no-store",
        ), expires=timedelta(minutes=5)).url

    def backup_to(self, archive):
        pages = self.client.list_objects_v2_paginator().iter_page(self.oss.ListObjectsV2Request(
            bucket=self.bucket, prefix=self.prefix,
        ))
        for page in pages:
            for obj in page.contents or ():
                if obj.key.endswith("/"):
                    continue
                name = obj.key.removeprefix(self.prefix)
                entry = TarInfo(self._object_key(name))
                entry.mode = 0o640
                entry.mtime = int(obj.last_modified.timestamp())
                with self.open(name) as remote:
                    entry.size = remote.size
                    archive.addfile(entry, remote)
