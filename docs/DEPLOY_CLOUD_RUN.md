# Deploy the backend to Google Cloud Run (branch `prod`)

Run the commands below in PowerShell from `Projects\flask-app`. Replace values in `<angle brackets>`.
Never paste secret values into chat, commits or tickets. Type them only into Secret Manager.

## 1. Install the CLI and sign in (one time)
1. Install the Google Cloud CLI: https://cloud.google.com/sdk/docs/install (Windows installer). Reopen PowerShell after.
2. Sign in:
   ```powershell
   gcloud auth login
   ```

## 2. Project and billing (one time)
1. Create the project (the ID must be globally unique, for example `opus-analytics-prod`):
   ```powershell
   gcloud projects create <PROJECT_ID> --name "Opus Analytics"
   ```
2. Link billing: Console > Billing > "Link a billing account" > pick the project.
3. Add a budget alert: Console > Billing > Budgets & alerts > Create budget (for example $20 a month, alerts at 50/90/100%).
4. Set the defaults. Pick the region closest to your TiDB cluster's region (TiDB console > cluster > Overview), for example `europe-west1` or `me-central1`:
   ```powershell
   gcloud config set project <PROJECT_ID>
   ```
   ```powershell
   gcloud config set run/region <REGION>
   ```

## 3. Enable the APIs (one time)
```powershell
gcloud services enable run.googleapis.com cloudbuild.googleapis.com artifactregistry.googleapis.com secretmanager.googleapis.com
```

## 4. Store the secrets (one time; update with a new version when rotating)
Console > Security > Secret Manager > "Create secret". Create one secret per line below. The **name** is the left column. Type the value into the "Secret value" box yourself.

| Secret name | Value |
|---|---|
| `MYSQL_PASSWORD` | TiDB password |
| `JWT_SECRET_KEY` | new random string (PowerShell: `[Convert]::ToBase64String((1..48 \| % {Get-Random -Max 256}))`) |
| `SECRET_KEY` | Flask secret (reuse the one in your local `.env`, or a new random string) |
| `LLM_API_KEY` | Gemini API key from https://aistudio.google.com/apikey (on the paid-tier project) |
| `AZURE_CLIENT_SECRET` | Graph mail client secret (from your local `.env`) |
| `CONNECTOR_ENC_KEY` | same value as today. Changing it breaks saved Drive/OneDrive links |
| `GOOGLE_CLIENT_SECRET` | Google OAuth client secret (only if connectors are on) |
| `MS_CLIENT_SECRET` | Microsoft OAuth client secret (only if connectors are on) |
| `AZURE_STORAGE_CONNECTION_STRING` | Azure Blob connection string (RiddleX files stay on Azure Blob until the R2 step) |

Then let the Cloud Run runtime account read them. `<PROJECT_NUMBER>` comes from `gcloud projects describe <PROJECT_ID> --format="value(projectNumber)"`:
```powershell
gcloud projects add-iam-policy-binding <PROJECT_ID> --member "serviceAccount:<PROJECT_NUMBER>-compute@developer.gserviceaccount.com" --role roles/secretmanager.secretAccessor
```

## 5. TiDB network access
TiDB console > your cluster > Networking (Public endpoint). Cloud Run has no fixed outbound IP, so the public endpoint must accept any IP (`0.0.0.0/0`).
The connection is still protected by TLS and the password. A fixed IP needs a VPC connector and Cloud NAT, which cost extra. Leave that for later.

