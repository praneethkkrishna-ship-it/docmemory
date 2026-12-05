# Deploying DocMemory to Google Cloud Run

> **Status: PENDING.** These commands have not been run: the build environment had no
> `gcloud` CLI and no Google Cloud credentials. They follow current `gcloud` syntax.
> Check each step's output before running the next one.

Target layout:

```
Browser ──HTTPS──▶ Cloud Run service "docmemory" (API + job worker + React build)
                     │  Cloud SQL connector (unix socket)
                     ├──▶ Cloud SQL for PostgreSQL 16   (metadata, text, FTS index, jobs)
                     ├──▶ Cloud Storage bucket          (uploads + page images, private)
                     ├──▶ Secret Manager                (GEMINI_API_KEY, JWT_SECRET, DATABASE_URL)
                     └──▶ Gemini API (generativelanguage.googleapis.com)
```

The job worker runs inside the service (APScheduler). So the instance must keep CPU
outside requests (`--no-cpu-throttling`) and stay warm (`--min-instances=1`). Jobs
live in PostgreSQL, so an instance restart loses nothing; pending jobs resume.

## 0. Variables

```bash
export PROJECT_ID=your-project-id
export REGION=europe-west1
export SERVICE=docmemory
export REPO=docmemory
export INSTANCE=docmemory-pg
export DB_NAME=docmemory
export DB_USER=docmemory
export BUCKET=${PROJECT_ID}-docmemory-files
export SA=docmemory-run
export GEMINI_MODEL=gemini-3.5-flash   # use a currently supported multimodal model

gcloud config set project $PROJECT_ID
```

## 1. Enable APIs

```bash
gcloud services enable run.googleapis.com sqladmin.googleapis.com artifactregistry.googleapis.com \
  cloudbuild.googleapis.com secretmanager.googleapis.com storage.googleapis.com
```

## 2. Build the container image

```bash
gcloud artifacts repositories create $REPO --repository-format=docker --location=$REGION
gcloud builds submit --tag $REGION-docker.pkg.dev/$PROJECT_ID/$REPO/$SERVICE:v1 .
```

## 3. Cloud SQL (PostgreSQL 16)

```bash
gcloud sql instances create $INSTANCE --database-version=POSTGRES_16 --edition=ENTERPRISE \
  --tier=db-g1-small --region=$REGION --storage-auto-increase --backup-start-time=03:00
gcloud sql databases create $DB_NAME --instance=$INSTANCE
export DB_PASS=$(python3 -c "import secrets;print(secrets.token_urlsafe(24))")
gcloud sql users create $DB_USER --instance=$INSTANCE --password="$DB_PASS"
```

## 4. Private storage bucket

```bash
gcloud storage buckets create gs://$BUCKET --location=$REGION \
  --uniform-bucket-level-access --public-access-prevention
```

## 5. Service account and permissions (least privilege)

```bash
gcloud iam service-accounts create $SA --display-name="DocMemory Cloud Run"
export SA_EMAIL=$SA@$PROJECT_ID.iam.gserviceaccount.com
gcloud projects add-iam-policy-binding $PROJECT_ID --member=serviceAccount:$SA_EMAIL --role=roles/cloudsql.client
gcloud storage buckets add-iam-policy-binding gs://$BUCKET --member=serviceAccount:$SA_EMAIL --role=roles/storage.objectAdmin
```

## 6. Secrets

```bash
# Paste the Gemini key when prompted; it never touches shell history or disk.
read -s -p "Gemini API key: " GEMINI_KEY; echo
printf '%s' "$GEMINI_KEY" | gcloud secrets create gemini-api-key --data-file=-
python3 -c "import secrets;print(secrets.token_urlsafe(48),end='')" | gcloud secrets create jwt-secret --data-file=-
printf '%s' "postgresql+psycopg://$DB_USER:$DB_PASS@/$DB_NAME?host=/cloudsql/$PROJECT_ID:$REGION:$INSTANCE" \
  | gcloud secrets create database-url --data-file=-
unset GEMINI_KEY DB_PASS

for s in gemini-api-key jwt-secret database-url; do
  gcloud secrets add-iam-policy-binding $s --member=serviceAccount:$SA_EMAIL --role=roles/secretmanager.secretAccessor
done
```

