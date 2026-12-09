import hashlib
from collections import defaultdict
from dataclasses import dataclass
from uuid import UUID

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.db.models import Q

from crm.storage import DocumentStorageError, get_document_storage

from ... import models as m
from ...services import ATTACHMENT_EXTENSIONS, _attachment_name


@dataclass(frozen=True)
class DocumentType:
    model: type
    category: str
    prefix: str

    def field(self, name):
        return f"{self.prefix}_{name}"

    def read(self, row, name):
        return getattr(row, self.field(name))


DOCUMENT_TYPES = (
    DocumentType(m.ClientQuotation, "CLIENT_QUOTATIONS", "document"),
    DocumentType(m.Waybill, "WAYBILLS", "document"),
    DocumentType(m.PurchaseOrder, "PURCHASE_ORDERS", "attachment"),
    DocumentType(m.SupplierQuote, "SUPPLIER_QUOTES", "attachment"),
)


def legacy_path(document_type, owner, row):
    if document_type.read(row, "storage_provider") != "supabase":
        return None
    external_id = document_type.read(row, "external_file_id")
    if not external_id:
        return None
    path = document_type.read(row, "storage_path") or external_id
    parts = path.split("/")
    reference = (
        str(owner.pk) if document_type.model is m.SupplierQuote else owner.reference
    )
    if (
        len(parts) != 7
        or parts[0] != "parties"
        or parts[2:4] != ["PROCUREMENT", document_type.category]
        or parts[4] != reference
        or parts[5] != str(owner.pk)
        or parts[6] in {"", ".", ".."}
    ):
        return None
    try:
        UUID(parts[1])
    except ValueError:
        return None
    return path


def destination(document_type, owner, row):
    if document_type.model is m.ClientQuotation:
        folder = owner.reference
        filename = f"{folder}-R{row.version}.pdf"
    elif document_type.model is m.Waybill:
        folder = owner.reference
        filename = f"{folder}.pdf"
    else:
        mime_type = document_type.read(row, "mime_type").lower()
        extension = ATTACHMENT_EXTENSIONS.get(mime_type)
        if extension is None:
            raise DocumentStorageError("Unsupported attachment MIME type.")
        if document_type.model is m.PurchaseOrder:
            filename = _attachment_name(
                owner.client_name, owner.reference or owner.client_reference, mime_type
            )
            folder = filename.removesuffix(extension)
        else:
            reference = owner.supplier_reference.strip() or (
                f"Supplier Quote {owner.quotation_date.isoformat()}"
            )
            filename = _attachment_name(owner.supplier_name, reference, mime_type)
            folder = f"{filename.removesuffix(extension)} - {owner.pk.hex}"
    return f"PROCUREMENT/{document_type.category}/{folder}", filename


def download(storage, path, filename, mime_type):
    return storage.download(
        storage_path=path,
        external_file_id=path,
        filename=filename,
        mime_type=mime_type,
    )


def copy_verified(storage, document_type, owner, rows, source, folder, filename):
    row = rows[0]
    mime_type = document_type.read(row, "mime_type")
    target = f"{folder}/{filename}"
    original = download(storage, source, filename, mime_type)
    with original.file_object as stream:
        checksum = hashlib.file_digest(stream, "sha256").hexdigest()
        stream.seek(0, 2)
        size = stream.tell()
        for linked in rows:
            expected_checksum = document_type.read(linked, "checksum")
            expected_size = document_type.read(linked, "size_bytes")
            if (expected_checksum and expected_checksum != checksum) or (
                expected_size and expected_size != size
            ):
                raise DocumentStorageError(
                    "Source content differs from recorded metadata."
                )
        stream.seek(0)
        try:
            storage.upload(
                document_id=owner.pk,
                party_id=getattr(owner, "client_id", None)
                or getattr(owner, "supplier_id", None),
                category=f"PROCUREMENT/{document_type.category}",
                path_prefix=folder,
                filename=filename,
                mime_type=mime_type,
                size_bytes=size,
                file_object=stream,
            )
        except DocumentStorageError as upload_error:
            # A previous attempt may have uploaded the object before its DB commit.
            try:
                copied = download(storage, target, filename, mime_type)
            except DocumentStorageError:
                raise upload_error from None
        else:
            copied = download(storage, target, filename, mime_type)
    with copied.file_object as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != checksum:
            raise DocumentStorageError(
                "Destination already contains different content."
            )
    return target