## 6. Deploy
```powershell
git checkout prod
```
```powershell
git pull
```
Then run this as one command. `.env` is git-ignored, so it is not uploaded.
```powershell
gcloud run deploy opus-api --source . --allow-unauthenticated --memory 1Gi --cpu 1 --timeout 300 --concurrency 8 --min-instances 0 --max-instances 2 `
  --set-env-vars "^;^MYSQL_HOST=<TIDB_HOST>;MYSQL_PORT=4000;MYSQL_USER=<TIDB_USER>;MYSQL_DATABASE=opus_prod;MYSQL_SSL_CA=/etc/ssl/certs/ca-certificates.crt;LLM_BASE_URL=https://generativelanguage.googleapis.com/v1beta/openai/;LLM_MODEL=gemini-3.1-flash-lite;FRONTEND_ORIGIN=https://opusanalytics.ai,https://www.opusanalytics.ai;FRONTEND_BASE_URL=https://opusanalytics.ai;PUBLIC_API_BASE=https://api.opusanalytics.ai;RIDDLEX_TRUSTED_PROXIES=1;RIDDLEX_STORAGE=azure;AZURE_CLIENT_ID=<GRAPH_CLIENT_ID>;AZURE_TENANT_ID=<TENANT_ID>;AZURE_SENDER_EMAIL=<SENDER_EMAIL>;GOOGLE_CLIENT_ID=<ID>;GOOGLE_API_KEY=<KEY>;GOOGLE_APP_ID=<APP_ID>;MS_CLIENT_ID=<ID>" `
  --set-secrets "MYSQL_PASSWORD=MYSQL_PASSWORD:latest,JWT_SECRET_KEY=JWT_SECRET_KEY:latest,SECRET_KEY=SECRET_KEY:latest,LLM_API_KEY=LLM_API_KEY:latest,AZURE_CLIENT_SECRET=AZURE_CLIENT_SECRET:latest,CONNECTOR_ENC_KEY=CONNECTOR_ENC_KEY:latest,GOOGLE_CLIENT_SECRET=GOOGLE_CLIENT_SECRET:latest,MS_CLIENT_SECRET=MS_CLIENT_SECRET:latest,AZURE_STORAGE_CONNECTION_STRING=AZURE_STORAGE_CONNECTION_STRING:latest"
```
Notes:
- The first run asks to create an Artifact Registry repository. Answer **Y**.
- `^;^` at the start of `--set-env-vars` makes `;` the separator between pairs, so `FRONTEND_ORIGIN` can keep its comma.
- Leave out the connector variables and secrets (`GOOGLE_*`, `MS_*`, `CONNECTOR_ENC_KEY`) if you don't use Drive/OneDrive yet. Every secret named in `--set-secrets` must exist.
- Check the model id in AI Studio before deploying (Models list). If `gemini-3.1-flash-lite` isn't listed, use the closest current Flash-Lite id.
- `--max-instances 2` because the rate limiter keeps its counts in memory on each instance.

At the end, gcloud prints a URL like `https://opus-api-xxxx.a.run.app`.

## 7. Smoke test
```powershell
curl.exe -s -o NUL -w "%{http_code}" https://<RUN_URL>/get-salaries-country
```
Expect `200`. If you get errors, read the logs:
```powershell
gcloud run services logs read opus-api --limit 50
```

## 8. Custom domain `api.opusanalytics.ai` (Cloudflare DNS)
1. Verify the domain once: `gcloud domains verify opusanalytics.ai`. This opens Search Console; add the TXT record it gives you in Cloudflare.
2. Map it:
   ```powershell
   gcloud beta run domain-mappings create --service opus-api --domain api.opusanalytics.ai
   ```
   If your region doesn't support domain mappings, gcloud says so. Then either pick a supported region, or put a Google HTTPS load balancer in front later.
3. In Cloudflare DNS, add the record it prints (`CNAME api -> ghs.googlehosted.com`). Set it to **DNS only (grey cloud)** until Google issues the certificate (15-60 min), then you may switch it to proxied with SSL mode "Full (strict)".

## 9. After the domain works
- Point the frontend at it: OpusReact build env `VITE_API_BASE_URL=https://api.opusanalytics.ai/api/`.
- Update the OAuth redirect URIs, if connectors are on:
  - Google Cloud OAuth client: `https://api.opusanalytics.ai/api/connectors/google/callback`.
  - Entra app: `https://api.opusanalytics.ai/api/connectors/onedrive/callback`.
- Change a single env var without a full redeploy:
  ```powershell
  gcloud run services update opus-api --update-env-vars KEY=value
  ```

## 10. Every later release
Push fixes to `prod`, then rerun the step 6 command (or just `gcloud run deploy opus-api --source .`, which keeps the existing env vars and secrets).
To roll back: Console > Cloud Run > opus-api > Revisions > pick the previous revision > "Manage traffic" > 100%.