## 7. Deploy

```bash
gcloud run deploy $SERVICE \
  --image=$REGION-docker.pkg.dev/$PROJECT_ID/$REPO/$SERVICE:v1 \
  --region=$REGION \
  --service-account=$SA_EMAIL \
  --add-cloudsql-instances=$PROJECT_ID:$REGION:$INSTANCE \
  --set-secrets=GEMINI_API_KEY=gemini-api-key:latest,JWT_SECRET=jwt-secret:latest,DATABASE_URL=database-url:latest \
  --set-env-vars=ENVIRONMENT=production,STORAGE_BACKEND=gcs,GCS_BUCKET=$BUCKET,GEMINI_MODEL=$GEMINI_MODEL,DEMO_MODE=false,RUN_MIGRATIONS=true \
  --cpu=2 --memory=2Gi --timeout=300 --concurrency=20 \
  --min-instances=1 --max-instances=3 --no-cpu-throttling \
  --allow-unauthenticated
```

`--allow-unauthenticated` exposes the HTTPS endpoint. The app still requires its own
JWT login for every data endpoint. To restrict the whole service, put it behind IAP
instead, or set `ALLOW_REGISTRATION=false` after creating your accounts.

The container runs `alembic upgrade head` on start (idempotent). With several instances,
run migrations once as a job instead and set `RUN_MIGRATIONS=false` on the service:

```bash
gcloud run jobs create docmemory-migrate --image=$REGION-docker.pkg.dev/$PROJECT_ID/$REPO/$SERVICE:v1 \
  --region=$REGION --service-account=$SA_EMAIL --add-cloudsql-instances=$PROJECT_ID:$REGION:$INSTANCE \
  --set-secrets=DATABASE_URL=database-url:latest,JWT_SECRET=jwt-secret:latest \
  --set-env-vars=ENVIRONMENT=production,STORAGE_BACKEND=gcs,GCS_BUCKET=$BUCKET \
  --command=alembic --args=upgrade,head
gcloud run jobs execute docmemory-migrate --region=$REGION --wait
```

## 8. Verify

```bash
URL=$(gcloud run services describe $SERVICE --region=$REGION --format='value(status.url)')
curl -s $URL/api/health      # expect "ai_mode":"gemini","database":"postgresql","ocr":"tesseract"
gcloud run services logs read $SERVICE --region=$REGION --limit=50   # IDs and timings only, no content
```

## 9. Updating and tearing down

```bash
gcloud builds submit --tag $REGION-docker.pkg.dev/$PROJECT_ID/$REPO/$SERVICE:v2 .
gcloud run deploy $SERVICE --image=$REGION-docker.pkg.dev/$PROJECT_ID/$REPO/$SERVICE:v2 --region=$REGION

# delete everything (irreversible)
gcloud run services delete $SERVICE --region=$REGION
gcloud sql instances delete $INSTANCE
gcloud storage rm --recursive gs://$BUCKET
gcloud secrets delete gemini-api-key; gcloud secrets delete jwt-secret; gcloud secrets delete database-url
```

## Cost notes

* `--min-instances=1 --no-cpu-throttling` bills the instance continuously. For a
  low-traffic prototype that is the main fixed cost, along with Cloud SQL.
* Gemini spend is capped by `MAX_AI_PAGES_PER_DOCUMENT`, `MAX_TOKENS_PER_DOCUMENT` and
  `MAX_TOKENS_PER_USER_PER_DAY`. Set `GEMINI_INPUT_USD_PER_MTOK` and
  `GEMINI_OUTPUT_USD_PER_MTOK` from Google's pricing page to see cost estimates in the
  Usage page.
