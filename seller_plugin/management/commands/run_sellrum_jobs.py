"""Single scheduler loop. Database constraints protect against a second claimant."""

import os
import time
from datetime import timedelta
from django.core.management.base import BaseCommand
from django.utils import timezone
from seller_plugin import telegram
from sellrum_core import jobs
from sellrum_core.context import Fault
from seller_plugin.event_transport import deliver
from seller_plugin.models import ScriptTick, EventSubscription


class Command(BaseCommand):
    help = "Run due Sellrum user scripts and process private deliveries."

    def add_arguments(self, parser):
        parser.add_argument("--once", action="store_true")

    def handle(self, *args, **opts):
        offset = 0
        poll_at = clean_at = 0
        while True:
            if time.monotonic() >= clean_at:
                ScriptTick.objects.filter(completed_at__lt=timezone.now() - timedelta(days=30)).delete()
                EventSubscription.objects.filter(expires__lt=timezone.now() - timedelta(days=1)).delete()
                clean_at = time.monotonic() + 3600
            ran = jobs.run_next()
            sent = deliver()
            if os.getenv("SELLRUM_TELEGRAM_TOKEN") and time.monotonic() >= poll_at:
                try:
                    offset = telegram.receive(offset)
                    poll_at = time.monotonic() + 4
                except Fault:
                    poll_at = time.monotonic() + 30
            if opts["once"]:
                return
            if not ran and not sent:
                time.sleep(1)
