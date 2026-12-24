from decimal import Decimal

from django.core import mail
from django.test import TestCase
from django.urls import reverse

from profile.groups import GROUP_FINANCE
from tsp.models import RequestState
from tsp.test_advances import make_request
from tsp.tests import make_committee, make_requester, make_user


class CommentEmailTests(TestCase):
    def setUp(self):
        self.owner = make_requester('mailowner')
        self.committee = make_committee('mailchair')
        self.finance = make_user('mailfinance', [GROUP_FINANCE])
        for user in (self.owner, self.committee, self.finance):
            user.email = f'{user.username}@example.org'
            user.save()
        self.request = make_request(self.owner, RequestState.ACCEPTED)

    def comment(self, user, **data):
        mail.outbox.clear()
        self.client.force_login(user)
        self.client.post(reverse('request_comment', args=[self.request.pk]), {'body': 'secret words', **data})
        return sorted(m.to[0] for m in mail.outbox)

    def test_a_comment_reaches_the_other_party(self):
        self.assertEqual(self.comment(self.owner), [self.committee.email])
        self.assertEqual(self.comment(self.committee), [self.owner.email])
        self.assertNotIn('secret words', mail.outbox[0].body)

    def test_an_internal_note_never_reaches_the_requester(self):
        self.assertEqual(self.comment(self.committee, internal='on'), [self.finance.email])

    def test_finance_hears_about_an_advance(self):
        self.request.advance_amount, self.request.advance_currency = Decimal('100'), 'EUR'
        self.request.save()
        mail.outbox.clear()
        self.client.force_login(self.owner)
        self.client.post(reverse('request_advance', args=[self.request.pk]))
        self.assertEqual([m.to for m in mail.outbox], [[self.finance.email]])
