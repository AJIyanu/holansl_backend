from io import BytesIO
from unittest.mock import patch

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from PIL import Image
from rest_framework.test import APIClient

from .models import StaffProfile, User
from .profile_picture import profile_picture_path_for_user, process_profile_picture


class SelfProfileApiTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.user = User.objects.create_user(
            username="profile-user",
            email="profile-user@holansl.com",
            password="StrongPassword123!",
            first_name="Ada",
            last_name="User",
        )
        self.profile = StaffProfile.objects.create(
            user=self.user,
            job_title="Procurement Officer",
            start_date="2026-01-01",
            phone_number="08000000001",
        )
        self.client.force_authenticate(self.user)

    def test_user_can_update_only_personal_fields(self):
        response = self.client.patch(
            "/account/me/profile/",
            {
                "first_name": "Grace",
                "phone_number": "08000000002",
                "job_title": "CEO",
            },
            format="json",
        )

        self.assertEqual(response.status_code, 200)
        self.user.refresh_from_db()
        self.profile.refresh_from_db()
        self.assertEqual(self.user.first_name, "Grace")
        self.assertEqual(self.profile.phone_number, "08000000002")
        self.assertEqual(self.profile.job_title, "Procurement Officer")

    def test_non_square_picture_is_rejected(self):
        image = Image.new("RGB", (300, 200), "blue")
        stream = BytesIO()
        image.save(stream, format="PNG")
        upload = SimpleUploadedFile(
            "profile.png", stream.getvalue(), content_type="image/png"
        )

        with self.assertRaisesMessage(Exception, "Crop the image to a square"):
            process_profile_picture(upload)

    @patch(
        "accounts.views.upload_profile_picture",
        side_effect=lambda **kwargs: profile_picture_path_for_user(kwargs["user"]),
    )
    @patch("accounts.views.delete_profile_picture")
    def test_picture_upload_updates_profile_and_returns_webp_reference(
        self, delete_picture, upload_picture
    ):
        image = Image.new("RGB", (200, 200), "green")
        stream = BytesIO()
        image.save(stream, format="PNG")
        upload = SimpleUploadedFile(
            "profile.png", stream.getvalue(), content_type="image/png"
        )

        response = self.client.post(
            "/account/me/profile-picture/", {"file": upload}, format="multipart"
        )

        self.assertEqual(response.status_code, 200)
        self.user.refresh_from_db()
        self.assertEqual(
            self.user.profile_picture_storage_path,
            "users/profile-user/profile-picture/avatar.webp",
        )
        self.assertEqual(response.data["profile_picture_url"], "/account/me/profile-picture/")
        upload_picture.assert_called_once()
        delete_picture.assert_not_called()

    @patch(
        "accounts.views.upload_profile_picture",
        side_effect=lambda **kwargs: profile_picture_path_for_user(kwargs["user"]),
    )
    def test_picture_upload_supports_user_without_staff_profile(self, upload_picture):
        self.profile.delete()
        user = User.objects.create_user(
            username="profileless-user",
            email="profileless-user@holansl.com",
            password="StrongPassword123!",
        )
        self.client.force_authenticate(user)
        image = Image.new("RGB", (200, 200), "green")
        stream = BytesIO()
        image.save(stream, format="PNG")
        upload = SimpleUploadedFile(
            "profile.png", stream.getvalue(), content_type="image/png"
        )

        response = self.client.post(
            "/account/me/profile-picture/", {"file": upload}, format="multipart"
        )

        self.assertEqual(response.status_code, 200)
        user.refresh_from_db()
        self.assertEqual(
            user.profile_picture_storage_path,
            "users/profileless-user/profile-picture/avatar.webp",
        )
        self.assertIsNone(response.data["profile"])
        upload_picture.assert_called_once()

    @patch("accounts.views.read_profile_picture")
    def test_picture_download_rejects_path_owned_by_another_user(self, read_picture):
        self.user.profile_picture_storage_path = (
            "users/another-user/profile-picture/avatar.webp"
        )
        self.user.save(update_fields=["profile_picture_storage_path"])

        response = self.client.get("/account/me/profile-picture/")

        self.assertEqual(response.status_code, 404)
        read_picture.assert_not_called()
