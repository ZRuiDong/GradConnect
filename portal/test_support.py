import tempfile
from pathlib import Path
from unittest.mock import patch
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse
from types import SimpleNamespace
from urllib.parse import unquote
from xml.etree import ElementTree as ET
from .forms import ConversationForm, FAQForm
from .models import Audit, Conversation, FAQ, InquiryCategory, Message, MessageAttachment, User
from .watermarks import support_watermark


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class SupportTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = User.objects.create_user(username="support-manager", full_name="管理员", is_staff=True)
        cls.student = User.objects.create_user(username="20260011", full_name="学生甲")
        cls.other = User.objects.create_user(username="20260012", full_name="学生乙")
        cls.faq = FAQ.objects.create(question="补办校园卡", answer="到服务中心办理", category="campus", status="published", created_by=cls.admin)
        cls.draft = FAQ.objects.create(question="草稿问题", answer="未公开答复", category="campus", created_by=cls.admin)
        cls.thread = Conversation.objects.create(student=cls.student, subject="私人实习咨询", category="academic")
        Message.objects.create(conversation=cls.thread, author=cls.student, body="私人信息不能公开")

    def setUp(self):
        self.client.force_login(self.student)

    def test_exact_eight_shared_categories(self):
        self.assertEqual(list(InquiryCategory.labels), ["日常事务", "评奖评优", "新生入学", "离校手续", "党建", "后勤及校园管理", "教务", "其他"])
        self.assertEqual(list(ConversationForm.base_fields["category"].choices)[1:], list(InquiryCategory.choices))
        self.assertEqual(list(FAQForm.base_fields["category"].choices), list(InquiryCategory.choices))
        for name in ["faq_list", "consultation_list"]:
            response = self.client.get(reverse(name))
            for label in InquiryCategory.labels:
                self.assertContains(response, label)

    def test_support_entry_and_submodule_navigation(self):
        self.assertRedirects(self.client.get(reverse("support_home")), reverse("faq_list"))
        for name, subsection in [("faq_list", "faq"), ("consultation_list", "consultation")]:
            response = self.client.get(reverse(name))
            self.assertEqual(response.context["active_nav"], "support")
            self.assertEqual(response.context["active_subnav"], subsection)
            self.assertContains(response, 'aria-label="咨询回复子模块"')
            self.assertNotContains(response, "我的咨询")

    def test_public_faqs_visible_to_every_student_but_drafts_and_withdrawn_hidden(self):
        withdrawn = FAQ.objects.create(question="撤下问题", answer="撤下回答", category="campus", status="withdrawn", created_by=self.admin)
        for user in [self.student, self.other]:
            self.client.force_login(user)
            response = self.client.get(reverse("faq_list"), {"category": "campus", "status": "draft"})
            self.assertEqual(list(response.context["page_obj"]), [self.faq])
            for item in [self.draft, withdrawn]:
                self.assertEqual(self.client.get(reverse("faq_detail", args=[item.pk])).status_code, 404)
            self.assertContains(self.client.get(reverse("faq_detail", args=[self.faq.pk])), "到服务中心办理")

    def test_faq_category_and_answer_keyword_combination(self):
        response = self.client.get(reverse("faq_list"), {"category": "campus", "q": "服务中心"})
        self.assertEqual(list(response.context["page_obj"]), [self.faq])
        self.assertContains(response, "后勤及校园管理")
        self.assertEqual(len(self.client.get(reverse("faq_list"), {"category": "daily", "q": "服务中心"}).context["page_obj"]), 0)

    def test_admin_status_filter_and_invalid_filter(self):
        self.client.force_login(self.admin)
        response = self.client.get(reverse("faq_list"), {"category": "campus", "status": "draft"})
        self.assertEqual(list(response.context["page_obj"]), [self.draft])
        for params in [{"category": "invalid"}, {"status": "invalid"}, {"q": "a" * 201}]:
            self.assertEqual(len(self.client.get(reverse("faq_list"), params).context["page_obj"]), 0)

    def test_faq_management_tabs_and_deleting_only_withdrawn_answers(self):
        listing = reverse("faq_list")
        detail = reverse("faq_detail", args=[self.faq.pk])
        delete = reverse("faq_action", args=[self.faq.pk, "delete"])
        self.assertNotContains(self.client.get(listing), "官方问答发布状态")
        self.assertEqual(self.client.post(delete).status_code, 403)
        self.client.force_login(self.admin)
        page = self.client.get(listing)
        self.assertEqual(list(page.context["page_obj"]), [self.faq])
        self.assertEqual([tab["label"] for tab in page.context["status_tabs"]], ["已发布", "草稿", "已撤回"])
        self.assertNotContains(page, delete)
        self.assertEqual(self.client.post(delete).status_code, 404)
        self.client.post(reverse("faq_action", args=[self.faq.pk, "withdraw"]))
        self.assertFalse(list(self.client.get(listing).context["page_obj"]))
        self.assertContains(self.client.get(listing, {"status": "withdrawn"}), delete)
        self.assertContains(self.client.get(detail), 'data-confirm="删除后，本条官方问答将无法恢复。确认删除？"')
        self.assertEqual(self.client.get(delete).status_code, 405)
        self.assertRedirects(self.client.post(delete), listing + "?status=withdrawn")
        self.assertEqual(self.client.get(detail).status_code, 404)
        self.assertTrue(Audit.objects.filter(action="删除已撤回问答", target=f"portal.FAQ:{self.faq.pk}").exists())

    def test_category_links_and_pagination_keep_other_filters(self):
        self.client.force_login(self.admin)
        for index in range(14):
            FAQ.objects.create(question=f"分页问答{index}", answer="分页答案", category="daily", status="published", created_by=self.admin)
        response = self.client.get(reverse("faq_list"), {"category": "daily", "q": "分页", "status": "published", "page": 2})
        self.assertEqual(len(response.context["page_obj"]), 2)
        self.assertIn("category=daily", response.context["querystring"])
        for tab in response.context["category_tabs"]:
            self.assertIn("status=published", tab["url"])
            self.assertNotIn("page=", tab["url"])

    def test_consultation_category_required_and_saved_and_identity_cannot_be_forged(self):
        for category in ["", "invalid"]:
            response = self.client.post(reverse("consultation_create"), {"subject": "新问题", "body": "内容", "category": category})
            self.assertIn("category", response.context["form"].errors)
        response = self.client.post(reverse("consultation_create"), {"subject": "新问题", "body": "内容", "category": "party", "student": self.other.pk})
        self.assertEqual(response.status_code, 302)
        item = Conversation.objects.get(subject="新问题")
        self.assertEqual((item.category, item.student_id), ("party", self.student.pk))

    def test_consultation_marks_only_the_current_viewers_messages_as_their_own(self):
        colleague = User.objects.create(username="support-colleague", full_name="另一名管理员", is_staff=True)
        Message.objects.create(conversation=self.thread, author=self.admin, body="管理员回复")
        Message.objects.create(conversation=self.thread, author=colleague, body="另一名管理员补充")
        url = reverse("consultation_detail", args=[self.thread.pk])
        page = self.client.get(url)
        self.assertContains(page, 'class="message student-message message-self"', count=1)
        self.assertContains(page, 'class="message staff-message"', count=2)
        for admin in (self.admin, colleague):
            with self.subTest(admin=admin.username):
                self.client.force_login(admin)
                page = self.client.get(url)
                self.assertContains(page, 'class="message staff-message message-self"', count=1)
                self.assertContains(page, 'class="message staff-message"', count=1)
                self.assertContains(page, 'class="message student-message"', count=1)

    def test_consultation_files_remain_private_for_questions_replies_and_follow_ups(self):
        with tempfile.TemporaryDirectory() as folder, override_settings(MEDIA_ROOT=folder):
            image = (Path(__file__).parent / "fixtures/qa_assets/sample.png").read_bytes()
            response = self.client.post(reverse("consultation_create"), {
                "subject": "含附件的咨询", "category": "daily", "body": "附上材料",
                "attachments": [SimpleUploadedFile("示例.png", image), SimpleUploadedFile("材料.pdf", b"%PDF-1.4 test")],
            })
            item = Conversation.objects.get(subject="含附件的咨询")
            detail = reverse("consultation_detail", args=[item.pk])
            self.assertRedirects(response, detail)
            photo, pdf = item.messages.get().attachments.all()
            photo_url = reverse("consultation_file", args=[item.pk, photo.pk])
            pdf_url = reverse("consultation_file", args=[item.pk, pdf.pk])
            self.assertContains(self.client.get(detail), f'src="{photo_url}"')
            self.assertContains(self.client.get(detail), f'{pdf_url}?download=1')
            response = self.client.get(photo_url)
            self.assertEqual(response["Content-Type"], "image/png")
            self.assertEqual(b"".join(response.streaming_content), image)
            response.close()
            foreign_thread = Conversation.objects.create(student=self.other, subject="另一咨询")
            self.assertEqual(self.client.get(reverse("consultation_file", args=[self.thread.pk, photo.pk])).status_code, 404)
            self.client.force_login(self.other)
            self.assertEqual(self.client.get(photo_url).status_code, 404)
            self.assertEqual(self.client.get(reverse("consultation_file", args=[foreign_thread.pk, photo.pk])).status_code, 404)
            self.client.logout()
            self.assertEqual(self.client.get(photo_url).status_code, 302)

            self.client.force_login(self.admin)
            self.assertRedirects(self.client.post(detail, {"body": "可以参考随附文件",
                "attachments": SimpleUploadedFile("答复.html", b"<p>answer</p>")}), detail)
            attachment = item.messages.filter(author=self.admin).get().attachments.get()
            url = reverse("consultation_file", args=[item.pk, attachment.pk])
            curation = self.client.get(reverse("faq_create"), {"source": item.pk})
            self.assertContains(curation, "可以参考随附文件")
            self.assertNotContains(curation, "答复.html")
            self.client.force_login(self.student)
            self.assertContains(self.client.get(detail), "答复.html")
            response = self.client.get(url)
            self.assertEqual(response["Content-Type"], "application/octet-stream")
            self.assertTrue(response["Content-Disposition"].startswith("attachment;"))
            self.assertEqual(response["Cache-Control"], "private, no-store")
            response.close()
            with self.settings(USE_X_ACCEL_REDIRECT=True):
                response = self.client.get(url)
                self.assertTrue(response["X-Accel-Redirect"].startswith("/_protected/messageattachment/"))
            self.assertRedirects(self.client.post(detail, {"body": "追问材料",
                "attachments": SimpleUploadedFile("补充说明.txt", b"question")}), detail)
            item.refresh_from_db()
            self.assertTrue(item.awaiting_reply)
            self.assertEqual(item.messages.last().attachments.get().original_name, "补充说明.txt")

    def test_invalid_or_failed_consultation_upload_does_not_leave_message_files(self):
        detail = reverse("consultation_detail", args=[self.thread.pk])
        with tempfile.TemporaryDirectory() as folder, override_settings(MEDIA_ROOT=folder):
            invalid = self.client.post(detail, {"body": "含有无效图片",
                "attachments": SimpleUploadedFile("bad.png", b"<html>not an image</html>")})
            self.assertIn("attachments", invalid.context["form"].errors)
            with patch("portal.inbox.deliver", side_effect=RuntimeError("test rollback")):
                with self.assertRaises(RuntimeError):
                    self.client.post(detail, {"body": "通知失败",
                        "attachments": SimpleUploadedFile("test.txt", b"document")})
            self.assertEqual(self.thread.messages.count(), 1)
            self.assertFalse(MessageAttachment.objects.exists())
            self.assertFalse(any(file.is_file() for file in Path(folder).rglob("*")))

    def test_consultation_keyword_message_category_waiting_filter_and_deduplication(self):
        Message.objects.create(conversation=self.thread, author=self.admin, body="独特关键词")
        Message.objects.create(conversation=self.thread, author=self.student, body="独特关键词，补充问题")
        response = self.client.get(reverse("consultation_list"), {"category": "academic", "waiting": "1", "q": "独特关键词"})
        self.assertEqual(list(response.context["page_obj"]), [self.thread])
        self.assertEqual(len(self.client.get(reverse("consultation_list"), {"waiting": "0"}).context["page_obj"]), 0)
        self.client.force_login(self.other)
        self.assertEqual(len(self.client.get(reverse("consultation_list"), {"q": "独特关键词"}).context["page_obj"]), 0)
        self.assertEqual(self.client.post(reverse("consultation_detail", args=[self.thread.pk]), {"body": "越权"}).status_code, 404)

    def test_curation_requires_admin_reply(self):
        self.client.force_login(self.admin)
        response = self.client.get(reverse("consultation_detail", args=[self.thread.pk]))
        self.assertNotContains(response, "整理为官方问答")
        self.assertRedirects(self.client.get(reverse("faq_create"), {"source": self.thread.pk}), reverse("consultation_detail", args=[self.thread.pk]))
        self.assertFalse(FAQ.objects.filter(source=self.thread).exists())

    def test_curation_prefills_category_and_only_admin_answers_then_saves_draft(self):
        self.client.force_login(self.admin)
        self.client.post(reverse("consultation_detail", args=[self.thread.pk]), {"body": "适合公开的管理员答复"})
        response = self.client.get(reverse("faq_create"), {"source": self.thread.pk})
        self.assertEqual(response.context["form"]["category"].value(), "academic")
        self.assertEqual(response.context["form"]["answer"].value(), "适合公开的管理员答复")
        self.assertNotContains(response, "私人信息不能公开")
        self.client.post(reverse("faq_create") + f"?source={self.thread.pk}", {"question": "整理后的公开问题", "answer": "整理后的公开答复", "category": "daily"})
        item = FAQ.objects.get(source=self.thread)
        self.assertEqual((item.status, item.category), ("draft", "daily"))
        self.client.force_login(self.other)
        self.assertEqual(self.client.get(reverse("faq_detail", args=[item.pk])).status_code, 404)
        self.client.force_login(self.admin)
        self.client.post(reverse("faq_action", args=[item.pk, "publish"]))
        self.client.force_login(self.other)
        response = self.client.get(reverse("faq_detail", args=[item.pk]))
        self.assertContains(response, "整理后的公开答复")
        self.assertNotContains(response, self.thread.subject)
        self.assertNotContains(response, "私人信息不能公开")
        self.assertEqual(self.client.get(reverse("consultation_detail", args=[self.thread.pk])).status_code, 404)

    def test_students_cannot_curate_edit_or_publish_faqs(self):
        for name, args in [("faq_create", []), ("faq_edit", [self.faq.pk])]:
            self.assertEqual(self.client.get(reverse(name, args=args), {"source": self.thread.pk}).status_code, 403)
        self.assertEqual(self.client.post(reverse("faq_action", args=[self.faq.pk, "publish"])).status_code, 403)

    def test_edit_existing_faq_preserves_source_and_requires_publish_again(self):
        self.faq.source = self.thread
        self.faq.save()
        self.client.force_login(self.admin)
        self.client.post(reverse("faq_edit", args=[self.faq.pk]), {"question": "修改问题", "answer": "修改答案", "category": "awards", "source": "99999"})
        self.faq.refresh_from_db()
        self.assertEqual((self.faq.status, self.faq.category, self.faq.source_id), ("draft", "awards", self.thread.pk))

    def test_selected_category_carried_to_new_consultation_and_faq(self):
        response = self.client.get(reverse("consultation_create"), {"category": "campus"})
        self.assertEqual(response.context["form"]["category"].value(), "campus")
        self.client.force_login(self.admin)
        response = self.client.get(reverse("faq_create"), {"category": "awards"})
        self.assertEqual(response.context["form"]["category"].value(), "awards")

    def test_anonymous_cannot_read_official_or_private_content(self):
        self.client.logout()
        for name, args in [("support_home", []), ("faq_list", []), ("faq_detail", [self.faq.pk]),
                           ("consultation_list", []), ("consultation_detail", [self.thread.pk])]:
            self.assertEqual(self.client.get(reverse(name, args=args)).status_code, 302)

    def watermark_text(self, response):
        watermark=response.context["support_watermark"]
        self.assertContains(response,'class="support-watermark"')
        self.assertContains(response,'aria-hidden="true"')
        self.assertEqual(response["Cache-Control"],"private, no-store")
        root=ET.fromstring(unquote(watermark["url"].split(',',1)[1]))
        return ''.join(root.itertext())

    def test_consultation_guidance_links_on_list_create_and_invalid_submission(self):
        pinned = "我们将定期回复，请同学们耐心等候，感谢理解！急难问题请直接到新珈楼A301-D1/D3工位找辅导员当面咨询！"
        response=self.client.get(reverse('consultation_list'))
        self.assertNotContains(response, pinned)
        self.assertContains(response,'未找到相关答案后再发起咨询')
        notice=response.content.decode().split('<aside class="consultation-guidance"')[1].split('</aside>')[0]
        for name in ['notification_list','guide_list','policy_list','faq_list']:
            self.assertIn(f'href="{reverse(name)}"',notice)
        self.assertNotContains(response,'前因后果')
        self.assertNotContains(response,'继续追问')
        self.assertIn(self.student.full_name,self.watermark_text(response))
        for response in [self.client.get(reverse('consultation_create')),
                         self.client.post(reverse('consultation_create'),{'subject':'缺少正文','category':'daily'})]:
            self.assertContains(response, pinned)
            self.assertLess(response.content.index(pinned.encode()), response.content.index(b'data-upload-form'))
            self.assertContains(response,'提问时，请一次性说明')
            self.assertContains(response,'前因后果')
            self.assertNotContains(response,'未找到相关答案后再发起咨询')
            self.assertNotContains(response,'继续追问')
            self.assertIn(self.student.full_name,self.watermark_text(response))
        self.assertFalse(Conversation.objects.filter(subject='缺少正文').exists())

    def test_student_watermark_covers_all_support_pages_and_filters(self):
        routes=[('faq_list',[]),('faq_detail',[self.faq.pk]),('consultation_list',[]),
                ('consultation_create',[]),('consultation_detail',[self.thread.pk])]
        for name,args in routes:
            response=self.client.get(reverse(name,args=args),{'q':'筛选','category':'campus','page':2,'full_name':'伪造姓名','username':self.other.username})
            text=self.watermark_text(response)
            self.assertIn('姓名：'+self.student.full_name,text)
            self.assertIn('学号：'+self.student.username,text)
            self.assertNotIn(self.other.username,text)
            self.assertNotIn('伪造姓名',text)
        self.client.force_login(self.other)
        text=self.watermark_text(self.client.get(reverse('faq_detail',args=[self.faq.pk])))
        self.assertIn(self.other.username,text)
        self.assertNotIn(self.student.username,text)

    def test_admin_watermark_uses_viewer_not_conversation_owner_on_all_pages(self):
        self.client.force_login(self.admin)
        routes=[('faq_list',[]),('faq_detail',[self.faq.pk]),('faq_create',[]),('faq_edit',[self.faq.pk]),
                ('consultation_list',[]),('consultation_detail',[self.thread.pk])]
        for name,args in routes:
            text=self.watermark_text(self.client.get(reverse(name,args=args)))
            self.assertIn('姓名：'+self.admin.full_name,text)
            self.assertIn('账号：'+self.admin.username,text)
            self.assertNotIn(self.student.username,text)
        response=self.client.post(reverse('faq_create'),{'question':'未填答案','category':'daily'})
        self.assertIn(self.admin.username,self.watermark_text(response))

    def test_watermark_scope_and_anonymous_identity_remain_private(self):
        for name in ['dashboard','notification_list','guide_list','policy_list']:
            self.assertNotContains(self.client.get(reverse(name)),'class="support-watermark"')
        self.client.logout()
        for name,args in [('faq_list',[]),('faq_detail',[self.faq.pk]),('consultation_list',[]),('consultation_create',[])]:
            response=self.client.get(reverse(name,args=args))
            self.assertEqual(response.status_code,302)
            self.assertNotIn(b'data:image/svg+xml',response.content)

    def test_watermark_escapes_special_names_and_preserves_long_identity(self):
        regular=support_watermark(SimpleNamespace(full_name='普通同学',username='20260001',is_staff=False))
        self.assertLess(regular['width']*regular['height'],360*190)
        name='王<同学&"名字"><script>alert(1)</script>'
        user=SimpleNamespace(full_name=name,username='001234',is_staff=False)
        svg=unquote(support_watermark(user)['url'].split(',',1)[1])
        root=ET.fromstring(svg)
        self.assertIn(name,''.join(root.itertext()))
        self.assertFalse(root.findall('.//{http://www.w3.org/2000/svg}script'))
        user.full_name='姓名'*40
        user.username='0'*150
        data=support_watermark(user)
        text=''.join(ET.fromstring(unquote(data['url'].split(',',1)[1])).itertext())
        self.assertIn(user.full_name,text)
        self.assertIn(user.username,text)
        self.assertGreater(data['height'],190)
        user.full_name=''
        self.assertIn('姓名：未填写',unquote(support_watermark(user)['url']))
        user.full_name='测试\x00\ufffe\ud800姓名'
        root=ET.fromstring(unquote(support_watermark(user)['url'].split(',',1)[1]))
        self.assertIn('测试 姓名',''.join(root.itertext()))

    def test_students_can_follow_up_after_each_reply_and_waiting_state_reopens(self):
        url=reverse('consultation_detail',args=[self.thread.pk])
        before=self.client.get(url)
        self.assertNotContains(before,'继续追问')
        self.assertNotContains(before,'class="reply-hint"')
        self.assertEqual(before.context['form'].fields['body'].label,'补充说明')
        self.assertRedirects(self.client.post(url,{'body':'管理员回复前先补充情况'}),url)
        self.assertNotContains(self.client.get(url),'继续追问')
        self.client.force_login(self.admin)
        self.assertRedirects(self.client.post(url,{'body':'首次管理员回复'}),url)
        self.thread.refresh_from_db();self.assertFalse(self.thread.awaiting_reply)
        for index in range(2):
            self.client.force_login(self.student)
            page=self.client.get(url)
            self.assertContains(page,'继续追问')
            self.assertContains(page,'发送追问 / 补充')
            self.assertRedirects(self.client.post(url,{'body':f'针对原问题追问{index}'}),url)
            self.thread.refresh_from_db();self.assertTrue(self.thread.awaiting_reply)
            self.assertContains(self.client.get(url),'如对管理员回复仍有疑问')
            invalid=self.client.post(url,{'body':''})
            self.assertIn('body',invalid.context['form'].errors)
            self.assertIn(self.student.username,self.watermark_text(invalid))
            self.client.force_login(self.other)
            self.assertEqual(self.client.post(url,{'body':'不能参与别人的会话'}).status_code,404)
            self.client.force_login(self.admin)
            self.assertIn(self.thread,list(self.client.get(reverse('consultation_list'),{'waiting':'1'}).context['page_obj']))
            self.assertRedirects(self.client.post(url,{'body':f'继续解答{index}'}),url)
            self.thread.refresh_from_db();self.assertFalse(self.thread.awaiting_reply)
        self.assertEqual(self.thread.messages.count(),7)
        self.assertEqual(Conversation.objects.filter(student=self.student).count(),1)
