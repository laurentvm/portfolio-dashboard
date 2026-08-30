#!/bin/bash
# Deploy Portfolio Visualizer to Google Cloud Run
# Usage: ./deploy.sh [--delete] [--skip-upload]

set -e  # Exit on error

PROJECT_ID="${GCP_PROJECT_ID:-your-gcp-project-id}"
SERVICE_NAME="portfolio-visualizer"
REGION="europe-west1"

# Check for delete flag
if [[ "$1" == "--delete" ]] || [[ "$2" == "--delete" ]]; then
    echo "🗑️  Deleting Cloud Run service..."
    gcloud run services delete "$SERVICE_NAME" --region "$REGION" --quiet
    echo "✅ Service deleted"
    exit 0
fi

# Dividend data is now read live from Google Sheets (GOOGLE_SHEETS_DIVIDEND_ID env var).
# No upload step needed.
source .env
echo "🚀 Deploying to Cloud Run..."
echo "   Project: $PROJECT_ID"
echo "   Service: $SERVICE_NAME"
echo "   Region: $REGION"
echo ""

gcloud run deploy "$SERVICE_NAME" \
  --source . \
  --region "$REGION" \
  --platform managed \
  --allow-unauthenticated \
  --set-env-vars ENVIRONMENT=production,USE_CLOUD_LOGGING=true,VERIFY_SSL=false,LOG_LEVEL=INFO,GOOGLE_SHEETS_DIVIDEND_ID=${GOOGLE_SHEETS_DIVIDEND_ID:?Set GOOGLE_SHEETS_DIVIDEND_ID env var} \
  --set-secrets AUTH_USERNAME=auth-username:latest,AUTH_PASSWORD=auth-password:latest \
  --memory 512Mi \
  --cpu 1 \
  --timeout 300 \
  --max-instances 1 \
  --min-instances 0

echo ""
echo "✅ Deployment complete!"
echo ""
echo "🔗 Service URL:"
SERVICE_URL=$(gcloud run services describe "$SERVICE_NAME" --region "$REGION" --format="value(status.url)")
echo "   $SERVICE_URL"
echo ""
echo "🔐 Login credentials:"
echo "   Username: $(gcloud secrets versions access latest --secret=auth-username)"
echo "   Password: $(gcloud secrets versions access latest --secret=auth-password)"
echo ""
