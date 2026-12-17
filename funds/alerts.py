"""Tell finance and the committee when money needs a person. Failing to tell never breaks the work."""

import logging

from profile.groups import GROUP_FINANCE, GROUP_TSP

logger = logging.getLogger('marvin.funds')


def alert(head: str, body: str, url: str | None = None) -> None:
    """Log it (always) and push it to the Finance and TSP Committee groups."""
    logger.error('funds alert: %s: %s', head, body)
    try:
        from profile.services.push_notifications import send_push_to_group

        for group in (GROUP_FINANCE, GROUP_TSP):
            send_push_to_group(group, head=head, body=body, url=url)
    except Exception:  # an alert that cannot be sent must not hide the problem it reports
        logger.exception('funds alert could not be pushed: %s', head)
