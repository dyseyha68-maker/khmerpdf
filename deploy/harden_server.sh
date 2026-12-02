#!/bin/bash
# Free server-side bot protection: nginx rate limits + scanner blocking + fail2ban. Run as root.
set -e
export DEBIAN_FRONTEND=noninteractive
CONF=/etc/nginx/sites-available/khmerpdf
cp -a "$CONF" "$CONF.bak.$(date +%s)"

cat > /etc/nginx/conf.d/ratelimit.conf <<'EOF'
# per-client-IP limits (http context)
limit_req_zone $binary_remote_addr zone=site:10m rate=10r/s;
limit_req_zone $binary_remote_addr zone=upload:10m rate=20r/m;
limit_conn_zone $binary_remote_addr zone=perip:10m;
limit_req_status 429;
limit_conn_status 429;
EOF

mkdir -p /etc/nginx/snippets
cat > /etc/nginx/snippets/khmerpdf_proxy.conf <<'EOF'
proxy_pass http://127.0.0.1:8000;
proxy_set_header Host $host;
proxy_set_header X-Real-IP $remote_addr;
proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
proxy_set_header X-Forwarded-Proto $scheme;
proxy_read_timeout 1200;
proxy_connect_timeout 1200;
proxy_send_timeout 1200;
EOF

python3 - <<'PY'
p = '/etc/nginx/sites-available/khmerpdf'
s = open(p).read()
if 'khmerpdf_proxy.conf' not in s:
    old = s[s.index('    location / {'):s.index('    listen 443 ssl;')]
    new = '''    limit_req zone=site burst=60 nodelay;
    limit_conn perip 40;

    # common scanner / exploit probes: drop without answering
    location ~* (\\.php|\\.asp|\\.aspx|\\.jsp|\\.cgi)$ { return 444; }
    location ~* /(\\.env|\\.git|\\.svn|\\.htaccess|wp-admin|wp-login|wp-content|wp-includes|xmlrpc|phpmyadmin|cgi-bin|vendor/phpunit|boaform) { return 444; }

    # heavy tool endpoints (file uploads / OCR): stricter per-IP limit
    location ~ ^/api/(compress|merge|split|protect|organize|ocr|pdf-to-image|image-to-pdf)/$ {
        limit_req zone=upload burst=10 nodelay;
        include /etc/nginx/snippets/khmerpdf_proxy.conf;
    }

    location / {
        include /etc/nginx/snippets/khmerpdf_proxy.conf;
    }

'''
    s = s.replace(old, new, 1)
    open(p, 'w').write(s)
PY

nginx -t
systemctl reload nginx

apt-get install -y fail2ban
cat > /etc/fail2ban/jail.d/khmerpdf.local <<'EOF'
[DEFAULT]
bantime  = 1h
findtime = 10m
maxretry = 5

[sshd]
enabled = true
backend = systemd

[nginx-limit-req]
enabled  = true
port     = http,https
logpath  = /var/log/nginx/error.log
maxretry = 30
findtime = 2m
bantime  = 1h

[nginx-botsearch]
enabled  = true
port     = http,https
logpath  = /var/log/nginx/access.log
maxretry = 3
EOF
systemctl enable --now fail2ban
systemctl restart fail2ban
sleep 2
fail2ban-client status
