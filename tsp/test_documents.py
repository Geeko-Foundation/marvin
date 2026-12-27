from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse

from profile.groups import GROUP_FINANCE, GROUP_REQUESTER, GROUP_TSP
from tsp.models import RequestState, TravelRequest
from tsp.test_advances import make_request
from tsp.tests import claim_form, make_event, make_requester, make_user


class DocumentUploadTests(TestCase):
    """Only the requester adds evidence, and only while the claim is theirs to build."""

    def setUp(self):
        self.owner = make_user('uploadowner', [GROUP_REQUESTER])
        self.req = TravelRequest.objects.create(
            user=self.owner, event=make_event(), state=RequestState.ACCEPTED, description='T')

    def upload(self, user):
        self.client.force_login(user)
        response = self.client.post(reverse('request_actuals', args=[self.req.pk]), claim_form({}))
        return response, self.req.documents.count()

    def test_the_requester_can_upload_while_accepted(self):
        _, count = self.upload(self.owner)
        self.assertEqual(count, 1)

    def test_committee_and_finance_cannot_upload_to_someone_elses_request(self):
        for group in (GROUP_TSP, GROUP_FINANCE):
            with self.subTest(group=group):
                response, count = self.upload(make_user(f'uploader-{group}', [group]))
                self.assertEqual(response.status_code, 403)
                self.assertEqual(count, 0)

    def test_nothing_can_be_added_once_the_request_has_moved_on(self):
        for state in (RequestState.SUBMITTED, RequestState.SUBMITTED_FOR_PAYMENT,
                      RequestState.PAID, RequestState.CANCELLED):
            with self.subTest(state=state):
                self.req.state = state
                self.req.save()
                _, count = self.upload(self.owner)
                self.assertEqual(count, 0)

    def test_only_the_requester_is_offered_the_form(self):
        url = reverse('request_actuals', args=[self.req.pk])
        for user, count in ((self.owner, 2), (make_user('uploadviewer', [GROUP_TSP]), 0)):
            self.client.force_login(user)
            self.assertContains(self.client.get(reverse('request_detail', args=[self.req.pk])), url, count)

    def test_the_old_upload_address_leads_to_the_form(self):
        self.client.force_login(self.owner)
        self.assertRedirects(self.client.get(f'/requests/{self.req.pk}/documents/'),
                             reverse('request_actuals', args=[self.req.pk]))


class DocumentStoragePathTests(TestCase):
    """Uploads are filed per event and request under a generated name."""

    def test_path_is_per_event_and_request_with_generated_name(self):
        from types import SimpleNamespace

        from tsp.models import document_upload_path
        request = SimpleNamespace(event_id=7, pk=42)
        instance = SimpleNamespace(request=request, kind='receipt')
        path = document_upload_path(instance, '../../etc/Evil Name.PDF')
        self.assertRegex(path, r'^events/7/42/receipt_[0-9a-f]{12}\.pdf$')
        self.assertNotRegex(document_upload_path(instance, 'x.p/../df'), r'\.\.')


class MultiUploadTests(TestCase):

    def setUp(self):
        self.owner = make_user('traveller', [GROUP_REQUESTER])
        self.request = make_request(self.owner, RequestState.ACCEPTED, actual='480')
        self.client.force_login(self.owner)

    def upload(self, *receipts):
        self.client.post(reverse('request_actuals', args=[self.request.pk]), claim_form(*receipts))
        return self.request.documents.count()

    def test_two_documents_go_up_together_and_the_signed_form_comes_from_signing(self):
        self.upload({}, {'kind': 'invoice'})
        self.assertEqual(self.request.missing_document_kinds(), ['Signed Form'])

    def test_what_signing_makes_cannot_be_uploaded_by_hand(self):
        for kind in ('signed_form', 'receipt_data'):
            self.assertEqual(self.upload({}, {'kind': kind}), 0)

    def test_one_bad_file_uploads_nothing(self):
        self.assertEqual(self.upload({}, {'kind': 'invoice', 'file': SimpleUploadedFile('x.exe', b'MZ')}), 0)


class DocumentAccessTests(TestCase):
    """Who may open an upload, and that it opens in the browser."""

    def setUp(self):
        from django.core.files.base import ContentFile

        from tsp.models import Document
        self.owner = make_requester('docowner')
        self.request = make_request(self.owner, RequestState.ACCEPTED)
        self.doc = Document(request=self.request, kind='receipt', original_name='r.pdf',
                            mimetype='text/html', size=4, uploaded_by=self.owner)
        self.doc.file.save('r.pdf', ContentFile(b'%PDF'), save=True)
        self.url = reverse('document_download', args=[self.doc.pk])

    def get(self, user, **params):
        self.client.force_login(user)
        return self.client.get(self.url, params)

    def test_the_owner_views_it_in_the_browser(self):
        response = self.get(self.owner)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'application/pdf')  # not the uploader's claim
        self.assertTrue(response['Content-Disposition'].startswith('inline'))
        self.assertEqual(response['X-Content-Type-Options'], 'nosniff')

    def test_download_saves_it_instead(self):
        response = self.get(self.owner, download=1)
        self.assertTrue(response['Content-Disposition'].startswith('attachment'))

    def test_another_requester_cannot_open_it(self):
        self.assertEqual(self.get(make_requester('stranger')).status_code, 403)

    def test_a_tsp_member_who_does_not_organise_the_event_cannot_open_it(self):
        self.assertEqual(self.get(make_user('notorganiser', [GROUP_TSP])).status_code, 403)

    def test_a_tsp_member_who_organises_the_event_can(self):
        member = make_user('organisingmember', [GROUP_TSP])
        self.request.event.organizers.add(member)
        self.request.state = RequestState.SUBMITTED
        self.request.save()
        self.assertEqual(self.get(member).status_code, 200)

    def test_finance_can_open_it_to_check_a_payment(self):
        self.assertEqual(self.get(make_user('docfinance', [GROUP_FINANCE])).status_code, 200)

    def test_the_viewer_may_frame_the_document_but_only_from_our_own_pages(self):
        self.assertEqual(self.get(self.owner)['X-Frame-Options'], 'SAMEORIGIN')

    def test_the_page_offers_the_in_page_viewer_only_to_those_who_can_open_it(self):
        page_url = reverse('request_detail', args=[self.request.pk])
        self.client.force_login(self.owner)
        self.assertContains(self.client.get(page_url), 'data-doc-view="pdf"')
        self.client.force_login(make_user('curious', [GROUP_TSP]))
        page = self.client.get(page_url)
        self.assertContains(page, 'r.pdf')
        self.assertNotContains(page, 'data-doc-view')

    def test_viewer_kind_follows_the_extension(self):
        from tsp.models import Document
        for name, kind in (('a.PDF', 'pdf'), ('a.jpeg', 'image'), ('a.png', 'image'), ('a.exe', '')):
            self.assertEqual(Document(original_name=name).viewer_kind, kind)
