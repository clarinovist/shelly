"""Run on the authorized VPS after service health passes; changes only /shelly."""
import shutil
import subprocess
import time
from pathlib import Path

config = Path('/etc/nginx/sites-available/suryakita.biz.id.conf')
backup = config.with_name(config.name + '.before-shelly-' + time.strftime('%Y%m%d%H%M%S'))
text = config.read_text()
marker = '    # BEGIN SURYAKITA SHELLY'
if marker in text:
    raise SystemExit('Shelly nginx block already installed; no change made.')
anchor = '    location /_next/static/ {'
if text.count(anchor) != 1:
    raise SystemExit('Unexpected nginx layout; refusing to modify.')
block = '''    # BEGIN SURYAKITA SHELLY — separate private energy monitor
    location = /shelly {
        return 308 /shelly/;
    }

    location ^~ /shelly/ {
        client_max_body_size 16k;
        proxy_pass http://127.0.0.1:8092;
        proxy_http_version 1.1;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $remote_addr;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_set_header Connection "";
        proxy_connect_timeout 5s;
        proxy_read_timeout 40s;
    }
    # END SURYAKITA SHELLY

'''
shutil.copy2(config, backup)
config.write_text(text.replace(anchor, block + anchor))
check = subprocess.run(['nginx', '-t'], capture_output=True, text=True)
if check.returncode:
    shutil.copy2(backup, config)
    raise SystemExit('nginx validation failed; original restored. ' + check.stderr)
reload = subprocess.run(['systemctl', 'reload', 'nginx'], capture_output=True, text=True)
if reload.returncode:
    shutil.copy2(backup, config)
    subprocess.run(['systemctl', 'reload', 'nginx'], check=False)
    raise SystemExit('nginx reload failed; original restored. ' + reload.stderr)
print('Shelly route installed. Backup:', backup)
