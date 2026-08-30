# Deployment Guide

Complete guide for deploying Portfolio Visualizer to Google Cloud Run.

## Prerequisites

- Google Cloud account with billing enabled
- `gcloud` CLI installed and configured
- Docker installed (for local testing)
- Your `portfolio.json` file ready
- A Google Sheet with dividend transactions (set `GOOGLE_SHEETS_DIVIDEND_ID`)

## Google Cloud Setup

### 1. Create Google Cloud Project

```bash
# Create new project
gcloud projects create portfolio-visualizer-XXXXX

# Set as active project
gcloud config set project portfolio-visualizer-XXXXX

# Enable required APIs
gcloud services enable \
  run.googleapis.com \
  cloudbuild.googleapis.com \
  secretmanager.googleapis.com
```

### 2. Set Up Authentication Secrets

Store credentials in Secret Manager:

```bash
# Create auth username secret
echo -n "your-username" | gcloud secrets create auth-username \
  --data-file=-

# Create auth password secret
echo -n "your-secure-password" | gcloud secrets create auth-password \
  --data-file=-

# Grant Cloud Run access to secrets
PROJECT_NUMBER=$(gcloud projects describe portfolio-visualizer-XXXXX --format="value(projectNumber)")

gcloud secrets add-iam-policy-binding auth-username \
  --member="serviceAccount:${PROJECT_NUMBER}-compute@developer.gserviceaccount.com" \
  --role="roles/secretmanager.secretAccessor"

gcloud secrets add-iam-policy-binding auth-password \
  --member="serviceAccount:${PROJECT_NUMBER}-compute@developer.gserviceaccount.com" \
  --role="roles/secretmanager.secretAccessor"
```

### 3. Configure Cloud Build

Set up Cloud Build to deploy from GitHub:

```bash
# Connect Cloud Build to your GitHub repo
gcloud beta builds connections create github YOUR_GITHUB_CONNECTION \
  --region=europe-west1

# Create trigger for automatic deployment
gcloud beta builds triggers create github \
  --name=portfolio-deploy \
  --repo-name=YOUR_REPO_NAME \
  --repo-owner=YOUR_GITHUB_USERNAME \
  --branch-pattern="^main$" \
  --build-config=cloudbuild.yaml \
  --region=europe-west1
```

Or deploy manually:

```bash
# Build and deploy using Cloud Build
gcloud builds submit --config cloudbuild.yaml
```

## Manual Deployment (Without Cloud Build)

### 1. Build Docker Image

```bash
# Build image locally
docker build -t gcr.io/portfolio-visualizer-XXXXX/portfolio-visualizer:latest .

# Push to Container Registry
docker push gcr.io/portfolio-visualizer-XXXXX/portfolio-visualizer:latest
```

### 2. Deploy to Cloud Run

```bash
gcloud run deploy portfolio-visualizer \
  --image gcr.io/portfolio-visualizer-XXXXX/portfolio-visualizer:latest \
  --region europe-west1 \
  --platform managed \
  --allow-unauthenticated \
  --set-env-vars "ENVIRONMENT=production,USE_CLOUD_LOGGING=true,VERIFY_SSL=false,LOG_LEVEL=INFO" \
  --set-secrets "AUTH_USERNAME=auth-username:latest,AUTH_PASSWORD=auth-password:latest" \
  --memory 512Mi \
  --cpu 1 \
  --timeout 300 \
  --max-instances 1 \
  --min-instances 0
```

## Local Testing with Docker

Test the production image locally before deploying:

```bash
# Build image
docker build -t portfolio-visualizer .

# Run container
docker run -p 8080:8080 \
  -e ENVIRONMENT=production \
  -e AUTH_USERNAME=admin \
  -e AUTH_PASSWORD=test123 \
  -e VERIFY_SSL=false \
  -v $(pwd)/portfolio.json:/app/portfolio.json \
  -v $(pwd)/dividend.csv:/app/dividend.csv \
  -v $(pwd)/dividend_totals.csv:/app/dividend_totals.csv \
  portfolio-visualizer

# Access at http://localhost:8080
```

