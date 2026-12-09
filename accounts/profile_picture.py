"""Profile-picture validation, WebP processing and private storage helpers."""

from __future__ import annotations

from io import BytesIO
import re

from django.conf import settings
from django.core.exceptions import ValidationError
from django.utils import timezone
from PIL import Image, ImageOps, UnidentifiedImageError

from crm.storage.supabase import SupabaseDocumentStorage
MAX_PROFILE_PICTURE_BYTES = 5 * 1024 * 1024
MAX_PROFILE_PICTURE_PIXELS = 25_000_000
PROFILE_PICTURE_SIZE = (512, 512)
PROFILE_PICTURE_FILENAME = "avatar.webp"
ALLOWED_PROFILE_PICTURE_MIME_TYPES = {
    "image/jpeg",
    "image/png",
    "image/webp",
}


def process_profile_picture(uploaded_file) -> tuple[BytesIO, int]:
    """Validate a square image and return a normalized WebP stream and size."""

    if not uploaded_file or uploaded_file.size <= 0:
        raise ValidationError({"file": "The profile picture is empty."})
    if uploaded_file.size > MAX_PROFILE_PICTURE_BYTES:
        raise ValidationError({"file": "The profile picture must be 5 MB or smaller."})
    if uploaded_file.content_type not in ALLOWED_PROFILE_PICTURE_MIME_TYPES:
        raise ValidationError({"file": "Upload a JPEG, PNG or WebP image."})

    uploaded_file.seek(0)
    try:
        with Image.open(uploaded_file) as image:
            image.verify()
        uploaded_file.seek(0)
        with Image.open(uploaded_file) as image:
            if image.width * image.height > MAX_PROFILE_PICTURE_PIXELS:
                raise ValidationError({"file": "The image dimensions are too large."})
            if image.width != image.height:
                raise ValidationError({"file": "Crop the image to a square before uploading."})
            normalized = ImageOps.exif_transpose(image).convert("RGB")
            normalized = normalized.resize(PROFILE_PICTURE_SIZE, Image.Resampling.LANCZOS)
    except (UnidentifiedImageError, OSError):
        raise ValidationError({"file": "The uploaded file is not a valid image."}) from None

    output = BytesIO()
    normalized.save(output, format="WEBP", quality=86, method=6)
    output.seek(0)
    return output, output.getbuffer().nbytes


def upload_profile_picture(*, user, file_object: BytesIO, size_bytes: int) -> str:
    storage = SupabaseDocumentStorage(
        bucket=settings.SUPABASE_PROFILE_PICTURE_BUCKET,
    )
    stored = storage.upload(
        document_id=user.id,
        party_id=user.id,
        category="profile-pictures",
        filename=PROFILE_PICTURE_FILENAME,
        mime_type="image/webp",
        size_bytes=size_bytes,
        file_object=file_object,
        path_prefix=profile_picture_path_prefix(user),
        upsert=True,
    )
    return stored.storage_path


def profile_picture_path_prefix(user) -> str:
    """Return the readable, user-owned storage prefix for a profile picture."""

    username = re.sub(r"[^A-Za-z0-9._-]+", "-", user.username).strip(".-")
    return f"users/{username or 'user'}/profile-picture"


def profile_picture_path_for_user(user) -> str:
    return f"{profile_picture_path_prefix(user)}/{PROFILE_PICTURE_FILENAME}"


def is_profile_picture_path_owned(user, storage_path: str) -> bool:
    """Accept the current path and the previous UUID path for this user only."""

    current_path = profile_picture_path_for_user(user)
    legacy_prefix = f"users/{user.id}/profile-picture/"
    return storage_path == current_path or (
        storage_path.startswith(legacy_prefix)
        and storage_path.count("/") == legacy_prefix.count("/")
    )


def delete_profile_picture(storage_path: str) -> None:
    if storage_path:
        SupabaseDocumentStorage(bucket=settings.SUPABASE_PROFILE_PICTURE_BUCKET).delete(
            external_file_id=storage_path,
            storage_path=storage_path,
        )


def read_profile_picture(storage_path: str):
    return SupabaseDocumentStorage(bucket=settings.SUPABASE_PROFILE_PICTURE_BUCKET).download(
        external_file_id=storage_path,
        storage_path=storage_path,
        filename="avatar.webp",
        mime_type="image/webp",
    )


def picture_updated_at():
    return timezone.now()
