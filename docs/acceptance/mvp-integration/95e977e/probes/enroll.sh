set -eu
U=sellrum-full-qa
F=/opt/sellrum-full-qa
systemd-run --quiet --wait --pipe --collect --property=DynamicUser=yes --property=User=$U --property=StateDirectory=$U --property=StateDirectoryMode=0700 --property=EnvironmentFile=$F/control/instance.env --property=WorkingDirectory=$F/release --property=PrivateTmp=yes --property=ProtectSystem=strict --property=NoNewPrivileges=yes --property=RuntimeMaxSec=135 "$F/venv/bin/python" -B -u - <<'PY'
import django,secrets,os
from datetime import timedelta,timezone
django.setup()
from django.conf import settings
from full_qa_urls import invitation_address,ROUTE,LIFETIME
from seller_plugin.models import CustomerAccount
assert settings.PUBLIC_ORIGIN=='https://sellrum-full-qa.78-17-68-165.sslip.io' and settings.DATABASES['default']['NAME']=='/var/lib/sellrum-full-qa/cabinet.sqlite3'
phrase=secrets.token_urlsafe(32)
p=CustomerAccount.objects.create(email=invitation_address(phrase))
p.refresh_from_db()
assert p.owner is None
print((p.created_at+LIFETIME).astimezone(timezone(timedelta(hours=5))).isoformat(timespec='minutes'))
print(settings.PUBLIC_ORIGIN+'/'+ROUTE+'#'+phrase)
PY
