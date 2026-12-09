from datetime import date
from io import BytesIO, StringIO
from unittest.mock import patch

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TransactionTestCase
from django.utils import timezone

from crm.models import Party
from crm.storage import DocumentStorageError, DownloadedDocument
from procurement.models import ClientQuotation, ClientQuotationRevision, PurchaseOrder


class MemoryStorage:
    def __init__(self):
        self.objects = {}
        self.deleted = []

    def download(self, *, storage_path, filename, mime_type, **kwargs):
        try:
            content = self.objects[storage_path]
        except KeyError:
            raise DocumentStorageError("Object missing") from None
        return DownloadedDocument(BytesIO(content), filename, mime_type, len(content))

    def upload(self, *, path_prefix, filename, file_object, **kwargs):
        path = f"{path_prefix}/{filename}"
        if path in self.objects:
            raise DocumentStorageError("Object exists")
        self.objects[path] = file_object.read()

    def delete(self, *, storage_path, **kwargs):
        self.deleted.append(storage_path)
        del self.objects[storage_path]


class RenameProcurementDocumentsTests(TransactionTestCase):
    def setUp(self):
        self.party = Party.objects.create(
            display_name="Acme Marine",
            entity_kind=Party.EntityKind.ORGANISATION,
        )
        self.storage = MemoryStorage()
        patcher = patch(
            "procurement.management.commands.rename_procurement_documents.get_document_storage",
            return_value=self.storage,
        )
        self.get_storage = patcher.start()
        self.addCleanup(patcher.stop)

    def run_command(self, *, apply=False):
        output = StringIO()
        call_command(
            "rename_procurement_documents",
            apply=apply,
            stdout=output,
            stderr=StringIO(),
        )
        return output.getvalue()

    def test_updates_current_and_historical_quotation_links(self):
        quote = ClientQuotation.objects.create(
            client=self.party,
            client_name=self.party.display_name,
            reference="HOL-QTN-261209-01",
            version=2,
            expires_on=date(2026, 12, 31),
        )
        revisions = []
        for version in (1, 2):
            source = (
                f"parties/{self.party.pk}/PROCUREMENT/CLIENT_QUOTATIONS/"
                f"{quote.reference}/{quote.pk}/{version}.pdf"
            )
            self.storage.objects[source] = f"revision {version}".encode()
            metadata = {
                "document_filename": f"{version}.pdf",
                "document_mime_type": "application/pdf",
                "document_size_bytes": len(self.storage.objects[source]),
                "document_storage_provider": "supabase",
                "document_external_file_id": source,
                "document_storage_path": source,
            }
            revisions.append(
                ClientQuotationRevision.objects.create(
                    quotation=quote,
                    version=version,
                    issued_at=timezone.now(),
                    snapshot={"version": version},
                    **metadata,
                )
            )
            if version == 2:
                ClientQuotation.objects.filter(pk=quote.pk).update(**metadata)

        self.assertIn("Would rename 2", self.run_command())
        self.get_storage.assert_not_called()
        self.assertEqual(len(self.storage.objects), 2)
        self.assertIn("Renamed 2", self.run_command(apply=True))
        self.assertEqual(len(self.storage.deleted), 2)
        for revision in revisions:
            revision.refresh_from_db()
            target = (
                f"PROCUREMENT/CLIENT_QUOTATIONS/{quote.reference}/"
                f"{quote.reference}-R{revision.version}.pdf"
            )
            self.assertEqual(revision.document_storage_path, target)
            self.assertEqual(revision.document_external_file_id, target)
            self.assertEqual(revision.snapshot, {"version": revision.version})
            self.assertEqual(
                self.storage.objects[target], f"revision {revision.version}".encode()
            )
        quote.refresh_from_db()
        self.assertEqual(
            quote.document_storage_path, revisions[-1].document_storage_path
        )
        self.assertIn("Renamed 0", self.run_command(apply=True))

    def test_conflict_keeps_original_and_identical_copy_supports_retry(self):
        order = PurchaseOrder.objects.create(
            client=self.party,
            client_name=self.party.display_name,
            reference="HOL-PO-261209-01",
            client_reference="CLIENT-PO-44",
            attachment_filename="uuid.pdf",
            attachment_mime_type="application/pdf",
            attachment_storage_provider="supabase",
        )
        source = (
            f"parties/{self.party.pk}/PROCUREMENT/PURCHASE_ORDERS/"
            f"{order.reference}/{order.pk}/uuid.pdf"
        )
        order.attachment_external_file_id = source
        order.save(update_fields=["attachment_external_file_id"])
        stem = f"{self.party.display_name} - {order.reference}"
        target = f"PROCUREMENT/PURCHASE_ORDERS/{stem}/{stem}.pdf"
        self.storage.objects.update({source: b"original", target: b"other"})
        with self.assertRaises(CommandError):
            self.run_command(apply=True)
        order.refresh_from_db()
        self.assertEqual(order.attachment_external_file_id, source)
        self.assertEqual(self.storage.objects[source], b"original")
        self.assertEqual(self.storage.objects[target], b"other")
        self.assertEqual(self.storage.deleted, [])

        self.storage.objects[target] = b"original"
        self.assertIn("Renamed 1", self.run_command(apply=True))
        order.refresh_from_db()
        self.assertEqual(order.attachment_filename, f"{stem}.pdf")
        self.assertEqual(order.attachment_storage_path, target)
        self.assertEqual(self.storage.deleted, [source])