class Command(BaseCommand):
    help = "Preview or rename legacy private Supabase procurement documents."

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true", help="Commit the renames.")

    def handle(self, *args, apply, **options):
        if apply and transaction.get_connection().in_atomic_block:
            raise CommandError("--apply requires a standalone database connection.")
        storage = get_document_storage("supabase") if apply else None
        self.failures = 0
        self.changed = 0

        for document_type in DOCUMENT_TYPES:
            provider = document_type.field("storage_provider")
            external_id = document_type.field("external_file_id")
            path = document_type.field("storage_path")
            candidates = Q(**{provider: "supabase"}) & (
                Q(**{f"{external_id}__startswith": "parties/"})
                | Q(**{f"{path}__startswith": "parties/"})
            )
            if document_type.model is m.ClientQuotation:
                revisions = m.ClientQuotationRevision.objects.filter(
                    Q(document_external_file_id__startswith="parties/")
                    | Q(document_storage_path__startswith="parties/"),
                    document_storage_provider="supabase",
                    removed_at__isnull=True,
                )
                candidates |= Q(pk__in=revisions.values("quotation_id"))
            ids = (
                document_type.model.objects.filter(candidates)
                .order_by("pk")
                .values_list("pk", flat=True)
            )
            for pk in ids.iterator():
                try:
                    if apply:
                        with transaction.atomic():
                            owner = document_type.model.objects.select_for_update().get(
                                pk=pk
                            )
                            self.process(document_type, owner, storage)
                    else:
                        owner = document_type.model.objects.get(pk=pk)
                        self.process(document_type, owner, None)
                except (DocumentStorageError, document_type.model.DoesNotExist) as exc:
                    self.failures += 1
                    self.stderr.write(f"{document_type.category} {pk}: {exc}")

        self.stdout.write(
            f"{'Renamed' if apply else 'Would rename'} {self.changed} document(s)."
        )
        if self.failures:
            raise CommandError(
                f"{self.failures} operation(s) failed. Review the errors above."
            )

    def process(self, document_type, owner, storage):
        rows = [owner]
        if document_type.model is m.ClientQuotation:
            rows.extend(owner.revisions.filter(removed_at__isnull=True))

        by_path = defaultdict(list)
        for row in rows:
            if path := legacy_path(document_type, owner, row):
                by_path[path].append(row)

        for source, linked in by_path.items():
            destinations = {destination(document_type, owner, row) for row in linked}
            if len(destinations) != 1:
                raise DocumentStorageError(
                    "One source path refers to different document versions."
                )
            folder, filename = destinations.pop()
            target = f"{folder}/{filename}"
            if storage is None:
                self.stdout.write(f"{source} -> {target}")
                self.changed += 1
                continue

            target = copy_verified(
                storage, document_type, owner, linked, source, folder, filename
            )
            for row in linked:
                values = {
                    document_type.field("filename"): filename,
                    document_type.field("storage_path"): target,
                    document_type.field("external_file_id"): target,
                }
                type(row).objects.filter(pk=row.pk).update(**values)

            transaction.on_commit(
                lambda source=source: self.remove_original(storage, source)
            )

    def remove_original(self, storage, source):
        self.changed += 1
        try:
            storage.delete(external_file_id=source, storage_path=source)
        except DocumentStorageError as exc:
            self.failures += 1
            self.stderr.write(f"Updated database, but could not remove {source}: {exc}")
