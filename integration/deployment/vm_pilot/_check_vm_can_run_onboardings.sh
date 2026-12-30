#!/bin/sh
# REVIEW ARTIFACT - READ-ONLY check on the new VM (no sudo, installs and changes nothing): what is missing before an onboarding can run completely on
# this server, with the BackOffice window shown inside the dashboard page. Prints status codes, versions and sizes only.
set -u
code() { printf '%-34s %s\n' "$1" "$(curl -sS -o /dev/null -m 15 -w '%{http_code}' "$1" 2>/dev/null || echo unreachable)"; }
echo "== outbound (200, 30x or 403 = reachable; 000 or unreachable = blocked) =="
code https://app.pentera.io/; code https://pentera.my.salesforce.com/; code https://dl.google.com/; code https://cdn.playwright.dev/
echo "sign-in host that BackOffice sends to:"; curl -sS -m 15 -o /dev/null -w '%{redirect_url}\n' https://app.pentera.io/backoffice/tenantManagement | sed -E 's#^(https?://[^/]*).*#\1#'
echo "== machine =="; . /etc/os-release; echo "$PRETTY_NAME $(uname -m), $(nproc) CPU"; free -m | sed -n 1,2p; df -h /opt | tail -1
echo "== already installed =="; for p in google-chrome chromium Xvfb x11vnc websockify Xtigervnc; do printf '%-16s %s\n' "$p" "$(command -v $p || echo no)"; done
echo "== available from Ubuntu =="; apt-cache policy xvfb x11vnc websockify novnc tigervnc-standalone-server 2>/dev/null | grep -E '^[a-z]|Candidate'
echo "== done: nothing was changed =="
