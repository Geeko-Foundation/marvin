
from django.test import TestCase
from django.urls import reverse

from tsp.models import RequestState
from tsp.test_advances import add_documents, make_request
from tsp.tests import make_requester


class DocumentLinkTests(TestCase):
    def test_the_download_link_saves_the_file(self):
        owner = make_requester('downloader')
        travel_request = make_request(owner, RequestState.ACCEPTED)
        add_documents(travel_request)
        self.client.force_login(owner)
        page = self.client.get(reverse('request_detail', args=[travel_request.pk]))
        for doc in travel_request.documents.all():
            self.assertContains(page, f'href="{reverse("document_download", args=[doc.pk])}?download=1"')
