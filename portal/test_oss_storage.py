import io
import tarfile
from importlib.util import find_spec
from types import SimpleNamespace
from unittest import skipUnless
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

from django.conf import settings
from django.core.files.storage import default_storage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from .models import Conversation, MessageAttachment, User, Video


@skipUnless(find_spec("alibabacloud_oss_v2") and find_spec("alibabacloud_credentials"), "未安装 OSS 可选依赖")
class OSSStorageTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = User.objects.create(username="oss-owner", full_name="上传学生")
        cls.other = User.objects.create(username="oss-other", full_name="其他学生")
        cls.admin = User.objects.create(username="oss-admin", full_name="管理员", is_staff=True)
        cls.thread = Conversation.objects.create(student=cls.owner, subject="附件咨询")

    def setUp(self):
        credential_client = patch("alibabacloud_credentials.client.Client")
        credential_client.start()
        self.addCleanup(credential_client.stop)
        storage_settings = self.settings(STORAGES={**settings.STORAGES, "default": {
            "BACKEND": "gradconnect.oss_storage.OSSMediaStorage",
            "OPTIONS": {"bucket": "gradconnect-test", "region": "cn-hangzhou", "role_name": "TestRole"},
        }}, USE_X_ACCEL_REDIRECT=True)
        storage_settings.enable()
        self.addCleanup(storage_settings.disable)
        self.api = Mock()
        self.objects = {}
        self.api.head_object.side_effect = self.head_object
        self.api.get_object.side_effect = self.get_object
        self.api.put_object.side_effect = self.put_object
        self.api.delete_object.side_effect = lambda request: self.objects.pop(request.key)
        default_storage.client = self.api
        self.client.force_login(self.owner)

    def head_object(self, request):
        if request.key not in self.objects:
            error = default_storage.oss.exceptions
            cause = error.ServiceError(code="NoSuchKey", status_code=404, request_id="test",
                                       message="Missing test object", ec="", timestamp="", request_target="")
            raise error.OperationError(name="HeadObject", error=cause)
        return SimpleNamespace(content_length=len(self.objects[request.key]), etag='"test-etag"')

    def put_object(self, request):
        data = request.body.read()
        self.assertEqual(len(data), request.content_length)
        self.objects[request.key] = data

    def get_object(self, request):
        data = self.objects[request.key]
        if request.range_header:
            start, end = map(int, request.range_header.removeprefix("bytes=").split("-"))
            data = data[start:end + 1]
        body = Mock()
        body.iter_bytes.side_effect = lambda **kwargs: iter([data])
        return SimpleNamespace(body=body, content_length=len(data))

    def test_consultation_upload_and_download_enforce_existing_permissions(self):
        detail = reverse("consultation_detail", args=[self.thread.pk])
        data = b"<p>treat as an attachment</p>"
        self.assertRedirects(self.client.post(detail, {
            "body": "追加附件", "attachments": SimpleUploadedFile("材料.html", data),
        }), detail)
        item = MessageAttachment.objects.get()
        self.assertEqual(self.objects, {f"media/{item.file.name}": data})
        url = reverse("consultation_file", args=[self.thread.pk, item.pk])
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "application/octet-stream")
        self.assertTrue(response["Content-Disposition"].startswith("attachment;"))
        self.assertEqual(response["Cache-Control"], "private, no-store")
        self.assertEqual(b"".join(response.streaming_content), data)
        response.close()
        self.assertNotIn("X-Accel-Redirect", response)
        self.api.reset_mock()
        self.client.force_login(self.other)
        self.assertEqual(self.client.get(url).status_code, 404)
        self.api.head_object.assert_not_called()
        self.api.get_object.assert_not_called()

    def test_failed_consultation_transaction_deletes_only_the_new_object(self):
        detail = reverse("consultation_detail", args=[self.thread.pk])
        with patch("portal.inbox.deliver", side_effect=RuntimeError("test rollback")):
            with self.assertRaises(RuntimeError):
                self.client.post(detail, {
                    "body": "追加附件", "attachments": SimpleUploadedFile("材料.txt", b"details"),
                })
        self.assertEqual(self.objects, {})
        self.assertFalse(MessageAttachment.objects.exists())
        self.api.delete_object.assert_called_once()

    def test_existing_video_plays_from_oss_with_range_and_uses_a_signed_link_when_enabled(self):
        item = Video.objects.create(title="历史视频", uploaded_by=self.admin, file="video/existing.mp4")
        key = "media/video/existing.mp4"
        self.objects[key] = b"0123456789"
        url = reverse("video_file", args=[item.pk])
        response = self.client.get(url, HTTP_RANGE="bytes=-3")
        self.assertEqual(response.status_code, 206)
        self.assertEqual(response["Content-Range"], "bytes 7-9/10")
        self.assertEqual(b"".join(response.streaming_content), b"789")
        self.assertEqual(self.api.get_object.call_args.args[0].range_header, "bytes=7-9")
        response.close()
        self.api.get_object.reset_mock()
        self.assertEqual(self.client.head(url)["Content-Length"], "10")
        self.assertEqual(self.client.get(url, HTTP_RANGE="bytes=100-").status_code, 416)
        self.api.get_object.assert_not_called()

        default_storage.video_host = "media.example.edu"
        default_storage.credentials_provider = default_storage.oss.credentials.StaticCredentialsProvider(
            "test-key", "test-secret", "test-token",
        )
        response = self.client.get(url)
        self.assertEqual(response.status_code, 307)
        signed = urlsplit(response["Location"])
        self.assertEqual((signed.netloc, signed.path), ("media.example.edu", f"/{key}"))
        expires = int(parse_qs(signed.query)["x-oss-expires"][0])
        self.assertTrue(295 <= expires <= 300)
        item.is_deleted = True
        item.save(update_fields=["is_deleted"])
        self.assertEqual(self.client.get(url).status_code, 404)

    def test_backup_streams_objects_under_the_existing_media_path(self):
        key = "media/video/video.mp4"
        self.api.list_objects_v2_paginator.return_value.iter_page.return_value = [
            SimpleNamespace(contents=[SimpleNamespace(key="media/"),
                                      SimpleNamespace(key=key, last_modified=timezone.now())]),
        ]
        self.api.open_file.return_value = io.BytesIO(b"video file")
        data = io.BytesIO()
        with tarfile.open(fileobj=data, mode="w:gz") as archive:
            default_storage.backup_to(archive)
        data.seek(0)
        with tarfile.open(fileobj=data, mode="r:gz") as archive:
            self.assertEqual(archive.getnames(), [key])
            self.assertEqual(archive.extractfile(key).read(), b"video file")
