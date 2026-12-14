#!/bin/bash
# يشغّل مستمع التقاط التوكن على المنفذ 8899 (chronotracker.com فقط). لا يلمس إعدادات شبكة الماك.
REPO="/Users/macminihusain/ChronoTracker"
cd "$REPO" || exit 1
exec /opt/homebrew/bin/mitmdump --listen-port "${CT_PORT:-8899}" \
  --allow-hosts 'chronotracker\.com' --set block_global=false --set termlog_verbosity=info \
  --set flow_detail=0 -s "$REPO/tools/capture_token.py"
