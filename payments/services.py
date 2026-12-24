"""Payment orchestration service."""

from __future__ import annotations

from datetime import timedelta

from django.contrib.contenttypes.models import ContentType
from django.db import transaction
from django.utils import timezone

from payments.base import PaymentRequest
from payments.models import PaymentRecord
from payments.registry import get_adapter, get_default_adapter, get_gateway
from profile.audit_log import record as audit

# How long a payment can show as sending before it is treated as never sent.
SENDING_TIMEOUT_SECONDS = 15 * 60


def _is_own(obj, user) -> bool:
    """True when ``user`` would be paying something of their own, which another person has to do."""
    return user is not None and getattr(obj, 'user_id', None) == user.pk


class PaymentService:

    """
    High-level coordinator between payable adapters and payment gateways.

    A single adapter (e.g. travel requests) supplies queue items and builds
    ``PaymentRequest`` payloads; gateways execute transfers or batch exports.
    """

    def __init__(self, adapter_id: str | None = None):
        """
        Bind this service to one payable adapter.

        Args:
            adapter_id: Explicit adapter key from ``settings.PAYMENTS_ADAPTERS``.
                When omitted, ``get_default_adapter()`` is used.
        """
        self.adapter = get_adapter(adapter_id) if adapter_id else get_default_adapter()

    def get_queue(self):
        """Return the queryset of payable objects awaiting payment for this adapter."""
        return self.adapter.get_queue()

    def build_payment_request(self, obj) -> PaymentRequest:
        """Build a normalized payment instruction from a single payable object."""
        return self.adapter.build_payment_request(obj)

    def process_payment(self, object_id: int, gateway_id: str, user) -> PaymentRecord:
        """
        Initiate payment for one queue item and persist the result.

        Steps:
        1. Load and lock the payable object via the adapter, and write a
           ``sending`` record so a second payment at the same time is refused.
        2. Call ``gateway.initiate_payment`` with the built request. This runs
           outside the lock, so a slow Wise call holds no rows.
        3. Save the result on the record.
        4. Invoke ``adapter.on_payment_completed`` (e.g. mark travel request paid).

        Raises:
            ValueError: Unknown ``gateway_id``.
        """
        with transaction.atomic():
            obj = self.adapter.get_object(object_id)
            obj = type(obj)._default_manager.select_for_update().get(pk=obj.pk)
            if not self.adapter.get_queue().filter(pk=obj.pk).exists():
                raise ValueError('This request is no longer awaiting payment.')
            if _is_own(obj, user):
                raise ValueError('You cannot pay your own request. Another finance member has to.')
            existing = self._payments_under_way(obj)
            if gateway_id == 'wise-csv':
                # Finance confirming that the batch file it was in went through.
                if not existing.filter(status='exported').exists():
                    raise ValueError(
                        'This request has not been exported in a batch file, so no money has '
                        'been sent. Export the batch and upload it to Wise first.'
                    )
                existing = existing.exclude(status='exported')
            if existing.filter(status='exported').exists():
                raise ValueError(
                    'This request is in an exported batch file. Mark it paid with Wise Batch CSV '
                    'once Wise has processed the file, rather than paying it again.'
                )
            if existing.exists():
                raise ValueError('A payment already exists for this request. Check its status before retrying.')
            gateway = get_gateway(gateway_id)
            if gateway is None:
                raise ValueError(f'Unknown gateway: {gateway_id}')

            payment_request = self.adapter.build_payment_request(obj)
            record = self._sending_record(obj, gateway_id, payment_request, user)

        try:
            result = gateway.initiate_payment(payment_request)
        except Exception:
            # Nothing came back to keep, so it can be paid again. Wise's transaction
            # id is the same on a retry, so a transfer it did make is not made twice.
            record.delete()
            raise

        with transaction.atomic():
            record.external_id = result.external_id
            record.status = result.status
            record.metadata = result.metadata
            if gateway_id == 'wise-csv':
                # This record replaces the one that held its place in the file, which would
                # otherwise read as a payment still on its way.
                placeholder = self._payments_under_way(obj).filter(status='exported')
                record.metadata = {**placeholder.first().metadata, **record.metadata}
                placeholder.delete()
            record.save()
            if record.status in {'success', 'completed'}:
                self.adapter.on_payment_completed(obj, record, user)
        audit(
            'payment.processed',
            user=user,
            target=f'{gateway_id} {record.reference}',
            detail=f'{record.amount} {record.currency}, status {record.status}',
        )
        return record

    def _sending_record(self, obj, gateway_id: str, payment_request: PaymentRequest, user) -> PaymentRecord:
        """A record that holds the payment's place while the gateway is called."""
        earlier = PaymentRecord.objects.filter(
            content_type=ContentType.objects.get_for_model(obj), object_id=obj.pk,
            purpose=self.adapter.payment_purpose(obj))
        # Only one that never finished can still be here. This payment replaces it.
        earlier.filter(status='sending', external_id=None).update(status='failed')
        # Wise answers a repeated id with the transfer it already has, so paying again
        # after one failed or was cancelled needs an id of its own.
        payment_request.metadata['earlier_transfers'] = earlier.filter(
            status__in=['failed', 'cancelled'], external_id__isnull=False).count()
        return PaymentRecord.objects.create(
            content_type=ContentType.objects.get_for_model(obj),
            object_id=obj.pk,
            gateway_id=gateway_id,
            amount=payment_request.amount,
            currency=payment_request.currency,
            recipient_name=payment_request.recipient_name,
            recipient_email=payment_request.recipient_email,
            reference=payment_request.reference,
            status='sending',
            purpose=self.adapter.payment_purpose(obj),
            processed_by=user,
            created_by=user,
            changed_by=user,
        )

    def _payments_under_way(self, obj):
        """Records for ``obj`` that mean money is moving, or about to, for its current purpose."""
        # A send that never finished, because the server stopped during the gateway
        # call, stops holding the request after a while so it can be paid again.
        gave_up = timezone.now() - timedelta(seconds=SENDING_TIMEOUT_SECONDS)
        return PaymentRecord.objects.filter(
            content_type=ContentType.objects.get_for_model(obj),
            object_id=obj.pk,
            purpose=self.adapter.payment_purpose(obj),
        ).exclude(status__in=['failed', 'cancelled']).exclude(
            status='sending', external_id=None, created_at__lt=gave_up)

    def payments_under_way_by_object(self, objects) -> dict[int, list[PaymentRecord]]:
        """
        ``_payments_under_way`` for many objects in one query, newest first.

        For pages that list the whole queue, which would otherwise ask once per row.
        """
        objects = list(objects)
        if not objects:
            return {}
        purposes = {obj.pk: self.adapter.payment_purpose(obj) for obj in objects}
        gave_up = timezone.now() - timedelta(seconds=SENDING_TIMEOUT_SECONDS)
        records = PaymentRecord.objects.filter(
            content_type=ContentType.objects.get_for_model(objects[0]),
            object_id__in=purposes,
        ).exclude(status__in=['failed', 'cancelled']).exclude(
            status='sending', external_id=None, created_at__lt=gave_up).order_by('-created_at')
        found = {pk: [] for pk in purposes}
        for record in records:
            if record.purpose == purposes[record.object_id]:
                found[record.object_id].append(record)
        return found

    def export_batch(self, gateway_id: str, user=None) -> tuple[str | bytes, str, str]:
        """
        Export all current queue items as a batch file for manual gateway upload.

        Returns:
            Tuple of ``(file_content, content_type, filename)``.

        Raises:
            ValueError: Unknown gateway, unsupported batch export, or empty export.
        """
        gateway = get_gateway(gateway_id)
        if gateway is None:
            raise ValueError(f'Unknown gateway: {gateway_id}')
        if not gateway.supports_batch_export:
            raise ValueError(f'Gateway {gateway_id} does not support batch export.')

        # Anything already in a file, or being paid another way, stays out, so
        # exporting again cannot put the same person in two files. The queue rows
        # stay locked until the records are written, so a second export at the
        # same moment waits and then leaves these out.
        with transaction.atomic():
            pending = [obj for obj in self.get_queue().select_for_update(of=('self',))
                       if not self._payments_under_way(obj).exists() and not _is_own(obj, user)]
            if not pending:
                raise ValueError('Everything awaiting payment is already in an exported file or being paid.')
            requests = [self.build_payment_request(obj) for obj in pending]
            export = gateway.export_batch(requests)
            if export is None:
                raise ValueError(f'Gateway {gateway_id} returned no batch export.')
            for obj, payment_request in zip(pending, requests):
                PaymentRecord.objects.create(
                    content_type=ContentType.objects.get_for_model(obj),
                    object_id=obj.pk,
                    gateway_id=gateway_id,
                    amount=payment_request.amount,
                    currency=payment_request.currency,
                    recipient_name=payment_request.recipient_name,
                    recipient_email=payment_request.recipient_email,
                    reference=payment_request.reference,
                    status='exported',
                    purpose=self.adapter.payment_purpose(obj),
                    metadata={'batch_file': export.filename},
                    processed_by=user,
                    created_by=user,
                    changed_by=user,
                )
        return export.content, export.content_type, export.filename

    def undo_export(self, object_id: int, user) -> str:
        """
        Put a request from a batch file back in the queue, for a file that was never used.

        Returns the payment reference. Raises ``ValueError`` when it is not in a file.
        """
        with transaction.atomic():
            obj = self.adapter.get_object(object_id)
            # Locked as a payment locks it, so marking it paid at the same moment waits.
            obj = type(obj)._default_manager.select_for_update().get(pk=obj.pk)
            under_way = self._payments_under_way(obj)
            record = under_way.filter(status='exported').first()
            if record is None or under_way.exclude(status='exported').exists():
                raise ValueError('This request is not waiting in a batch file.')
            reference = record.reference
            audit('payment.export_undone', user=user, target=reference,
                  detail=f'{record.amount} {record.currency}, exported {record.created_at:%Y-%m-%d %H:%M} UTC')
            record.delete()
        return reference

    def send_wise_batch(self, user) -> tuple[list[PaymentRecord], list[str]]:
        """
        Put everything waiting into Wise batch groups for finance to fund in Wise.

        Returns the payment records created and a line for each payment that
        could not be added. Anything already being paid or in a file is left out.
        """
        gateway = get_gateway('wise-api')
        if gateway is None:
            raise ValueError('The Wise API gateway is not configured.')
        records, problems = [], []
        # Locked like export_batch, so two sends at once cannot both add a request.
        # The records are written as sending before the lock is let go, and Wise is
        # called after, so a slow Wise holds no rows.
        with transaction.atomic():
            pending = [obj for obj in self.get_queue().select_for_update(of=('self',))
                       if not self._payments_under_way(obj).exists() and not _is_own(obj, user)]
            if not pending:
                raise ValueError('Nothing is waiting to be sent to Wise.')
            requests = [self.build_payment_request(obj) for obj in pending]
            sending = [self._sending_record(obj, gateway.gateway_id, payment_request, user)
                       for obj, payment_request in zip(pending, requests)]
        name = f'Marvin {timezone.localtime():%d %b %Y %H:%M}'
        try:
            results = gateway.send_batch(name, requests)
        except Exception:
            PaymentRecord.objects.filter(pk__in=[r.pk for r in sending]).delete()
            raise
        for record, result in zip(sending, results):
            if not result.external_id:
                problems.append(f'{record.reference}: {result.metadata.get("error", "not added")}')
                record.delete()
                continue
            record.external_id = result.external_id
            record.status = result.status
            record.metadata = result.metadata
            record.save()
            records.append(record)
        audit('payment.batch_sent', user=user, target=name,
              detail=f'{len(records)} added, {len(problems)} not added')
        return records, problems

    def refresh_status(self, record: PaymentRecord) -> PaymentRecord:
        """
        Poll the gateway for the latest status of an existing payment record.

        No-op when ``external_id`` is missing or the gateway is unknown.
        Updates ``status`` and merges ``metadata`` on the record before saving.
        """
        if not record.external_id:
            return record
        gateway = get_gateway(record.gateway_id)
        if gateway is None:
            return record
        result = gateway.get_status(record.external_id)
        with transaction.atomic():
            # Read again under a lock: a webhook and the page can ask at the same moment, and
            # the slower answer must not undo or repeat what the faster one did.
            record.refresh_from_db(from_queryset=PaymentRecord.objects.select_for_update())
            was_settled = record.status in {'success', 'completed'}
            if was_settled and result.status == 'processing':
                return record
            if result.status != 'unknown':
                record.status = result.status
            record.metadata.update(result.metadata)
            record.save()
            obj = record.content_object
            if obj is None:
                return record
            if record.status in {'success', 'completed'}:
                self.adapter.on_payment_completed(obj, record, record.processed_by)
            elif was_settled and record.status == 'failed':
                audit('payment.returned', user=record.processed_by, target=f'{record.gateway_id} {record.reference}',
                      detail=f'{record.amount} {record.currency}, {record.metadata.get("transfer_status", "failed")}')
                self.adapter.on_payment_returned(obj, record)
        return record