## Custom Domain Setup (Optional)

### 1. Map Custom Domain

```bash
# Map your domain to Cloud Run service
gcloud run domain-mappings create \
  --service portfolio-visualizer \
  --domain portfolio.yourdomain.com \
  --region europe-west1
```

### 2. Update DNS

Follow the instructions from the previous command to update your DNS records.

## Monitoring and Logs

### View Logs

```bash
# Stream logs
gcloud run services logs tail portfolio-visualizer --region europe-west1

# View recent logs
gcloud run services logs read portfolio-visualizer --region europe-west1 --limit 100
```

### View Service Details

```bash
# Get service URL
gcloud run services describe portfolio-visualizer --region europe-west1 --format="value(status.url)"

# List all revisions
gcloud run revisions list --service portfolio-visualizer --region europe-west1
```

## Updating the Application

### Automatic (via Cloud Build)

1. Commit changes to main branch
2. Cloud Build automatically rebuilds and deploys
3. Monitor deployment in Cloud Build console

### Manual Update

```bash
# Rebuild and push new image
docker build -t gcr.io/portfolio-visualizer-XXXXX/portfolio-visualizer:v2 .
docker push gcr.io/portfolio-visualizer-XXXXX/portfolio-visualizer:v2

# Update Cloud Run service
gcloud run services update portfolio-visualizer \
  --image gcr.io/portfolio-visualizer-XXXXX/portfolio-visualizer:v2 \
  --region europe-west1
```

## Updating Dividend Data

Update the Google Sheet referenced by `GOOGLE_SHEETS_DIVIDEND_ID`. The app reads it live on each startup — no redeploy needed.

## Cost Optimization

### Reduce Costs

```bash
# Set to 0 min instances (scale to zero)
gcloud run services update portfolio-visualizer \
  --min-instances 0 \
  --region europe-west1

# Reduce memory
gcloud run services update portfolio-visualizer \
  --memory 256Mi \
  --region europe-west1
```

### Monitor Costs

- Cloud Run: Pay per request + CPU time
- Container Registry: Storage costs minimal
- Secret Manager: Free tier sufficient

Estimated monthly cost: $0-5 for personal use (mostly free tier).

## Troubleshooting

### Service Won't Start

```bash
# Check logs
gcloud run services logs tail portfolio-visualizer --region europe-west1

# Common issues:
# - Missing secrets (check Secret Manager access)
# - Missing portfolio.json (mount as volume or include in image)
# - GOOGLE_SHEETS_DIVIDEND_ID not set or sheet not shared with service account
```

### Authentication Not Working

```bash
# Verify secrets exist
gcloud secrets versions access latest --secret auth-username
gcloud secrets versions access latest --secret auth-password

# Check service has access
gcloud secrets get-iam-policy auth-username
```

### Dividend Data Not Loading

Ensure `GOOGLE_SHEETS_DIVIDEND_ID` is set and the service account has Viewer access to the sheet.

## Security Best Practices

1. **Use Strong Passwords**: Generate secure passwords for HTTP Basic Auth
2. **Limit Access**: Consider adding Cloud Run IAM authentication on top of Basic Auth
3. **Regular Updates**: Keep dependencies updated (rebuild image monthly)
4. **Monitor Logs**: Watch for suspicious authentication attempts
5. **Google Sheets**: Limit sheet sharing to the Cloud Run service account only

## Rollback

If deployment fails or has issues:

```bash
# List revisions
gcloud run revisions list --service portfolio-visualizer --region europe-west1

# Rollback to previous revision
gcloud run services update-traffic portfolio-visualizer \
  --to-revisions REVISION_NAME=100 \
  --region europe-west1
```

## Clean Up

To delete everything:

```bash
# Delete Cloud Run service
gcloud run services delete portfolio-visualizer --region europe-west1

# Delete secrets
gcloud secrets delete auth-username
gcloud secrets delete auth-password

# Delete project (removes everything)
gcloud projects delete portfolio-visualizer-XXXXX
```
