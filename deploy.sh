#!/bin/bash
# Deployment script for dual-model architecture
# Transfers backend and frontend to Flair2

set -e

echo "=== Deploying to Flair2 ==="
echo ""

# Backend
echo "Syncing backend files..."
rsync -avz --delete \
  /Users/srimaan/Projects/private-llm/backend/ \
  govindu.srimaan@10.0.62.234:/data/govindu.srimaan/summer-project/agent/backend/

echo ""

# Frontend
echo "Syncing frontend files..."
rsync -avz --delete \
  /Users/srimaan/Projects/private-llm/frontend/ \
  govindu.srimaan@10.0.62.234:/data/govindu.srimaan/summer-project/agent/frontend/

echo ""
echo "=== Deployment complete ==="
echo ""
echo "Next steps on Flair2:"
echo "1. Stop old backend: pkill -f 'uvicorn main:app'"
echo "2. Start new backend:"
echo "   cd /data/govindu.srimaan/summer-project/agent/backend"
echo "   python3 -m uvicorn main:app --host 0.0.0.0 --port 8003 --reload"
echo ""
echo "3. Frontend should auto-reload with the new ChatComposer"
echo ""
echo "Test with: curl http://10.0.62.234:8003/api/models"
